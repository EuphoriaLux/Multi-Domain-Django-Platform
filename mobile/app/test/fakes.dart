import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/app.dart';
import 'package:crush_app/src/app_settings.dart';
import 'package:crush_app/src/config.dart';
import 'package:crush_app/src/map_layers.dart';
import 'package:crush_app/src/push.dart';
import 'package:crush_app/src/session.dart';
import 'package:flutter/services.dart';
import 'package:flutter_map/flutter_map.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_scanner/mobile_scanner.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

class MemoryStore implements KeyValueStore {
  final values = <String, String>{};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async => values[key] = value;

  @override
  Future<void> delete(String key) async => values.remove(key);

  @override
  Future<void> clear() async => values.clear();
}

/// Real server answers; `test_member_app_api.py` keeps them honest.
Json fixture(String name) =>
    jsonDecode(File('test/fixtures/$name.json').readAsStringSync()) as Json;

/// crush.lu for tests: answers by path and remembers what was asked.
class FakeServer {
  final requests = <http.Request>[];
  final answers = <String, http.Response Function(http.Request)>{};
  final sockets = <FakeSocket>[];
  bool offline = false;

  late final client = MockClient((request) async {
    if (offline) throw http.ClientException('no network');
    requests.add(request);
    final path = request.url.path;
    final isScreen = path.startsWith('/api/app/v1/screens/');
    return answers[path]?.call(request) ??
        json({'code': isScreen ? 'no_screen' : 'not_found'}, status: 404);
  });

  Future<LiveSocket> openSocket(
    Uri address,
    Map<String, String> headers,
  ) async {
    if (offline) throw const SocketException('no network');
    final socket = FakeSocket(address);
    sockets.add(socket);
    return socket;
  }

  void serve(String path, Json body, {int status = 200, String? cookies}) =>
      answers[path] = (_) => json(body, status: status, cookies: cookies);

  static http.Response json(Json body, {int status = 200, String? cookies}) =>
      http.Response.bytes(
        utf8.encode(jsonEncode(body)),
        status,
        headers: {'content-type': 'application/json', 'set-cookie': ?cookies},
      );

  http.Request last(String path) =>
      requests.lastWhere((request) => request.url.path == path);
}

class FakeSocket implements LiveSocket {
  FakeSocket(this.address);

  final Uri address;
  final sent = <Json>[];
  bool isClosed = false;
  final _messages = StreamController<Json>();

  void receive(Json message) => _messages.add(message);

  /// The network goes away.
  void drop() => _messages.close();

  @override
  Stream<Json> get messages => _messages.stream;

  @override
  void send(Json message) => sent.add(message);

  @override
  Future<void> close() async => isClosed = true;
}

/// Pages in the app: empty, but remembered.
class FakePages extends WebViewPlatform {
  final opened = <String>[];

  /// What pages of the app's own show, newest last. Empty once closed.
  final shown = <String>[];

  int reloads = 0;
  NavigationRequestCallback? _onNavigation;
  ProgressCallback? _onProgress;

  /// The newest page wants to go to [url]. Whether the app lets it.
  Future<bool> goTo(String url) async =>
      await _onNavigation!(NavigationRequest(url: url, isMainFrame: true)) ==
      NavigationDecision.navigate;

  @override
  PlatformWebViewController createPlatformWebViewController(
    PlatformWebViewControllerCreationParams params,
  ) => _FakePage(params, this);

  @override
  PlatformNavigationDelegate createPlatformNavigationDelegate(
    PlatformNavigationDelegateCreationParams params,
  ) => _FakeNavigation(params, this);

  @override
  PlatformWebViewWidget createPlatformWebViewWidget(
    PlatformWebViewWidgetCreationParams params,
  ) => _FakeView(params);
}

class _FakePage extends PlatformWebViewController {
  _FakePage(super.params, this.pages) : super.implementation();

  final FakePages pages;

  @override
  Future<void> loadRequest(LoadRequestParams params) async {
    pages.opened.add('${params.uri}');
    pages._onProgress?.call(100);
  }

  @override
  Future<void> loadHtmlString(String html, {String? baseUrl}) async =>
      pages.shown.add(html);

  @override
  Future<void> reload() async => pages.reloads++;

  @override
  Future<String?> getUserAgent() async => 'WebView';

  @override
  Future<void> setUserAgent(String? userAgent) async {}

  @override
  Future<void> setJavaScriptMode(JavaScriptMode javaScriptMode) async {}

  @override
  Future<void> setBackgroundColor(Color color) async {}

  @override
  Future<void> setPlatformNavigationDelegate(
    PlatformNavigationDelegate handler,
  ) async {}

  @override
  Future<void> setOnPlatformPermissionRequest(
    void Function(PlatformWebViewPermissionRequest request) onPermissionRequest,
  ) async {}

