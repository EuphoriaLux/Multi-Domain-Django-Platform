import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:crush_app/src/screens/hunt_page.dart';
import 'package:crush_app/src/screens/scanner_page.dart';
import 'package:crush_app/src/way_finder.dart';
import 'package:crush_app/src/widgets.dart';
import 'package:flutter/services.dart';
import 'package:flutter_map/flutter_map.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:geolocator_platform_interface/geolocator_platform_interface.dart';
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_scanner/mobile_scanner.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

import 'fakes.dart';

typedef Fake = ({dynamic session, FakeServer server, MemoryStore store});

const huntPath = '/api/app/v1/events/1/cache/';

/// Two hunts as the server's own tests played them.
Map<String, Json> steps(String name) => {
  for (final step in jsonDecode(
    File('test/fixtures/$name.json').readAsStringSync(),
  ) as List)
    (step as Json)['name'] as String: step['answer'] as Json,
};

final hunt = steps('cache');
final walk = steps('cache_walk');

class FakePhone extends GeolocatorPlatform {
  bool isOn = true;
  LocationPermission permission = LocationPermission.denied;
  LocationPermission answer = LocationPermission.whileInUse;
  int questions = 0;
  int settingsOpened = 0;
  final listeners = <StreamController<Position>>[];

  bool get isListening => listeners.any((stream) => stream.hasListener);

  void move(double lat, double lng, {double accuracy = 8}) =>
      listeners.last.add(
        Position(
          latitude: lat,
          longitude: lng,
          accuracy: accuracy,
          timestamp: DateTime(2026, 12, 27, 19),
          altitude: 0,
          altitudeAccuracy: 0,
          heading: 0,
          headingAccuracy: 0,
          speed: 0,
          speedAccuracy: 0,
        ),
      );

  @override
  Future<bool> isLocationServiceEnabled() async => isOn;

  @override
  Future<LocationPermission> checkPermission() async => permission;

  @override
  Future<LocationPermission> requestPermission() async {
    questions++;
    return permission = answer;
  }

  @override
  Stream<Position> getPositionStream({LocationSettings? locationSettings}) {
    listeners.add(StreamController<Position>());
    return listeners.last.stream;
  }

  @override
  Future<bool> openAppSettings() async {
    settingsOpened++;
    return true;
  }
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

class FakeCamera extends ImagePickerPlatform {
  ImageSource? source;

  @override
  Future<XFile?> getImageFromSource({
    required ImageSource source,
    ImagePickerOptions options = const ImagePickerOptions(),
  }) async {
    this.source = source;
    return XFile.fromData(
      Uint8List.fromList([1, 2, 3]),
      name: 'bridge.jpg',
      path: 'bridge.jpg',
    );
  }
}

class NoTiles extends TileProvider {
  @override
  ImageProvider getImage(TileCoordinates coordinates, TileLayer options) =>
      MemoryImage(TileProvider.transparentImage);
}

void main() {
  late FakePhone phone;
  late FakeScanner scanner;
  late MockStreamHandlerEventSink? compass;
  late List<String> native;

  setUp(() {
    WebViewPlatform.instance = FakePages();
    GeolocatorPlatform.instance = phone = FakePhone();
    MobileScannerPlatform.instance = scanner = FakeScanner();
    HuntMapView.tiles = NoTiles.new;
    compass = null;
    native = [];
    final messenger =
        TestWidgetsFlutterBinding.ensureInitialized().defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(
      const MethodChannel('lu.crush.app/hunt'),
      (call) async {
        native.add(call.method);
        return null;
      },
    );
  });

  tearDown(() => HuntMapView.tiles = null);

  Future<Fake> openHunt(
    WidgetTester tester,
    Json answer, {
    Json? walk,
    Locale locale = const Locale('en'),
  }) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    fake.server.serve(huntPath, answer);
    if (walk != null) fake.server.serve('${huntPath}walk/', walk);
    tester.binding.defaultBinaryMessenger.setMockStreamHandler(
      const EventChannel('lu.crush.app/heading'),
      MockStreamHandler.inline(
        onListen: (_, events) {
          compass = events;
        },
        onCancel: (_) {
          compass = null;
        },
      ),
    );
    await openApp(tester, fake, locale: locale);
    tester
        .state<NavigatorState>(find.byType(Navigator).first)
        .push(MaterialPageRoute<void>(builder: (_) => const HuntPage(1)));
    await tester.pumpAndSettle();
    return fake;
  }

