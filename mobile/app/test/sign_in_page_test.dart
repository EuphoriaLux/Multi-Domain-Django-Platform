import 'dart:async';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/app.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:crush_app/src/screens/sign_in_page.dart';
import 'package:crush_app/src/session.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';

const exchange = '/api/app/v1/auth/exchange/';
const everybody = ['luxid', 'apple', 'facebook', 'google', 'microsoft'];

void main() {
  /// Opens the app signed out. The browser notes what it was asked for and
  /// brings the member back, if they don't close it.
  Future<({Session session, List<(Map<String, String>, bool)> asked})> open(
    WidgetTester tester, {
    Object? names = everybody,
    bool signsIn = true,
    bool signedIn = false,
    int status = 200,
    Json? event,
    Locale locale = const Locale('en'),
  }) async {
    final asked = <(Map<String, String>, bool)>[];
    final fake = fakeSession(
      signedIn: signedIn,
      openSignIn: (url, _, {fresh = false}) async {
        asked.add((url.queryParameters, fresh));
        if (!signsIn) throw PlatformException(code: 'CANCELED');
        return 'crushlustaging://auth?code=c';
      },
    );
    serveEverything(fake.server);
    if (event != null) {
      fake.server
        ..serve('/api/app/v1/events/', {
          'items': [event],
        })
        ..serve('/api/app/v1/events/${event['id']}/', event);
    }
    fake.server
      ..serve('/api/app/v1/config/', {
        'minSupportedVersion': '0.0.0',
        'signInWith': names,
      })
      ..serve('/api/app/v1/auth/sign-out/', {'ok': true})
      ..serve(
        exchange,
        {'member': {}},
        status: status,
        cookies: signedInCookies,
      );
    await openApp(tester, fake, locale: locale);
    return (session: fake.session, asked: asked);
  }

  List<String> buttons(WidgetTester tester) => [
    for (final button in tester.widgetList(find.byType(FilledButton)))
      tester
          .widget<Text>(
            find
                .descendant(
                  of: find.byWidget(button),
                  matching: find.byType(Text),
                )
                .first,
          )
          .data!,
  ];

  testWidgets('has the buttons of the website\'s sign-in page', (tester) async {
    await open(tester);
    expect(buttons(tester), [
      'Continue with LuxID',
      'Continue with Apple',
      'Continue with Facebook',
      'Continue with Google',
      'Continue with Microsoft',
      'Continue with email',
    ]);
    expect(find.text('or continue with'), findsOneWidget);
  });

  testWidgets('leaves out what it does not know', (tester) async {
    await open(tester, names: ['google', 'myspace', 7]);
    expect(buttons(tester), ['Continue with Google', 'Continue with email']);
    expect(find.text('or continue with'), findsNothing);
  });

  testWidgets('an older server has its sign-in page only', (tester) async {
    final app = await open(tester, names: null);
    expect(buttons(tester), ['Sign in or join']);
    await tester.tap(find.text('Sign in or join'));
    await tester.pumpAndSettle();
    expect(app.asked.single.$1, isNot(contains('provider')));
  });

  for (final (button, provider) in [
    ('Continue with LuxID', 'luxid'),
    ('Continue with Google', 'google'),
    ('Continue with Facebook', 'facebook'),
    ('Continue with email', null),
  ]) {
    testWidgets('$button signs in', (tester) async {
      final app = await open(tester);
      await tester.tap(find.text(button));
      await tester.pumpAndSettle();
      final (query, fresh) = app.asked.single;
      expect(query['provider'], provider);
      expect(query, isNot(contains('anew')));
      expect(fresh, isFalse);
      expect(app.session.phase, SessionPhase.signedIn);
      expect(find.byType(SignInPage), findsNothing);
    });
  }

  testWidgets('closing the browser changes nothing', (tester) async {
    await open(tester, signsIn: false);
    await tester.tap(find.text('Continue with Google'));
    await tester.pumpAndSettle();
    expect(find.byType(SnackBar), findsNothing);
    expect(
      tester
          .widgetList<FilledButton>(find.byType(FilledButton))
          .every((button) => button.enabled),
      isTrue,
    );
  });

  for (final (button, query, fresh) in [
    // Google lets the member choose the account, without the password.
    ('Continue with Google', containsPair('anew', '1'), false),
    ('Continue with email', isNot(contains('anew')), true),
  ]) {
    testWidgets('after signing out: $button', (tester) async {
      final app = await open(tester, signedIn: true);
      await app.session.signOut();
      await tester.pumpAndSettle();
      await tester.tap(find.text(button));
      await tester.pumpAndSettle();
      expect(app.asked.single.$1, query);
      expect(app.asked.single.$2, fresh);
    });
  }

  for (final (names, asks) in [(everybody, true), (null, false)]) {
    testWidgets('signing in from an event with $names', (tester) async {
      final app = await open(
        tester,
        names: names,
        event: fixture('event')
          ..['booking'] = null
          ..['hasTicket'] = false,
      );
      await tester.tap(find.text('Look at the events first'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Quiz Night').first);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Sign in to book'));
      await tester.pumpAndSettle();
      if (asks) {
        expect(app.asked, isEmpty);
        await tester.tap(find.text('Continue with Apple'));
        await tester.pumpAndSettle();
      }
      expect(app.asked.single.$1['provider'], asks ? 'apple' : null);
      // They are still at the event, which knows them now.
      expect(app.session.phase, SessionPhase.signedIn);
      expect(find.byType(EventPage), findsOneWidget);
      expect(find.byType(BottomSheet), findsNothing);
      expect(find.text('Sign in to book'), findsNothing);
    });
  }

  testWidgets('a failure at an event is not hidden behind the sheet', (
    tester,
  ) async {
    final app = await open(
      tester,
      status: 400,
      event: fixture('event')..['booking'] = null,
    );
    await tester.tap(find.text('Look at the events first'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Quiz Night').first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Sign in to book'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Continue with Apple'));
    await tester.pumpAndSettle();
    expect(app.session.phase, SessionPhase.signedOut);
    expect(find.byType(BottomSheet), findsNothing);
    expect(
      find.text('Signing in did not work. Please try again.'),
      findsOneWidget,
    );
  });

  testWidgets('leads to the terms in the member\'s language', (tester) async {
    final browser = fakeBrowser(tester);
    await open(tester, locale: const Locale('de'));
    for (final name in ['Nutzungsbedingungen', 'Datenschutzerklärung']) {
      await tester.tapOnText(find.textRange.ofSubstring(name));
    }
    await tester.pumpAndSettle();
    expect(browser, [
      'https://test.crush.lu/de/terms-of-service/',
      'https://test.crush.lu/de/privacy-policy/',
    ]);
  });

  testWidgets('waits a moment for the buttons, not longer', (tester) async {
    final fake = fakeSession();
    final answer = Completer<void>();
    fake.server.wait = answer.future;
    await tester.pumpWidget(CrushApp(session: fake.session));
    await tester.pump(const Duration(seconds: 2));
    expect(find.byType(SignInPage), findsNothing);
    await tester.pump(const Duration(seconds: 2));
    expect(find.byType(SignInPage), findsOneWidget);
    answer.complete();
    await tester.pumpAndSettle();
  });

  testWidgets('fits when the phone is small', (tester) async {
    await open(tester);
    await useSmallPhone(tester);
  });
}
