import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/notifications_page.dart';
import 'package:crush_app/src/screens/server_page.dart';
import 'package:crush_app/src/screens/shell.dart';
import 'package:crush_app/src/screens/sign_in_page.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';
import 'server_screens.dart';

const webSession = '/api/app/v1/auth/web-session/';
const once = 'https://test.crush.lu/api/mobile/android/auth/complete/code/';

/// The app has no web pages: what it has no screen for opens in the phone's
/// browser.
void main() {
  for (final (what, path) in [
    ('a page without a screen', '/en/privacy-policy/'),
    ('linking an account', '/accounts/luxid/login/?process=connect'),
  ]) {
    testWidgets('$what opens in the browser', (tester) async {
      final browser = fakeBrowser(tester);
      final fake = await open(
        tester,
        path,
        serve: (server) => server.serve(webSession, {'url': once}),
      );
      expect(browser, [once]);
      expect(fake.server.lastSentTo(webSession), {'next': path});
      // Whoever comes back finds what was there before.
      expect(find.byType(ServerPage), findsNothing);
      expect(find.byType(Shell), findsOneWidget);
    });
  }

  testWidgets('says when it could not open the page', (tester) async {
    fakeBrowser(tester, works: false);
    await open(
      tester,
      '/en/privacy-policy/',
      serve: (server) => server.serve(webSession, {'url': once}),
    );
    expect(find.textContaining('Something went wrong'), findsOneWidget);
  });

  testWidgets('a sign-in link leads to the start page', (tester) async {
    await open(tester, '/en/notifications/', serve: (_) {});
    openCrushPath(
      tester.state<NavigatorState>(find.byType(Navigator)),
      '/en/login/?next=/en/events/',
    );
    await tester.pumpAndSettle();
    expect(find.byType(NotificationsPage), findsNothing);
    expect(find.byType(Shell), findsOneWidget);
  });

  testWidgets('a link waits until the visitor is signed in', (tester) async {
    final fake = fakeSession(
      openSignIn: (_, _, {fresh = false}) async =>
          'lu.crush.app.staging://auth?code=1',
    );
    serveEverything(fake.server);
    fake.server.serve('/api/app/v1/auth/exchange/', <String, Object?>{
      'ok': true,
    }, cookies: signedInCookies);
    await openApp(tester, fake);
    await leaveAndReturn(
      tester,
      link: 'https://test.crush.lu/en/notifications/',
    );
    expect(find.byType(SignInPage), findsOneWidget);

    await tap(tester, find.text('Sign in or join'));
    expect(find.byType(NotificationsPage), findsOneWidget);
    expect(fake.session.wantedPath, isNull);
  });

  for (final (who, store) in [
    ('members', 'https://play.google.com/store/apps/details?id=lu.crush.app'),
    ('testers', ''),
  ]) {
    testWidgets('a version that is too old, for $who', (tester) async {
      final browser = fakeBrowser(tester);
      final fake = fakeSession(signedIn: true);
      fake.server.serve('/api/app/v1/config/', {
        'minSupportedVersion': '2.0.1',
        'storeUrl': store,
      });
      await openApp(tester, fake);
      expect(find.text('Please update the app'), findsOneWidget);
      // Testers get a new version by invitation, not from the store.
      final button = find.text('Update now');
      expect(button, store.isEmpty ? findsNothing : findsOneWidget);
      if (store.isNotEmpty) await tester.tap(button);
      expect(browser, [if (store.isNotEmpty) store]);
    });
  }
}
