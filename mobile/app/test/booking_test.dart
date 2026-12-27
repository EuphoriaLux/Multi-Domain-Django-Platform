import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/screens/booking_page.dart';
import 'package:crush_app/src/screens/crush_id_page.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';

typedef Fake = ({dynamic session, FakeServer server, MemoryStore store});

const eventPath = '/api/app/v1/events/1';
const checkout = 'https://www.mollie.com/checkout/select-method/x';

/// An event as a member without a booking sees it.
Json freeEvent({String availability = 'open', Json? blocked}) =>
    fixture('event')
      ..['booking'] = null
      ..['hasTicket'] = false
      ..['seat'] = null
      ..['availability'] = availability
      ..['blocked'] = blocked;

Json toPay() => {...fixture('event_to_pay'), 'id': 1};

/// Opens the event from the start page.
Future<Fake> openEvent(
  WidgetTester tester,
  Json event, {
  void Function(FakeServer server)? serve,
}) async {
  final fake = fakeSession(signedIn: true);
  serveEverything(fake.server);
  fake.server.serve('$eventPath/', event);
  serve?.call(fake.server);
  await openApp(tester, fake);
  await tester.tap(find.text('Quiz Night').last);
  await tester.pumpAndSettle();
  expect(find.byType(EventPage), findsOneWidget);
  return fake;
}

Future<void> tapOn(WidgetTester tester, String label) async {
  final finder = find.text(label);
  if (finder.evaluate().isEmpty) {
    await tester.scrollUntilVisible(
      finder,
      200,
      scrollable: find.byType(Scrollable).last,
    );
  }
  await tester.ensureVisible(finder.last);
  await tester.pumpAndSettle();
  await tester.tap(finder.last);
  await tester.pumpAndSettle();
}

Json sent(FakeServer server, String path) =>
    jsonDecode(server.last(path).body) as Json;

int asked(FakeServer server, String path) =>
    server.requests.where((request) => request.url.path == path).length;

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