  Future<void> tap(WidgetTester tester, Finder target) async {
    await tester.scrollUntilVisible(
      target,
      120,
      scrollable: find
          .descendant(
            of: find.byType(ListView).last,
            matching: find.byType(Scrollable),
          )
          .first,
    );
    await tester.pumpAndSettle();
    await tester.tap(target);
    await tester.pumpAndSettle();
  }

  /// A teammate or the coach did something: crush.lu gives the phones a hint.
  Future<void> hint(WidgetTester tester, Fake fake, Json answer) async {
    fake.server.serve(huntPath, answer);
    fake.server.sockets.last.receive({'type': 'progress', 'data': <Json>[]});
    await tester.pumpAndSettle();
  }

  Json sent(Fake fake, String action) =>
      jsonDecode(fake.server.last('$huntPath$action/').body) as Json;

  testWidgets('a team forms and waits for the coach', (tester) async {
    final fake = await openHunt(tester, hunt['no team']!);
    expect(find.text('Old Town Hunt'), findsNWidgets(2));
    expect(find.text('Crush Cache · City Hunt Night'), findsOneWidget);
    expect(find.text('Team up'), findsOneWidget);
    expect(fake.server.sockets, isEmpty, reason: 'only for members of a team');

    fake.server.answers['${huntPath}join/'] = (_) => FakeServer.json({
      'code': 'refused',
      'message': 'No team found with that code.',
    }, status: 409);
    await tester.enterText(find.byType(TextField).first, 'xxxxxx');
    await tap(tester, find.widgetWithText(OutlinedButton, 'Join'));
    expect(sent(fake, 'join'), {'code': 'xxxxxx'});
    expect(find.text('No team found with that code.'), findsOneWidget);

    fake.server
      ..serve('${huntPath}join/', hunt['own team']!)
      ..serve(huntPath, hunt['own team']!);
    await tester.enterText(find.byType(TextField).last, 'The Foxes');
    await tap(tester, find.widgetWithText(FilledButton, 'Create'));
    expect(sent(fake, 'join'), {'name': 'The Foxes'});
    final code = (hunt['own team']!['team'] as Json)['joinCode'] as String;
    expect(find.text(code), findsOneWidget);
    expect(find.text('Join a team'), findsNothing);
    expect(
      find.text('Waiting for the coach to start the hunt…'),
      findsOneWidget,
    );
    expect(
      '${fake.server.sockets.single.address}',
      'wss://test.crush.lu/ws/cache/1/',
    );

    await hint(tester, fake, hunt['waiting']!);
    await tester.scrollUntilVisible(find.text('The Owls'), 100);
    expect(find.text('Teams (2)'), findsOneWidget);

    await hint(tester, fake, hunt['map']!);
    expect(find.text('Station 1 of 3'), findsOneWidget);
  });

  testWidgets('somebody without a ticket only reads', (tester) async {
    await openHunt(tester, hunt['no ticket']!);
    expect(
      find.text('You need to be registered for this event to play.'),
      findsOneWidget,
    );
    expect(find.text('Team up'), findsNothing);
    expect(find.byType(TextField), findsNothing);
  });