  @override
  Future<void> setOnJavaScriptAlertDialog(
    Future<void> Function(JavaScriptAlertDialogRequest request) callback,
  ) async {}

  @override
  Future<void> setOnJavaScriptConfirmDialog(
    Future<bool> Function(JavaScriptConfirmDialogRequest request) callback,
  ) async {}
}

class _FakeNavigation extends PlatformNavigationDelegate {
  _FakeNavigation(super.params, this.pages) : super.implementation();

  final FakePages pages;

  @override
  Future<void> setOnNavigationRequest(
    NavigationRequestCallback onNavigationRequest,
  ) async => pages._onNavigation = onNavigationRequest;

  @override
  Future<void> setOnPageFinished(PageEventCallback onPageFinished) async {}

  @override
  Future<void> setOnHttpError(HttpResponseErrorCallback onHttpError) async {}

  @override
  Future<void> setOnProgress(ProgressCallback onProgress) async =>
      pages._onProgress = onProgress;

  @override
  Future<void> setOnWebResourceError(
    WebResourceErrorCallback onWebResourceError,
  ) async {}

  @override
  Future<void> setOnUrlChange(UrlChangeCallback onUrlChange) async {}
}

class _FakeView extends PlatformWebViewWidget {
  _FakeView(super.params) : super.implementation();

  @override
  Widget build(BuildContext context) => const SizedBox.expand();
}

const signedInCookies =
    'csrftoken=csrf-1; expires=Sat, 25 Dec 2027 10:00:00 GMT; Max-Age=31449600; '
    'Path=/; SameSite=Lax; Secure,'
    'sessionid=session-1; expires=Fri, 26 Mar 2027 10:00:00 GMT; HttpOnly; '
    'Max-Age=7776000; Path=/; SameSite=Lax; Secure';

({Session session, FakeServer server, MemoryStore store}) fakeSession({
  bool signedIn = false,
  OpenSignIn? openSignIn,
  Future<void> Function()? clearPages,
  String platform = 'android',
  bool withPush = false,
  MemoryStore? store,
}) {
  final server = FakeServer()
    ..serve('/api/app/v1/config/', {'minSupportedVersion': '0.0.0'});
  store ??= MemoryStore();
  if (signedIn) {
    store.values['session'] = jsonEncode({
      'sessionid': 'session-1',
      'csrftoken': 'csrf-1',
    });
  }
  final api = CrushApi(
    origin: 'https://test.crush.lu',
    platform: platform,
    userAgent: 'CrushLUAndroid/2.0.0',
    store: store,
    client: server.client,
    openSocket: server.openSocket,
  );
  final package = PackageInfo(
    appName: 'Crush (Staging)',
    packageName: 'lu.crush.app.staging',
    version: '2.0.0',
    buildNumber: '7',
  );
  final session = Session(
    environment: CrushEnvironment.staging,
    appVersion: '2.0.0',
    settings: AppSettings(store),
    api: api,
    openSignIn:
        openSignIn ??
        (_, _, {fresh = false}) async => throw StateError('no browser here'),
    clearPages: clearPages,
    push: withPush ? Push(api, store, package) : null,
  );
  return (session: session, server: server, store: store);
}

const connectPath = '/api/app/v1/connect';
const crushIdPath = '/api/app/v1/id';
final chatPath = '$connectPath/chats/${fixture('connect_chat')['id']}';

void serveEverything(FakeServer server) {
  final event = fixture('event');
  server
    ..serve('/api/app/v1/home/', fixture('home'))
    ..serve('/api/app/v1/events/', fixture('events'))
    ..serve('/api/app/v1/bookings/', fixture('bookings'))
    ..serve('/api/app/v1/events/${event['id']}/', event)
    ..serve('/api/app/v1/events/${event['id']}/ticket/', fixture('ticket'))
    ..serve('/api/app/v1/report-reasons/', fixture('report_reasons'))
    ..serve('$crushIdPath/', fixture('crush_id'))
    ..serve('$crushIdPath/profile/', fixture('profile'))
    ..serve('$connectPath/', fixture('connect'))
    ..serve('$connectPath/week/', fixture('connect_week'))
    ..serve('$connectPath/review/', fixture('connect_review'))
    ..serve('$connectPath/requests/', fixture('connect_requests'))
    ..serve('$connectPath/chats/', fixture('connect_chats'))
    ..serve('$chatPath/', fixture('connect_chat'))
    ..serve('$chatPath/messages/', {
      ...fixture('connect_messages'),
      'messages': <Json>[],
    })
    ..serve('$chatPath/read/', {'ok': true});
}

