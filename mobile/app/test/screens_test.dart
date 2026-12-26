import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/app.dart';
import 'package:crush_app/src/screens/shell.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:qr_flutter/qr_flutter.dart';

import 'fakes.dart';

void serveEverything(FakeServer server) {
  final event = fixture('event');
  server
    ..serve('/api/app/v1/home/', fixture('home'))
    ..serve('/api/app/v1/events/', fixture('events'))
    ..serve('/api/app/v1/bookings/', fixture('bookings'))
    ..serve('/api/app/v1/events/${event['id']}/', event)
    ..serve('/api/app/v1/events/${event['id']}/ticket/', fixture('ticket'));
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

void main() {
  testWidgets('a visitor can look at events and is asked to sign in to book', (
    tester,
  ) async {
    final fake = fakeSession();
    serveEverything(fake.server);
    // What the server sends to a visitor: no booking, no address.
    final event = fixture('event')
      ..['booking'] = null
      ..['hasTicket'] = false
      ..['place'] = {'name': 'Luxembourg', 'address': null, 'canton': 'x'};
    fake.server
      ..serve('/api/app/v1/events/', {
        'items': [event],
      })
      ..serve('/api/app/v1/events/${event['id']}/', event);
    await openApp(tester, fake);

    await tester.tap(find.text('Look at the events first'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Quiz Night').first);
    await tester.pumpAndSettle();

    expect(find.text('Sign in to book'), findsOneWidget);
    expect(find.textContaining('Sign in to see the venue'), findsOneWidget);
    expect(find.text('Open the map'), findsNothing);
  });

  testWidgets('home leads to the ticket with its QR code', (tester) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    await openApp(tester, fake);
    expect(find.text('Hello Lea'), findsOneWidget);

    await tester.tap(find.text('View ticket'));
    await tester.pumpAndSettle();

    final ticket = fixture('ticket');
    expect(find.text('Ticket number ${ticket['number']}'), findsOneWidget);
    expect(find.byType(QrImageView), findsOneWidget);
    // Booked, but the 15 euros are still open.
    expect(find.text('Pay now'), findsOneWidget);
  });

  testWidgets('offline, the app starts with the saved ticket', (tester) async {
    final online = fakeSession(signedIn: true);
    serveEverything(online.server);
    await openApp(tester, online);

    final fake = fakeSession(signedIn: true);
    fake.store.values.addAll(online.store.values);
    fake.server.offline = true;
    await tester.pumpWidget(const SizedBox());
    await openApp(tester, fake);
    expect(find.textContaining('last saved version'), findsOneWidget);

    await tester.tap(find.text('View ticket'));
    await tester.pumpAndSettle();
    expect(find.byType(QrImageView), findsOneWidget);
  });

  testWidgets('offline without a copy says so and can try again', (
    tester,
  ) async {
    final fake = fakeSession(signedIn: true);
    fake.server.offline = true;
    await openApp(tester, fake);
    expect(find.text('No connection'), findsOneWidget);

    fake.server.offline = false;
    serveEverything(fake.server);
    await tester.tap(find.text('Try again'));
    await tester.pumpAndSettle();
    expect(find.text('Hello Lea'), findsOneWidget);
  });

  testWidgets('a member without a session lands on the sign-in screen', (
    tester,
  ) async {
    final fake = fakeSession(signedIn: true);
    fake.server.serve('/api/app/v1/home/', {'code': 'signed_out'}, status: 401);
    await openApp(tester, fake);
    expect(find.byType(Shell), findsNothing);
    expect(find.text('Sign in or join'), findsOneWidget);
  });

  testWidgets('missing consent sends the member to the website', (
    tester,
  ) async {
    final fake = fakeSession(signedIn: true);
    fake.server.serve('/api/app/v1/home/', {
      'code': 'consent_required',
    }, status: 403);
    await openApp(tester, fake);
    expect(find.text('One more step on Crush.lu'), findsOneWidget);
  });

  testWidgets('my events lists bookings with their status', (tester) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    await openApp(tester, fake);
    await tester.tap(find.text('Events'));
    await tester.pumpAndSettle();
    expect(find.text('Mixer'), findsWidgets);

    await tester.tap(find.text('My events'));
    await tester.pumpAndSettle();
    expect(find.text('Confirmed'), findsWidgets);
    await tester.scrollUntilVisible(
      find.text('Past'),
      300,
      scrollable: find.byType(Scrollable).last,
    );
    expect(find.text('Attended'), findsOneWidget);
  });

  for (final (language, button) in [
    ('de', 'Platz buchen'),
    ('fr', 'Réserver ma place'),
  ]) {
    testWidgets('speaks $language, also with large text', (tester) async {
      final fake = fakeSession(signedIn: true);
      serveEverything(fake.server);
      final Json event = fixture('event')
        ..['booking'] = null
        ..['hasTicket'] = false;
      fake.server.serve('/api/app/v1/events/${event['id']}/', event);
      tester.platformDispatcher.textScaleFactorTestValue = 1.6;
      addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);

      await openApp(tester, fake, locale: Locale(language));
      await tester.tap(find.text('Quiz Night').first);
      await tester.pumpAndSettle();

      expect(find.text(button), findsOneWidget);
      expect(
        fake.server.last('/api/app/v1/home/').headers['Accept-Language'],
        language,
      );
    });
  }
}