  testWidgets('from the first station to the last', (tester) async {
    ImagePickerPlatform.instance = FakeCamera();
    final fake = await openHunt(tester, hunt['map']!);
    fake.server.serve('${huntPath}position/', hunt['fix']!);

    // Nothing is asked and nothing is sent before the member wants it.
    expect(find.byType(HuntMapView), findsOneWidget);
    expect(find.byType(Compass), findsNothing);
    expect(phone.questions, 0);
    expect(phone.isListening, isFalse);
    expect(compass, isNull);

    await tap(tester, find.text('Turn on GPS and compass'));
    expect(phone.questions, 1);
    expect(find.text('Waiting for GPS…'), findsOneWidget);
    phone.move(49.6075, 6.12722);
    await tester.pumpAndSettle();
    expect(sent(fake, 'position'), {
      'lat': 49.6075,
      'lng': 6.12722,
      'accuracy': 8.0,
      'station_id': 1,
    });
    expect(find.text('284 m'), findsOneWidget);
    expect(find.text('GPS accuracy: ±8 m'), findsOneWidget);
    expect(find.text('North is up'), findsOneWidget);

    // The arrow points to the station, whichever way the phone turns.
    Future<void> turn(double heading) async {
      compass!.success(heading);
      await tester.pump();
      await tester.pumpAndSettle();
    }

    await turn(10);
    expect(find.text('North is up'), findsNothing);
    AnimatedRotation arrow() => tester.widget(
      find.ancestor(
        of: find.byIcon(Icons.navigation).first,
        matching: find.byType(AnimatedRotation),
      ),
    );
    expect(arrow().turns, closeTo(20 / 360, 1e-9));
    await turn(350);
    expect(arrow().turns, closeTo(40 / 360, 1e-9), reason: 'not the long way');

    // At most one position every three seconds.
    final before = fake.server.requests.length;
    phone.move(49.6080, 6.12722);
    await tester.pump();
    expect(fake.server.requests, hasLength(before));

    fake.server
      ..serve('${huntPath}position/', hunt['arrived']!)
      ..serve(huntPath, hunt['choice']!);
    await tester.pump(const Duration(seconds: 4));
    phone.move(49.60972, 6.12917);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));
    expect(find.text("You've arrived!"), findsOneWidget);
    expect(native, ['arrived']);
    expect(phone.isListening, isFalse, reason: 'no station to find now');
    await tester.pump(const Duration(seconds: 3));
    expect(find.text("You've arrived!"), findsNothing);

    // The questions.
    expect(find.text('What does she hold?'), findsOneWidget);
    FilledButton submit() =>
        tester.widget(find.widgetWithText(FilledButton, 'Submit answer'));
    expect(submit().onPressed, isNull);
    fake.server
      ..serve('${huntPath}questions/1/answer/', hunt['wrong']!)
      ..serve(huntPath, {...hunt['wrong']!, 'isWrong': false});
    await tap(tester, find.text('A sword'));
    await tap(tester, find.text('Submit answer'));
    expect(sent(fake, 'questions/1/answer'), {'answer': 'B'});
    expect(find.text('Not quite. 1 try so far. Keep going!'), findsOneWidget);

    fake.server
      ..serve('${huntPath}questions/1/answer/', hunt['right']!)
      ..serve(huntPath, {...hunt['right']!, 'celebration': null});
    await tap(tester, find.text('A wreath'));
    await tap(tester, find.text('Submit answer'));
    expect(find.text('Correct!'), findsOneWidget);
    expect(find.text('Of laurel.'), findsOneWidget);
    expect(find.text('Challenge 2 of 2'), findsOneWidget);
    await tester.pump(const Duration(seconds: 16));
    await tester.pumpAndSettle();
    expect(find.text('Correct!'), findsOneWidget, reason: 'until they go on');

