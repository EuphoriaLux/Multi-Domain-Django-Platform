import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../l10n/app_localizations.dart';
import 'links.dart';
import 'outside.dart';
import 'scope.dart';
import 'screens/shell.dart';
import 'screens/sign_in_page.dart';
import 'session.dart';
import 'theme.dart';
import 'widgets.dart';

class CrushApp extends StatefulWidget {
  const CrushApp({super.key, required this.session});

  final Session session;

  @override
  State<CrushApp> createState() => _CrushAppState();
}

class _CrushAppState extends State<CrushApp> with WidgetsBindingObserver {
  final _navigator = GlobalKey<NavigatorState>();
  late var _shown = _session;

  (SessionPhase, int) get _session =>
      (widget.session.phase, widget.session.takeovers);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    widget.session.addListener(_onSession);
    widget.session.settings.addListener(_onSettings);
    _useLanguage();
    unawaited(_start());
  }

  Future<void> _start() async {
    final link = WidgetsBinding.instance.platformDispatcher.defaultRouteName;
    await widget.session.start();
    _openLink(Uri.parse(link));
    final push = widget.session.push;
    if (push == null) return;
    push.onOpened = _openNotification;
    final opened = await push.openedLink();
    if (opened != null) _openNotification(opened);
  }

  @override
  void dispose() {
    widget.session.removeListener(_onSession);
    widget.session.settings.removeListener(_onSettings);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  void _onSession() {
    final (_, takeovers) = _shown;
    if (_shown == _session) return;
    setState(() => _shown = _session);
    // Whatever was open belonged to the previous state.
    if (widget.session.phase == SessionPhase.signedOut ||
        widget.session.takeovers != takeovers) {
      _navigator.currentState?.popUntil((route) => route.isFirst);
      // Members' photos stay in memory otherwise.
      PaintingBinding.instance.imageCache
        ..clear()
        ..clearLiveImages();
    }
    if (widget.session.phase == SessionPhase.signedIn) _openWanted();
  }

  /// The link that led to the sign-in screen, above the tabs once they are there.
  void _openWanted() {
    final path = widget.session.wantedPath;
    if (path == null) return;
    widget.session.wantedPath = null;
    WidgetsBinding.instance.addPostFrameCallback(
      (_) => _openLink(Uri.parse(path)),
    );
  }

  void _onSettings() {
    _useLanguage();
    setState(() {});
  }

  @override
  void didChangeLocales(List<Locale>? locales) => _useLanguage();

  void _useLanguage() {
    widget.session.api.language =
        widget.session.settings.language ??
        basicLocaleListResolution(
          WidgetsBinding.instance.platformDispatcher.locales,
          L10n.supportedLocales,
        ).languageCode;
  }

  /// A crush.lu link that Android or the iPhone handed to the running app.
  @override
  Future<bool> didPushRouteInformation(RouteInformation information) async {
    _openLink(information.uri);
    return true;
  }

  void _openNotification(String link) {
    final uri = Uri.tryParse(link);
    if (uri != null) _openLink(uri);
  }

  void _openLink(Uri link) {
    final navigator = _navigator.currentState;
    // "/" is a plain start. Everything under /api/ is sign-in plumbing.
    if (navigator == null ||
        (link.hasAuthority &&
            '${link.scheme}://${link.authority}' !=
                widget.session.api.origin) ||
        link.path.length < 2 ||
        link.path.startsWith('/api/')) {
      return;
    }
    // Back from paying: the screen the member paid from takes over.
    if (isPaymentReturn(link.path) && widget.session.openPayments.isNotEmpty) {
      return;
    }
    openCrushPath(
      navigator,
      Uri(path: link.path, query: link.hasQuery ? link.query : null).toString(),
    );
  }

  @override
  Widget build(BuildContext context) => SessionScope(
    session: widget.session,
    child: MaterialApp(
      title: 'Crush.lu',
      navigatorKey: _navigator,
      debugShowCheckedModeBanner: false,
      theme: crushTheme(Brightness.light),
      darkTheme: crushTheme(Brightness.dark),
      themeMode: widget.session.settings.theme,
      locale: switch (widget.session.settings.language) {
        final language? => Locale(language),
        null => null,
      },
      supportedLocales: L10n.supportedLocales,
      localizationsDelegates: [
        L10n.delegate,
        ...GlobalMaterialLocalizations.delegates,
      ],
      // Links arrive through didPushRouteInformation, not as a first route.
      initialRoute: '/',
      onGenerateRoute: (settings) => MaterialPageRoute<void>(
        settings: settings,
        builder: (_) => const _Start(),
      ),
    ),
  );
}

class _Start extends StatelessWidget {
  const _Start();

  @override
  Widget build(BuildContext context) => switch (SessionScope.of(context)
      .phase) {
    SessionPhase.starting => const Scaffold(
      body: Center(child: CircularProgressIndicator()),
    ),
    SessionPhase.signedOut => const SignInPage(),
    SessionPhase.signedIn => Shell(key: ValueKey(context.session.takeovers)),
    SessionPhase.updateRequired => Scaffold(
      body: Notice(
        icon: Icons.system_update,
        title: context.l10n.updateTitle,
        text: context.l10n.updateText,
        actions: [
          if (context.session.storeUrl case final url?)
            FilledButton(
              onPressed: () => openOutside(url),
              child: Text(context.l10n.updateNow),
            ),
        ],
      ),
    ),
  };
}
