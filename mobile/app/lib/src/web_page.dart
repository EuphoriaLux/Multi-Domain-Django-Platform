import 'dart:async';
import 'dart:io';

import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';
import 'package:permission_handler_platform_interface/permission_handler_platform_interface.dart';
import 'package:share_plus/share_plus.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_android/webview_flutter_android.dart';
import 'package:webview_flutter_wkwebview/webview_flutter_wkwebview.dart';

import 'api.dart';
import 'config.dart';
import 'links.dart';
import 'scope.dart';
import 'session.dart';
import 'theme.dart';
import 'widgets.dart';

/// Opens a crush.lu page above the current screen.
Future<void> openWebPage(BuildContext context, String path) =>
    Navigator.of(context)
        .push(MaterialPageRoute<void>(builder: (_) => WebPage(path)));

/// Opens another site, a phone number or an email address.
Future<void> openOutside(Uri uri) async {
  try {
    await launchUrl(uri, mode: LaunchMode.externalApplication);
  } on Exception {
    // No app on this phone opens it.
  }
}

/// Offers [text] to the phone's other apps, from the [button] that was tapped.
Future<void> share(BuildContext button, String text) async {
  // Where the sheet points to on an iPad.
  final box = button.findRenderObject()! as RenderBox;
  await SharePlus.instance.share(
    ShareParams(
      text: text,
      sharePositionOrigin: box.localToGlobal(Offset.zero) & box.size,
    ),
  );
}

/// Opens a crush.lu address in the phone's browser, signed in as this member:
/// what begins there can also end there.
Future<void> openSignedIn(Session session, String path) async {
  final address = await session.signedInPage(path);
  await launchUrl(address, mode: LaunchMode.externalApplication);
}

/// In the place of a page that the app has no screen for.
class WebsiteNotice extends StatelessWidget {
  const WebsiteNotice(this.path, {super.key});

  final String path;

  @override
  Widget build(BuildContext context) => Notice(
    icon: Icons.public,
    title: context.l10n.onlyOnWebsite,
    actions: [
      FilledButton(
        onPressed: () =>
            attempt(context, () => openSignedIn(context.session, path)),
        child: Text(context.l10n.openInBrowser),
      ),
    ],
  );
}

/// The page view's session. It is separate from the app's (see
/// `web_session` in `crush_lu/api_member_app.py`) and shared by all page
/// views, so one signed-in address per app start is enough.
class PageSession {
  static bool _open = false;

  static Future<Uri> addressFor(
    Session session,
    String path, {
    bool renew = false,
  }) async {
    final plain = Uri.parse('${session.api.origin}$path');
    if (!session.api.hasSession || (_open && !renew)) return plain;
    final address = await session.signedInPage(path);
    _open = true;
    return address;
  }

  static Future<void> clear() async {
    _open = false;
    await WebViewCookieManager().clearCookies();
  }
}

/// A crush.lu page as a screen of its own, titled like the page.
class WebPage extends StatefulWidget {
  const WebPage(this.path, {super.key});

  final String path;

  @override
  State<WebPage> createState() => _WebPageState();
}

class _WebPageState extends State<WebPage> {
  String _title = '';

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: _title,
    body: CrushWebView(
      path: widget.path,
      onTitle: (title) => setState(() => _title = title),
    ),
  );
}

/// Shows crush.lu pages. Other sites open in the phone's browser.
class CrushWebView extends StatefulWidget {
  const CrushWebView({
    super.key,
    required this.path,
    this.onTitle,
    this.handlesBack = true,
  });

  final String path;
  final ValueChanged<String>? onTitle;

  /// Whether Back goes through the page history here. In a tab the shell
  /// decides, because only the tab on screen may take it.
  final bool handlesBack;

  @override
  State<CrushWebView> createState() => CrushWebViewState();
}

class CrushWebViewState extends State<CrushWebView> {
  late final Session _session = context.session;
  late final WebViewController _controller = _newController();
  late final Uri _origin = Uri.parse(_session.api.origin);
  double _progress = 0;
  bool _canGoBack = false;
  Object? _error;
  String? _currentPath;
  DateTime? _renewedAt;

