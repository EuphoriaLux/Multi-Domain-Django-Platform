import 'dart:convert';

import 'package:crush_app/src/facebook_app.dart';
import 'package:crush_app/src/screens/sign_in_page.dart';
import 'package:crush_app/src/session.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';

const signIn = '/api/app/v1/auth/facebook/';
const ourApp = {'appId': '1', 'clientToken': 'c'};
const phone = MethodChannel('lu.crush.app/facebook');

void main() {
  /// Opens the app signed out on a phone where the Facebook app [answers].
  Future<({Session session, FakeServer server, MemoryStore store})> open(
    WidgetTester tester, {
    Object? ours = ourApp,
    bool installed = true,
    Future<String?> Function()? answers,
    OpenSignIn? openSignIn,
  }) async {
    tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(phone, (
      call,
    ) async {
      if (call.method == 'isInstalled') return installed;
      expect(call.method, 'signIn');
      expect(call.arguments, ourApp);
      return answers!();
    });
    addTearDown(
      () => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
        phone,
        null,
      ),
    );
    final fake = fakeSession(
      facebook: const FacebookApp(),
      openSignIn: openSignIn,
    );
    serveEverything(fake.server);
    fake.server.serve('/api/app/v1/config/', {
      'minSupportedVersion': '0.0.0',
      'facebook': ours,
      'signInWith': ['google', 'facebook'],
    });
    await openApp(tester, fake);
    expect(find.byType(SignInPage), findsOneWidget);
    return fake;
  }

  final button = find.text('Continue with Facebook');

  testWidgets('the Facebook app signs the member in', (tester) async {
    final fake = await open(tester, answers: () async => 'token');
    fake.server.serve(signIn, {'member': {}}, cookies: signedInCookies);

    await tester.tap(button);
    await tester.pumpAndSettle();

    expect(jsonDecode(fake.server.last(signIn).body), {'accessToken': 'token'});
    expect(fake.session.phase, SessionPhase.signedIn);
    expect(find.byType(SignInPage), findsNothing);
  });

  for (final (what, ours, installed) in [
    ('without the Facebook app', ourApp, false),
    ('when crush.lu switches it off', null, true),
  ]) {
    testWidgets('$what the browser does it', (tester) async {
      final opened = <Uri>[];
      await open(
        tester,
        ours: ours,
        installed: installed,
        openSignIn: (url, _, {fresh = false}) async {
          opened.add(url);
          throw PlatformException(code: 'CANCELED');
        },
      );
      await tester.tap(button);
      await tester.pumpAndSettle();
      expect(opened.single.queryParameters['provider'], 'facebook');
    });
  }

  testWidgets('changing one\'s mind at Facebook changes nothing', (
    tester,
  ) async {
    final fake = await open(tester, answers: () async => null);
    await tester.tap(button);
    await tester.pumpAndSettle();
    expect(fake.server.requests.where((r) => r.url.path == signIn), isEmpty);
    expect(find.byType(SnackBar), findsNothing);
    expect(
      tester
          .widget<FilledButton>(
            find.ancestor(of: button, matching: find.bySubtype<FilledButton>()),
          )
          .enabled,
      isTrue,
    );
  });

  testWidgets('somebody new goes on in the browser', (tester) async {
    final opened = <Uri>[];
    final fake = await open(
      tester,
      answers: () async => 'token',
      openSignIn: (url, _, {fresh = false}) async {
        opened.add(url);
        throw PlatformException(code: 'CANCELED');
      },
    );
    fake.server.serve(signIn, {'code': 'use_browser'}, status: 409);

    await tester.tap(button);
    // The question stands in front of a button that still turns.
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    expect(find.text('Continue in your browser'), findsOneWidget);
    expect(opened, isEmpty);

    await tester.tap(find.text('Open browser'));
    await tester.pumpAndSettle();
    expect(opened.single.path, '/api/mobile/android/auth/handoff/');
    expect(opened.single.queryParameters, isNot(contains('provider')));
    expect(fake.session.phase, SessionPhase.signedOut);
  });

  for (final (name, answers, status) in [
    ('Facebook', () => throw PlatformException(code: 'facebook'), 200),
    ('crush.lu', () async => 'token', 400),
  ]) {
    testWidgets('says so when $name refuses', (tester) async {
      final fake = await open(tester, answers: answers);
      fake.server.serve(signIn, {'code': 'refused'}, status: status);
      await tester.tap(button);
      await tester.pumpAndSettle();
      expect(
        find.text('Signing in did not work. Please try again.'),
        findsOneWidget,
      );
      expect(fake.session.phase, SessionPhase.signedOut);
    });
  }

  testWidgets('fits when the phone is small', (tester) async {
    await open(tester);
    await useSmallPhone(tester);
  });
}