    // A hint costs points: not with a stray thumb.
    fake.server.serve('${huntPath}questions/2/hint/', hunt['hint']!);
    await tap(tester, find.text('Hint 1 (−20 pts)'));
    expect(find.text('Reveal for −20 pts?'), findsOneWidget);
    await tester.tap(find.text('Cancel'));
    await tester.pumpAndSettle();
    expect(
      fake.server.requests.where((r) => r.url.path.endsWith('/hint/')),
      isEmpty,
    );
    await tap(tester, find.text('Hint 1 (−20 pts)'));
    fake.server.serve(huntPath, hunt['hint']!);
    await tester.tap(find.text('Reveal'));
    await tester.pumpAndSettle();
    expect(sent(fake, 'questions/2/hint'), {'number': 1});
    expect(find.text('Between the wars.'), findsOneWidget);

    fake.server
      ..serve('${huntPath}questions/2/answer/', hunt['station done']!)
      ..serve(huntPath, {...hunt['station done']!, 'celebration': null});
    await tester.enterText(find.byType(TextField), '1923');
    await tester.pump();
    await tap(tester, find.text('Submit answer'));
    expect(find.text('Station complete!'), findsOneWidget);
    expect(find.text('+180 pts'), findsOneWidget);
    expect(find.text('She has seen a lot.'), findsOneWidget);
    await tester.pump(const Duration(seconds: 16));
    await tester.pumpAndSettle();
    await tester.tap(find.text('On to the next station'));
    await tester.pumpAndSettle();
    expect(find.text('Station 2 of 3'), findsOneWidget);
    expect(find.byType(WayFinder), findsNothing);

    // The code in the bar.
    await tap(tester, find.text('Open scanner'));
    scanner.see('https://example.org/menu');
    await tester.pumpAndSettle();
    expect(
      find.text('Not a Crush Cache QR code. Keep looking!'),
      findsOneWidget,
    );
    const code =
        'https://crush.lu/cache/qr/0b0e6f0c-5a0e-4a57-9d4c-0c2f3c1b9a11/';
    fake.server.serve('${huntPath}scan/', hunt['scanned']!);
    fake.server.serve(huntPath, hunt['scanned']!);
    scanner.see(code);
    await tester.pumpAndSettle();
    expect(sent(fake, 'scan'), {'code': code});
    expect(find.byType(ScannerPage), findsNothing);
    expect(find.text('Code scanned — The bar unlocked!'), findsOneWidget);
    expect(find.text('What would you order for your team?'), findsOneWidget);

    // A teammate answers: this phone moves on, and still leads the way.
    await hint(tester, fake, {...hunt['bar done']!, 'celebration': null});
    expect(find.text('Station 3 of 3'), findsOneWidget);
    expect(phone.isListening, isTrue, reason: 'switched on once is enough');
    expect(phone.questions, 1);

