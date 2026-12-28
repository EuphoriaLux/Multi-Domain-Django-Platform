import 'dart:convert';

import 'package:crush_app/src/app.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:permission_handler_platform_interface/permission_handler_platform_interface.dart';

import 'fakes.dart';

class FakePermissions extends PermissionHandlerPlatform {
  FakePermissions(this.status);
  PermissionStatus status;
  int settingsOpened = 0;

  @override
  Future<bool> openAppSettings() async {
    settingsOpened++;
    return true;
  }

  @override
  Future<PermissionStatus> checkPermissionStatus(Permission permission) async =>
      status;

  @override
  Future<Map<Permission, PermissionStatus>> requestPermissions(
    List<Permission> permissions,
  ) async {
    status = PermissionStatus.granted;
    return {for (final permission in permissions) permission: status};
  }
}

const _channel = MethodChannel('lu.crush.app/push');

/// The native half.
class FakePhone {
  FakePhone({this.openedLink, this.permission = 'canAsk'}) {
    _messenger.setMockMethodCallHandler(
      _channel,
      (call) async => switch (call.method) {
        'openedLink' => openedLink,
        'token' => 'token-1',
        'permission' => permission,
        'ask' => permission = 'on',
        _ => throw MissingPluginException(),
      },
    );
    addTearDown(() => _messenger.setMockMethodCallHandler(_channel, null));
  }

  String? openedLink;
  String permission;

  static TestDefaultBinaryMessenger get _messenger =>
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  Future<void> tapNotification(String link) => _messenger.handlePlatformMessage(
    _channel.name,
    _channel.codec.encodeMethodCall(MethodCall('opened', link)),
    (_) {},
  );
}

void main() {
  const registered = '/api/mobile/android/devices/register/';

  Future<void> openApp(WidgetTester tester, dynamic session) async {
    tester.view.physicalSize = const Size(1170, 3600);
    tester.view.devicePixelRatio = 3;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(CrushApp(key: UniqueKey(), session: session));
    await tester.pumpAndSettle();
  }

  void serve(FakeServer server) {
    final event = fixture('event');
    server
      ..serve('/api/app/v1/home/', fixture('home'))
      ..serve('/api/app/v1/events/${event['id']}/', event)
      ..serve(registered, {'success': true})
      ..serve('/api/mobile/ios/devices/register/', {'success': true});
  }

  bool isRegistered(FakeServer server) =>
      server.requests.any((r) => r.url.path.endsWith('/devices/register/'));

  testWidgets('turning notifications on registers the phone', (tester) async {
    PermissionHandlerPlatform.instance = FakePermissions(
      PermissionStatus.denied,
    );
    FakePhone();
    final fake = fakeSession(signedIn: true, withPush: true);
    serve(fake.server);
    await openApp(tester, fake.session);
    expect(isRegistered(fake.server), isFalse);

    await tester.tap(find.text('Turn on'));
    await tester.pumpAndSettle();

    expect(find.text('Turn on notifications'), findsNothing);
    final request = fake.server.last(registered);
    expect(jsonDecode(request.body), {
      'registrationToken': 'token-1',
      'packageName': 'lu.crush.app.staging',
      'appVersion': '2.0.0',
      'appBuild': '7',
    });
    expect(request.headers['X-CSRFToken'], 'csrf-1');
  });

  testWidgets('"Not now" is respected on the next start', (tester) async {
    PermissionHandlerPlatform.instance = FakePermissions(
      PermissionStatus.denied,
    );
    FakePhone();
    final fake = fakeSession(signedIn: true, withPush: true);
    serve(fake.server);
    await openApp(tester, fake.session);
    await tester.tap(find.text('Not now'));
    await tester.pumpAndSettle();

    final next = fakeSession(signedIn: true, withPush: true, store: fake.store);
    serve(next.server);
    await openApp(tester, next.session);
    expect(find.text('Hello Lea'), findsOneWidget);
    expect(find.text('Turn on notifications'), findsNothing);
    expect(isRegistered(next.server), isFalse);
  });

  testWidgets('an allowed phone registers on every start', (tester) async {
    PermissionHandlerPlatform.instance = FakePermissions(
      PermissionStatus.granted,
    );
    FakePhone();
    final fake = fakeSession(signedIn: true, withPush: true);
    serve(fake.server);
    await openApp(tester, fake.session);
    expect(isRegistered(fake.server), isTrue);
    expect(find.text('Turn on notifications'), findsNothing);
  });

  testWidgets('a visitor is neither asked nor registered', (tester) async {
    PermissionHandlerPlatform.instance = FakePermissions(
      PermissionStatus.granted,
    );
    FakePhone();
    final fake = fakeSession(withPush: true);
    serve(fake.server);
    await openApp(tester, fake.session);
    expect(isRegistered(fake.server), isFalse);
  });

  testWidgets('the iPhone registers with its Apple token', (tester) async {
    FakePhone();
    final fake = fakeSession(signedIn: true, withPush: true, platform: 'ios');
    serve(fake.server);
    await openApp(tester, fake.session);
    await tester.tap(find.text('Turn on'));
    await tester.pumpAndSettle();
    final sent = jsonDecode(
      fake.server.last('/api/mobile/ios/devices/register/').body,
    );
    expect(sent, containsPair('deviceToken', 'token-1'));
    expect(sent, containsPair('bundleId', 'lu.crush.app.staging'));
  });

  testWidgets('a tapped notification opens its event', (tester) async {
    PermissionHandlerPlatform.instance = FakePermissions(
      PermissionStatus.granted,
    );
    final id = fixture('event')['id'];
    final phone = FakePhone(openedLink: '/en/events/$id/');
    final fake = fakeSession(signedIn: true, withPush: true);
    serve(fake.server);
    await openApp(tester, fake.session);
    expect(find.byType(EventPage), findsOneWidget);

    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.byType(EventPage), findsNothing);

    await phone.tapNotification('https://elsewhere.example/en/events/$id/');
    await tester.pumpAndSettle();
    expect(find.byType(EventPage), findsNothing);

    await phone.tapNotification('https://test.crush.lu/en/events/$id/');
    await tester.pumpAndSettle();
    expect(find.byType(EventPage), findsOneWidget);
  });
}