  /// The member is in the browser to link an account. Then this page is out of
  /// date when they come back.
  bool _isLinking = false;
  late final AppLifecycleListener _lifecycle;

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(
      onResume: () {
        if (_isLinking) _controller.reload();
        _isLinking = false;
      },
    );
    unawaited(_start());
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    super.dispose();
  }

  Future<void> _start() async {
    final agent = await _controller.getUserAgent();
    await _controller.setUserAgent(
      '${agent ?? ''} ${crushUserAgent(_session.appVersion)}'.trim(),
    );
    await _open(widget.path);
  }

  /// Back to the page this view started with.
  Future<void> goToStart() => _open(widget.path);

  /// One page back. False when there is none.
  bool goBack() {
    if (!_canGoBack || _error != null) return false;
    _controller.goBack();
    return true;
  }

  Future<void> _open(String path, {bool renew = false}) async {
    _currentPath = path;
    if (mounted) setState(() => _error = null);
    try {
      final address = await PageSession.addressFor(
        _session,
        path,
        renew: renew,
      );
      await _controller.loadRequest(
        address,
        headers: {'X-Crush-Client': '$crushPlatform-app'},
      );
    } on Exception catch (error) {
      if (mounted) setState(() => _error = error);
    }
  }

  WebViewController _newController() {
    final controller = WebViewController.fromPlatformCreationParams(
      Platform.isIOS
          ? WebKitWebViewControllerCreationParams(
              allowsInlineMediaPlayback: true,
              mediaTypesRequiringUserAction: const {},
            )
          : const PlatformWebViewControllerCreationParams(),
      onPermissionRequest: _onPermissionRequest,
    );
    controller
      ..setJavaScriptMode(JavaScriptMode.unrestricted)
      ..setOnJavaScriptAlertDialog((request) => _dialog(request.message))
      ..setOnJavaScriptConfirmDialog(
        (request) => _dialog(request.message, confirm: true),
      )
      ..setNavigationDelegate(
        NavigationDelegate(
          onNavigationRequest: _onNavigation,
          onProgress: (value) => setState(() => _progress = value / 100),
          onPageFinished: _onPageFinished,
          onUrlChange: (_) => _updateBack(),
          onWebResourceError: (error) {
            if (error.isForMainFrame ?? false) _showOffline();
          },
          onHttpError: (error) {
            final uri = error.request?.uri ?? error.response?.uri;
            if ((error.response?.statusCode ?? 0) >= 500 &&
                uri?.path == _pathOf(_currentPath)) {
              _showOffline();
            }
          },
        ),
      );
    if (controller.platform case final WebKitWebViewController ios) {
      ios.setAllowsBackForwardNavigationGestures(true);
    }
    if (controller.platform case final AndroidWebViewController android) {
      android
        ..setAllowFileAccess(false)
        ..setMediaPlaybackRequiresUserGesture(false)
        ..setOnShowFileSelector(_pickPhotos)
        ..setGeolocationPermissionsPromptCallbacks(
          onShowPrompt: (request) async => GeolocationPermissionsResponse(
            allow:
                _isOurs(Uri.parse(request.origin)) &&
                await _askAndroid([Permission.locationWhenInUse]),
            retain: false,
          ),
        );
    }
    return controller;
  }

  static String? _pathOf(String? path) =>
      path == null ? null : Uri.parse(path).path;

  bool _isOurs(Uri uri) =>
      uri.scheme == _origin.scheme &&
      uri.host == _origin.host &&
      uri.port == _origin.port;

  void _showOffline() {
    if (mounted) setState(() => _error = const OfflineException());
  }

  Future<NavigationDecision> _onNavigation(NavigationRequest request) async {
    if (!request.isMainFrame) return NavigationDecision.navigate;
    final uri = Uri.parse(request.url);
    if (uri.scheme == 'about' || uri.scheme == 'blob') {
      return NavigationDecision.navigate;
    }
    switch (classifyLink(uri, _origin)) {
      case LinkAction.open:
        _currentPath = uri.path;
        return NavigationDecision.navigate;
      case LinkAction.signIn:
        unawaited(_signInAgain(uri));
      case LinkAction.signOut:
        unawaited(_session.signOut());
      case LinkAction.signedInBrowser:
        unawaited(_openInSignedInBrowser(uri.path));
      case LinkAction.linkAccount:
        unawaited(_linkAccount(linkingPath(uri, _origin)!));
      case LinkAction.screen:
        unawaited(openPath(context, uri.path));
      case LinkAction.outside:
        unawaited(openOutside(uri));
    }
    return NavigationDecision.prevent;
  }

  Future<void> _signInAgain(Uri login) async {
    if (!_session.api.hasSession) return _toSignIn();
    // A page that sends a signed-in member to the login page would otherwise
    // go around in circles.
    final last = _renewedAt;
    final now = DateTime.now();
    if (last != null && now.difference(last) < const Duration(seconds: 15)) {
      setState(() => _error = const ApiException(0, 'login_loop'));
      return;
    }
    _renewedAt = now;
    final next = login.queryParameters['next'];
    await _open(
      next != null && next.startsWith('/') && !next.startsWith('//')
          ? next
          : widget.path,
      renew: true,
    );
  }

  /// A page for members, opened by a visitor from a link. The sign-in screen
  /// is the first one.
  void _toSignIn() => Navigator.of(context).popUntil((route) => route.isFirst);

  Future<void> _linkAccount(String path) async {
    if (!_session.api.hasSession) return _toSignIn();
    _isLinking = true;
    await _openInSignedInBrowser(path);
  }

  Future<void> _openInSignedInBrowser(String path) async {
    try {
      await openSignedIn(_session, path);
    } on Exception {
      _showOffline();
    }
  }

  Future<void> _onPageFinished(String url) async {
    await _updateBack();
    final title = await _controller.getTitle();
    if (mounted && title != null) {
      widget.onTitle?.call(title.split(RegExp(r' [-–|·] Crush')).first.trim());
    }
  }

  Future<void> _updateBack() async {
    final canGoBack = await _controller.canGoBack();
    if (mounted && canGoBack != _canGoBack) {
      setState(() => _canGoBack = canGoBack);
    }
  }

  Future<bool> _dialog(String message, {bool confirm = false}) async {
    if (!mounted) return false;
    final material = MaterialLocalizations.of(context);
    final answer = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        content: Text(message),
        actions: [
          if (confirm)
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(material.cancelButtonLabel),
            ),
          TextButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(material.okButtonLabel),
          ),
        ],
      ),
    );
    return answer ?? false;
  }

  /// Camera and microphone for the coach call, camera for QR scanning.
  Future<void> _onPermissionRequest(WebViewPermissionRequest request) async {
    // On the iPhone the system asks the member itself once this is granted.
    final allowed =
        Platform.isIOS ||
        await _askAndroid([
          if (request.types.contains(WebViewPermissionResourceType.camera))
            Permission.camera,
          if (request.types.contains(WebViewPermissionResourceType.microphone))
            Permission.microphone,
        ]);
    await (allowed ? request.grant() : request.deny());
  }

  Future<bool> _askAndroid(List<Permission> permissions) async {
    if (permissions.isEmpty) return false;
    final result = await PermissionHandlerPlatform.instance.requestPermissions(
      permissions,
    );
    return result.values.every((status) => status.isGranted);
  }

  /// Android's page view has no file picker of its own; the iPhone's does.
  Future<List<String>> _pickPhotos(FileSelectorParams params) async {
    final picker = ImagePickerPlatform.instance;
    final photos = params.mode == FileSelectorMode.openMultiple
        ? await picker.getMultiImageWithOptions()
        : [
            ?await picker.getImageFromSource(
              source: params.isCaptureEnabled
                  ? ImageSource.camera
                  : ImageSource.gallery,
            ),
          ];
    return [for (final photo in photos) Uri.file(photo.path).toString()];
  }

  @override
  Widget build(BuildContext context) {
    final error = _error;
    return PopScope(
      canPop: !widget.handlesBack || !_canGoBack || error != null,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && widget.handlesBack) goBack();
      },
      child: Stack(
        children: [
          WebViewWidget(controller: _controller),
          if (error != null)
            ColoredBox(
              color: context.crush.canvas,
              child: ErrorNotice(
                error,
                onRetry: () => _open(_currentPath ?? widget.path),
              ),
            )
          else if (_progress < 1)
            LinearProgressIndicator(
              value: _progress == 0 ? null : _progress,
              minHeight: 3,
              backgroundColor: Colors.transparent,
            ),
        ],
      ),
    );
  }
}