    // A photo ends it.
    await hint(tester, fake, hunt['photo']!);
    await tester.pump(const Duration(seconds: 3));
    fake.server
      ..serve('${huntPath}questions/4/photo/', hunt['finished']!)
      ..serve(huntPath, {...hunt['finished']!, 'celebration': null});
    await tap(tester, find.text('Take a photo'));
    expect(
      fake.server.last('${huntPath}questions/4/photo/').headers['content-type'],
      startsWith('multipart/form-data'),
    );
    expect(find.text('Hunt complete!'), findsOneWidget);
    await tester.tap(find.text('See results'));
    await tester.pumpAndSettle();
    expect(find.text('380 pts'), findsWidgets);
    expect(find.text('Rank 1 of 1'), findsOneWidget);
    await tester.scrollUntilVisible(find.text('3. Pont Adolphe'), 100);
    fake.server.serve('/api/app/v1/events/1/', fixture('event'));
    await tap(tester, find.text('Back to event'));
    expect(find.byType(EventPage), findsOneWidget);
  });

  testWidgets('a station that keeps its place to itself', (tester) async {
    final answer = jsonDecode(jsonEncode(hunt['map'])) as Json;
    ((answer['play'] as Json)['station'] as Json)
      ..['showsWay'] = false
      ..['map'] = null;
    final fake = await openHunt(tester, answer);
    fake.server.serve('${huntPath}position/', {
      ...hunt['fix']!,
      'distance_m': null,
      'bearing': null,
    });
    await tap(tester, find.text('Turn on GPS'));
    phone.move(49.6075, 6.12722);
    await tester.pumpAndSettle();
    expect(find.byType(Compass), findsNothing);
    expect(find.text('to go'), findsNothing);
    expect(find.textContaining('Your clue is all you get.'), findsOneWidget);
  });

  testWidgets('a phone that may not say where it is', (tester) async {
    await openHunt(tester, hunt['map']!);
    phone.answer = LocationPermission.denied;
    await tap(tester, find.text('Turn on GPS and compass'));
    expect(find.textContaining("A teammate's phone"), findsOneWidget);
    expect(find.text('Open settings'), findsNothing);

    phone.answer = LocationPermission.deniedForever;
    await tap(tester, find.text('Turn on GPS and compass'));
    await tap(tester, find.text('Open settings'));
    expect(phone.settingsOpened, 1);

    phone.isOn = false;
    await tap(tester, find.text('Turn on GPS and compass'));
    expect(find.text('Location is turned off on this phone.'), findsOneWidget);
    expect(phone.isListening, isFalse);
  });

  testWidgets('sharing ends when the member says so, and outside the app', (
    tester,
  ) async {
    final fake = await openHunt(tester, hunt['map']!);
    fake.server.serve('${huntPath}position/', hunt['fix']!);
    await tap(tester, find.text('Turn on GPS and compass'));
    expect(phone.isListening, isTrue);

    tester.binding
      ..handleAppLifecycleStateChanged(AppLifecycleState.inactive)
      ..handleAppLifecycleStateChanged(AppLifecycleState.hidden);
    await tester.pump();
    expect(phone.isListening, isFalse);
    expect(compass, isNull);
    tester.binding
      ..handleAppLifecycleStateChanged(AppLifecycleState.inactive)
      ..handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(phone.isListening, isTrue);

    await tap(tester, find.text('Stop sharing my location'));
    expect(phone.isListening, isFalse);
    expect(find.text('Turn on GPS and compass'), findsOneWidget);

    await tap(tester, find.text('Turn on GPS and compass'));
    expect(phone.isListening, isTrue);
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.byType(HuntPage), findsNothing);
    expect(phone.isListening, isFalse);
  });

  testWidgets('weak, lost and too many positions', (tester) async {
    final fake = await openHunt(tester, hunt['map']!);
    fake.server.serve('${huntPath}position/', {
      'ok': true,
      'accepted': false,
      'reason': 'accuracy',
    });
    await tap(tester, find.text('Turn on GPS and compass'));
    phone.move(49.6075, 6.12722, accuracy: 900);
    await tester.pumpAndSettle();
    expect(find.textContaining('Your position is too vague.'), findsOneWidget);

    // Not a word for a while: ask the phone again.
    await tester.pump(const Duration(seconds: 26));
    expect(find.text('GPS signal lost. Searching…'), findsOneWidget);
    expect(phone.listeners, hasLength(2));

    fake.server.serve('${huntPath}position/', {
      'error': 'rate_limited',
    }, status: 429);
    phone.move(49.6075, 6.12722);
    await tester.pumpAndSettle();
    fake.server.serve('${huntPath}position/', hunt['fix']!);
    await tester.pump(const Duration(seconds: 5));
    phone.move(49.6075, 6.12722);
    await tester.pumpAndSettle();
    expect(find.text('284 m'), findsNothing, reason: 'crush.lu asked to wait');
    await tester.pump(const Duration(seconds: 11));
    phone.move(49.6075, 6.12722);
    await tester.pumpAndSettle();
    expect(find.text('284 m'), findsOneWidget);
  });

  testWidgets('the large map closes when the team is there', (tester) async {
    final fake = await openHunt(tester, hunt['map']!);
    fake.server.serve('${huntPath}position/', hunt['fix']!);
    await tap(tester, find.text('Turn on GPS and compass'));
    phone.move(49.6075, 6.12722);
    await tester.pumpAndSettle();
    await tap(tester, find.byTooltip('Large map'));
    expect(find.byType(LargeMapPage), findsOneWidget);
    expect(find.text('284 m to go'), findsOneWidget);
    await tester.tap(find.byTooltip('Show where I am'));
    await tester.pumpAndSettle();

    // A teammate got there first.
    await hint(tester, fake, hunt['choice']!);
    expect(find.byType(LargeMapPage), findsNothing);
    await tester.pump(const Duration(seconds: 3));
    expect(find.text('What does she hold?'), findsOneWidget);
  });

  testWidgets('the coach opens the station while the scanner is open', (
    tester,
  ) async {
    final fake = await openHunt(tester, {
      ...hunt['station done']!,
      'celebration': null,
    });
    await tap(tester, find.text('Open scanner'));
    expect(find.byType(ScannerPage), findsOneWidget);
    await hint(tester, fake, {...hunt['scanned']!, 'notice': null});
    expect(find.byType(ScannerPage), findsNothing);
    expect(find.text('What would you order for your team?'), findsOneWidget);
  });

  testWidgets('a code opened with the camera of the phone', (tester) async {
    const station = '0b0e6f0c-5a0e-4a57-9d4c-0c2f3c1b9a11';
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    fake.server
      ..serve('/api/app/v1/cache/qr/$station/', hunt['scanned']!)
      ..serve(huntPath, {...hunt['scanned']!, 'notice': null});
    await openApp(tester, fake);
    unawaited(
      tester
          .state<NavigatorState>(find.byType(Navigator).first)
          .push(
            MaterialPageRoute<void>(
              builder: (_) => const HuntCodePage(station),
            ),
          ),
    );
    await tester.pumpAndSettle();
    expect(find.byType(HuntPage), findsOneWidget);
    expect(find.text('Code scanned — The bar unlocked!'), findsOneWidget);
  });

  testWidgets('the walk through the Christmas markets', (tester) async {
    final fake = await openHunt(tester, walk['lobby']!);
    expect(find.textContaining('Your partner changes'), findsOneWidget);
    expect(find.text('Copy code'), findsNothing);

    fake.server.serve('${huntPath}walk/', walk['navigate']!);
    await hint(tester, fake, walk['live']!);
    expect(find.text('Place de Paris · Niklosmaart'), findsOneWidget);
    expect(find.text('Station 1 of 4'), findsOneWidget);
    fake.server.serve('${huntPath}position/', hunt['arrived']!);
    await tap(tester, find.text('Turn on GPS and compass'));
    fake.server.serve('${huntPath}walk/', walk['waiting']!);
    phone.move(49.6058, 6.1296);
    await tester.pumpAndSettle();
    expect(
      sent(fake, 'position')['station_id'],
      walk['navigate']!['stationId'],
    );
    expect(find.text('Teams here: 1 of 2'), findsOneWidget);
    expect(native, ['arrived']);
    expect(phone.isListening, isFalse);

    fake.server.serve('${huntPath}walk/', walk['round']!);
    await tester.pump(const Duration(seconds: 5));
    await tester.pump();
    expect(find.text('Your partner'), findsOneWidget);
    expect(find.text('Player B'), findsOneWidget);
    expect(find.text('Round 1 of 7'), findsOneWidget);
    int secondsShown() => int.parse(
      tester.widget<Text>(find.textContaining('04:5')).data!.substring(3),
    );
    final left = secondsShown();
    await tester.pump(const Duration(seconds: 1));
    expect(secondsShown(), left - 1);
    expect(find.text('Card 1 of 3'), findsOneWidget);
    for (final card in ['Card 2 of 3', 'Card 3 of 3', 'Card 1 of 3']) {
      await tester.drag(find.byType(ListView).last, const Offset(0, -400));
      await tester.pump();
      await tester.tap(find.byType(OutlinedButton).last);
      await tester.pump();
      expect(find.text(card), findsOneWidget);
    }

    fake.server.serve('${huntPath}walk/', walk['change']!);
    await tester.pump(const Duration(seconds: 5));
    await tester.pump();
    expect(find.text('Find your next partner'), findsOneWidget);
    expect(find.text('Player C'), findsOneWidget);
    expect(find.text('Starts in'), findsOneWidget);

    fake.server.serve('${huntPath}walk/', {
      ...walk['change']!,
      'partner': null,
      'isSolo': true,
      'teamsMeet': true,
      'round': 4,
    });
    await tester.pump(const Duration(seconds: 5));
    await tester.pump();
    expect(find.text('Solo challenge'), findsOneWidget);
    expect(find.textContaining('Both teams meet'), findsOneWidget);

    fake.server.serve('${huntPath}walk/', walk['finale']!);
    await tester.pump(const Duration(seconds: 5));
    await tester.pump();
    expect(find.text(walk['finale']!['clue'] as String), findsOneWidget);
    fake.server.serve('${huntPath}walk/', walk['wrong word']!);
    await tester.enterText(find.byType(TextField), 'snow');
    await tap(tester, find.text('Open the cache'));
    expect(sent(fake, 'walk'), {'answer': 'snow'});
    expect(find.text('Try another word together.'), findsOneWidget);
    fake.server.serve('${huntPath}walk/', walk['finale']!);
    await tester.pump(const Duration(seconds: 5));
    await tester.pump();
    expect(find.text('Try another word together.'), findsOneWidget);
    fake.server.serve('${huntPath}walk/', walk['solved']!);
    await tester.enterText(find.byType(TextField), 'smile');
    await tap(tester, find.text('Open the cache'));
    expect(find.text('You opened the cache together!'), findsOneWidget);
  });

  testWidgets('the coach has to sort something out', (tester) async {
    final fake = await openHunt(
      tester,
      walk['live']!,
      walk: {...walk['navigate']!, 'phase': 'blocked'},
    );
    expect(find.text('The group has changed'), findsOneWidget);
    fake.server.serve('${huntPath}walk/', {'error': 'no_team'}, status: 403);
    await tester.pump(const Duration(seconds: 5));
    await tester.pump();
    expect(find.text("You can't join this group right now"), findsOneWidget);
  });

  testWidgets('every stage fits a small phone with large text', (tester) async {
    for (final locale in ['en', 'de', 'fr']) {
      final fake = await openHunt(
        tester,
        hunt['no team']!,
        locale: Locale(locale),
      );
      await useSmallPhone(tester);
      for (final name in [
        'waiting',
        'map',
        'choice',
        'hint',
        'station done',
        'photo',
        'finished',
      ]) {
        fake.server.serve(huntPath, hunt[name]!);
        await tester.pump(const Duration(seconds: 16));
        await tester.pump(const Duration(seconds: 3));
        await tester.pump(const Duration(seconds: 1));
        expect(tester.takeException(), isNull, reason: '$locale $name');
        if (find.byType(ErrorNotice).evaluate().isNotEmpty) fail(name);
        final next = find.byType(FilledButton);
        if (name == 'station done') {
          await tester.ensureVisible(next);
          await tester.tap(next);
          await tester.pumpAndSettle();
        }
      }
      for (final name in ['navigate', 'waiting', 'round', 'change', 'finale']) {
        fake.server
          ..serve(huntPath, walk['live']!)
          ..serve('${huntPath}walk/', walk[name]!);
        await tester.pump(const Duration(seconds: 16));
        await tester.pump();
        await tester.pump();
        expect(tester.takeException(), isNull, reason: '$locale $name');
      }
      await tester.pumpWidget(const SizedBox());
      tester.platformDispatcher.clearTextScaleFactorTestValue();
    }
  });
}