Future<void> openApp(
  WidgetTester tester,
  ({dynamic session, FakeServer server, MemoryStore store}) fake, {
  Locale locale = const Locale('en'),
}) async {
  tester.view.physicalSize = const Size(1170, 2532);
  tester.view.devicePixelRatio = 3;
  tester.platformDispatcher.localesTestValue = [locale];
  addTearDown(tester.view.reset);
  addTearDown(tester.platformDispatcher.clearLocalesTestValue);
  await tester.pumpWidget(CrushApp(session: fake.session));
  await tester.pumpAndSettle();
}

/// From here on an old, small phone with the text twice as large.
Future<void> useSmallPhone(WidgetTester tester) async {
  tester.view.physicalSize = const Size(320 * 3, 568 * 3);
  tester.platformDispatcher.textScaleFactorTestValue = 2;
  addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
  await tester.pumpAndSettle();
}

/// Maps without streets, which come from the network.
void fakeMap() {
  MapTiles.provider = _NoTiles.new;
  addTearDown(() => MapTiles.provider = null);
}

class _NoTiles extends TileProvider {
  @override
  ImageProvider getImage(TileCoordinates coordinates, TileLayer options) =>
      MemoryImage(TileProvider.transparentImage);
}

/// The phone's browser: remembers what was opened.
List<String> fakeBrowser(WidgetTester tester, {bool works = true}) {
  final opened = <String>[];
  const channel = MethodChannel('plugins.flutter.io/url_launcher');
  tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(channel, (
    call,
  ) async {
    opened.add((call.arguments as Map)['url'] as String);
    return works;
  });
  addTearDown(
    () => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
      channel,
      null,
    ),
  );
  return opened;
}

/// The member goes to another app and comes back, maybe through a link.
Future<void> leaveAndReturn(WidgetTester tester, {String? link}) async {
  for (final state in [
    AppLifecycleState.inactive,
    AppLifecycleState.hidden,
    AppLifecycleState.inactive,
    AppLifecycleState.resumed,
  ]) {
    tester.binding.handleAppLifecycleStateChanged(state);
  }
  if (link != null) await tester.binding.handlePushRoute(link);
  await tester.pumpAndSettle();
}

class FakeScanner extends MobileScannerPlatform {
  final codes = StreamController<BarcodeCapture?>.broadcast();

  void see(String code) =>
      codes.add(BarcodeCapture(barcodes: [Barcode(rawValue: code)]));

  @override
  Stream<BarcodeCapture?> get barcodesStream => codes.stream;

  @override
  Stream<TorchState> get torchStateStream => const Stream.empty();

  @override
  Stream<double> get zoomScaleStateStream => const Stream.empty();

  @override
  Future<MobileScannerViewAttributes> start(StartOptions startOptions) async =>
      const MobileScannerViewAttributes(
        cameraDirection: CameraFacing.back,
        currentTorchMode: TorchState.off,
        size: Size(720, 1280),
      );

  @override
  Widget buildCameraView() => const SizedBox.expand();

  @override
  Future<void> updateScanWindow(Rect? window) async {}

  @override
  Future<void> stop() async {}

  @override
  Future<void> pause() async {}

  @override
  Future<void> dispose() async {}
}

/// Films and recordings of ten seconds.
class FakePlayer extends VideoPlayerPlatform {
  final opened = <DataSource>[];
  final played = <String>[];
  bool isBroken = false;

  @override
  Future<void> init() async {}

  @override
  Future<int?> createWithOptions(VideoCreationOptions options) async {
    opened.add(options.dataSource);
    return opened.length;
  }

  @override
  Stream<VideoEvent> videoEventsFor(int playerId) => isBroken
      ? Stream.error(PlatformException(code: 'VideoError', message: 'Gone'))
      : Stream.value(
          VideoEvent(
            eventType: VideoEventType.initialized,
            size: const Size(1600, 900),
            duration: const Duration(seconds: 10),
          ),
        );

  @override
  Future<void> play(int playerId) async => played.add('play');

  @override
  Future<void> pause(int playerId) async => played.add('pause');

  @override
  Future<void> seekTo(int playerId, Duration position) async =>
      played.add('seek ${position.inSeconds}');

  @override
  Future<Duration> getPosition(int playerId) async =>
      const Duration(seconds: 3);

  @override
  Future<void> setLooping(int playerId, bool looping) async {}

  @override
  Future<void> setVolume(int playerId, double volume) async {}

  @override
  Future<void> setPlaybackSpeed(int playerId, double speed) async {}

  @override
  Widget buildViewWithOptions(VideoViewOptions options) =>
      const SizedBox.expand();

  @override
  Future<void> dispose(int playerId) async => played.add('dispose');

  /// Waits until players that left the screen are closed.
  Future<void> close(WidgetTester tester) async {
    await tester.runAsync(() => Future<void>.delayed(Duration.zero));
    await tester.pumpAndSettle();
  }
}