void main() {
  testWidgets('a member books a place and pays for it', (tester) async {
    final opened = fakeBrowser(tester);
    final fake = await openEvent(
      tester,
      freeEvent(),
      serve: (server) => server
        ..serve('$eventPath/booking/', fixture('booking'))
        ..serve('$eventPath/pay/', {'url': checkout, 'message': null})
        ..serve('$eventPath/payment-check/', {
          'message': 'Payment completed successfully!',
          'paid': true,
        }),
    );

    await tapOn(tester, 'Book my place');
    expect(find.text('Event Fee: €15.00'), findsOneWidget);
    expect(find.text('Event is Full'), findsOneWidget);
    await tapOn(tester, 'Wine Lover');
    await tester.enterText(find.byType(TextField), 'No nuts');

    fake.server
      ..serve('$eventPath/booking/', fixture('booking_done'))
      ..serve('$eventPath/', toPay());
    await tapOn(tester, 'Join Waitlist');
    expect(sent(fake.server, '$eventPath/booking/'), {
      'menu_option': '2',
      'dietary_restrictions': 'No nuts',
    });
    expect(find.text('Your Spot Is Reserved!'), findsOneWidget);

    await tapOn(tester, 'View details');
    expect(find.byType(BookingPage), findsNothing);
    expect(find.text('Payment due — €15.00'), findsOneWidget);

    await tapOn(tester, 'Pay with Card (15.00 EUR)');
    expect(sent(fake.server, '$eventPath/pay/'), {'payment_method': 'card'});
    expect(opened, [checkout]);
    expect(asked(fake.server, '$eventPath/payment-check/'), 0);

    // Back from the browser the app asks once whether the money arrived.
    fake.server.serve('$eventPath/', fixture('event'));
    await leaveAndReturn(tester, link: '/payments/mollie/return/?ref=x&app=1');
    expect(find.byType(EventPage), findsOneWidget);
    expect(asked(fake.server, '$eventPath/payment-check/'), 1);
    expect(find.text('Payment completed successfully!'), findsOneWidget);
    await leaveAndReturn(tester);
    expect(asked(fake.server, '$eventPath/payment-check/'), 1);
  });

  testWidgets('paying straight after booking leads back to the event', (
    tester,
  ) async {
    final opened = fakeBrowser(tester);
    // The form and the answer to it come from the same address.
    final fake = await openEvent(
      tester,
      freeEvent(),
      serve: (server) => server
        ..answers['$eventPath/booking/'] = ((request) => FakeServer.json(
          fixture(request.method == 'GET' ? 'booking' : 'booking_done'),
        ))
        ..serve('$eventPath/pay/', {'url': checkout, 'message': null})
        ..serve('$eventPath/payment-check/', {'message': null, 'paid': false}),
    );
    await tapOn(tester, 'Book my place');
    await tapOn(tester, 'Join Waitlist');
    await tapOn(tester, 'Pay with Card (15.00 EUR)');
    expect(opened, [checkout]);
    fake.server.serve('$eventPath/', toPay());
    await leaveAndReturn(tester);
    expect(find.byType(BookingPage), findsNothing);
    expect(find.text('No payment confirmation yet'), findsOneWidget);
  });

  testWidgets('Crush Credit pays without a page', (tester) async {
    final fake = await openEvent(
      tester,
      toPay(),
      serve: (server) => server.serve('$eventPath/pay/', {
        'url': null,
        'message': 'Payment completed successfully!',
      }),
    );
    fake.server.serve('$eventPath/', fixture('event')..['seat'] = null);
    await tapOn(tester, 'Pay with Crush Credit');
    expect(sent(fake.server, '$eventPath/pay/'), {'payment_method': 'credit'});
    expect(find.text('Payment completed successfully!'), findsOneWidget);
    expect(find.text('Pay with Crush Credit'), findsNothing);
  });

  testWidgets('a browser that does not open is said, not swallowed', (
    tester,
  ) async {
    fakeBrowser(tester, works: false);
    final fake = await openEvent(
      tester,
      toPay(),
      serve: (server) =>
          server.serve('$eventPath/pay/', {'url': checkout, 'message': null}),
    );
    await tapOn(tester, 'Pay with Card (15.00 EUR)');
    expect(find.textContaining('Something went wrong'), findsOneWidget);
    expect(fake.session.openPayments, isEmpty);
  });

  testWidgets('an answer the server refuses is marked', (tester) async {
    final fake = await openEvent(
      tester,
      freeEvent(availability: 'apply'),
      serve: (server) =>
          server.serve('$eventPath/booking/', fixture('booking_dates')),
    );
    await tapOn(tester, 'Apply for this evening');
    expect(find.text('18 – 99'), findsOneWidget);
    await tapOn(tester, 'Female');
    await tapOn(tester, 'Non-binary');
    await tapOn(tester, 'Female');
    await tapOn(tester, 'Deutsch');
    await tester.ensureVisible(find.byType(RangeSlider));
    await tester.pumpAndSettle();
    final slider = tester.getRect(find.byType(RangeSlider));
    await tester.dragFrom(
      slider.centerRight - const Offset(24, 0),
      Offset(-slider.width / 2, 0),
    );
    await tester.pumpAndSettle();
    expect(find.text('18 – 99'), findsNothing);

    fake.server.serve('$eventPath/booking/', fixture('booking_invalid'));
    await tapOn(tester, 'Submit Application');
    final body = sent(fake.server, '$eventPath/booking/');
    expect(body['preferred_genders'], ['NB']);
    expect(body['languages'], ['en', 'de']);
    final [low, high] = body['preferred_age'] as List;
    expect(low, 18);
    expect(high, inExclusiveRange(40, 70));
    expect(find.text('Please check the marked answers.'), findsOneWidget);
    expect(
      find.text('Ensure this value is greater than or equal to 18.'),
      findsOneWidget,
    );
    // What the member picked is still there.
    expect(find.text('18 – $high'), findsOneWidget);
  });

  testWidgets('a place on the waitlist has a number', (tester) async {
    final done = fixture('booking_done');
    (done['done'] as Json).addAll({
      'status': 'waitlist',
      'title': "You're on the Waitlist!",
      'position': 3,
      'payment': null,
    });
    await openEvent(
      tester,
      freeEvent(availability: 'waitlist'),
      serve: (server) => server.answers['$eventPath/booking/'] = (request) =>
          FakeServer.json(request.method == 'GET' ? fixture('booking') : done),
    );
    await tapOn(tester, 'Join the waitlist');
    await tapOn(tester, 'Join Waitlist');
    expect(find.text('#3'), findsOneWidget);
    expect(find.textContaining('Pay with'), findsNothing);
  });

  testWidgets('a question appears with the checkbox it belongs to', (
    tester,
  ) async {
    final form = fixture('booking')
      ..['sections'] = [
        {
          'title': 'Guest Information',
          'text': '',
          'fields': [
            {
              'name': 'bringing_guest',
              'kind': 'check',
              'label': "I'm bringing a guest",
              'value': false,
              'error': null,
            },
            {
              'name': 'guest_name',
              'kind': 'text',
              'label': "Guest's Name",
              'value': '',
              'error': null,
              'hint': "Enter your guest's name",
              'shownWith': 'bringing_guest',
            },
          ],
        },
      ];
    final fake = await openEvent(
      tester,
      freeEvent(),
      serve: (server) => server.serve('$eventPath/booking/', form),
    );
    await tapOn(tester, 'Book my place');
    expect(find.byType(TextField), findsNothing);
    await tapOn(tester, "I'm bringing a guest");
    await tester.enterText(find.byType(TextField), 'Sam');
    await tapOn(tester, 'Join Waitlist');
    expect(sent(fake.server, '$eventPath/booking/'), {
      'bringing_guest': true,
      'guest_name': 'Sam',
    });
  });

  testWidgets('who cannot book sees why and where to go', (tester) async {
    await openEvent(
      tester,
      freeEvent(blocked: fixture('event_blocked')['blocked'] as Json),
    );
    expect(find.textContaining('for verified members only'), findsOneWidget);
    expect(find.text('Book my place'), findsNothing);
    await tapOn(tester, 'Get verified');
    expect(find.byType(CrushIdPage), findsOneWidget);
  });

  testWidgets('a reason that comes with the form is shown too', (tester) async {
    final fake = await openEvent(
      tester,
      freeEvent(),
      serve: (server) => server.serve('$eventPath/booking/', {
        'code': 'closed',
        'message': 'Registration is closed for this event.',
      }, status: 409),
    );
    await tapOn(tester, 'Book my place');
    expect(find.text('Registration is closed for this event.'), findsOneWidget);

    // Too many tries: the answer has another shape.
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    fake.server.answers['$eventPath/booking/'] = (request) =>
        request.method == 'GET'
        ? FakeServer.json(fixture('booking'))
        : FakeServer.json({
            'error': 'Too many attempts. Please wait.',
            'error_code': 'rate_limited',
          }, status: 429);
    await tapOn(tester, 'Book my place');
    await tapOn(tester, 'Join Waitlist');
    expect(find.text('Too many attempts. Please wait.'), findsOneWidget);
    expect(find.byType(BookingPage), findsOneWidget);
  });

  testWidgets('cancelling says first what happens to the money', (
    tester,
  ) async {
    final fake = await openEvent(
      tester,
      toPay(),
      serve: (server) => server.serve('$eventPath/cancel/', fixture('cancel')),
    );
    await tapOn(tester, 'Cancel Registration');
    expect(find.textContaining('15.00 EUR back'), findsOneWidget);
    await tapOn(tester, 'Keep my seat');
    expect(asked(fake.server, '$eventPath/cancel/'), 1);

    // The terms changed while the member was reading.
    await tapOn(tester, 'Cancel Registration');
    fake.server.answers['$eventPath/cancel/'] = (request) =>
        request.method == 'GET'
        ? FakeServer.json(
            fixture('cancel')
              ..['outcome'] = 'late'
              ..['money'] = 'No refund: the event starts soon.',
          )
        : FakeServer.json({
            'code': 'terms_changed',
            'message': 'Please check again.',
          }, status: 409);
    await tapOn(tester, 'Yes, Cancel Registration');
    expect(find.text('Please check again.'), findsOneWidget);
    expect(find.text('No refund: the event starts soon.'), findsOneWidget);
    // Until the message no longer covers the button.
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();

    fake.server
      ..serve('$eventPath/cancel/', {'message': 'Your place is released.'})
      ..serve('$eventPath/', freeEvent());
    await tapOn(tester, 'Yes, Cancel Registration');
    expect(sent(fake.server, '$eventPath/cancel/'), {'outcome': 'late'});
    expect(find.text('Your place is released.'), findsOneWidget);
    expect(find.text('Book my place'), findsOneWidget);
  });

  testWidgets('a member says they are coming and checks the payment', (
    tester,
  ) async {
    final fake = await openEvent(
      tester,
      toPay(),
      serve: (server) => server
        ..serve('$eventPath/coming/', {'message': 'See you there!'})
        ..serve('$eventPath/payment-check/', {
          'message': 'There is no payment confirmation yet.',
          'paid': false,
        }),
    );
    await tapOn(tester, 'Check again');
    expect(find.text('There is no payment confirmation yet.'), findsOneWidget);
    await tapOn(tester, "Yes, I'm coming");
    expect(find.text('See you there!'), findsOneWidget);
    expect(asked(fake.server, '$eventPath/coming/'), 1);
  });

  testWidgets('a link to the booking opens it above the event', (tester) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    fake.server
      ..serve('$eventPath/', freeEvent())
      ..serve('$eventPath/booking/', fixture('booking'));
    await openApp(tester, fake);
    await tester.binding.handlePushRoute('/en/events/1/register/');
    await tester.pumpAndSettle();
    expect(find.byType(BookingPage), findsOneWidget);
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.byType(EventPage), findsOneWidget);
    expect(find.text('Book my place'), findsOneWidget);
  });

  testWidgets('everything fits a small phone with large text', (tester) async {
    tester.platformDispatcher.textScaleFactorTestValue = 1.6;
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    final fake = await openEvent(
      tester,
      toPay(),
      serve: (server) => server
        ..serve('$eventPath/cancel/', fixture('cancel'))
        ..serve('$eventPath/booking/', fixture('booking')),
    );
    tester.view.physicalSize = const Size(320 * 3, 568 * 3);
    await tester.pumpAndSettle();
    expect(find.text('Payment due — €15.00'), findsOneWidget);
    await tapOn(tester, 'Cancel Registration');
    await tapOn(tester, 'Keep my seat');
    fake.server.serve('$eventPath/', freeEvent());
    await leaveAndReturn(tester);
    await tapOn(tester, 'Book my place');
    await tapOn(tester, 'Wine Lover');
    fake.server.serve('$eventPath/booking/', fixture('booking_dates'));
    await leaveAndReturn(tester);
    await tapOn(tester, 'Female');
    fake.server.serve('$eventPath/booking/', fixture('booking_done'));
    await tapOn(tester, 'Submit Application');
    expect(find.text('Your Spot Is Reserved!'), findsOneWidget);
  });
}
