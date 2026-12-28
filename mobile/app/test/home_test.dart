import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/call_page.dart';
import 'package:crush_app/src/screens/cancel_page.dart';
import 'package:crush_app/src/screens/coach_change_page.dart';
import 'package:crush_app/src/screens/deck_page.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:crush_app/src/screens/events_page.dart';
import 'package:crush_app/src/screens/match_page.dart';
import 'package:crush_app/src/screens/matches_page.dart';
import 'package:crush_app/src/screens/notifications_page.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

import 'fakes.dart';

const homePath = '/api/app/v1/home/';
const notificationsPath = '/api/app/v1/notifications/';
const callPath = '/api/app/v1/call/';
const coachChangePath = '/api/app/v1/coach-change/';
const matchesPath = '/api/app/v1/matches/';

/// The app of a member who has everything the start page can show.
Future<FakeServer> start(
  WidgetTester tester, {
  String? path,
  Locale locale = const Locale('en'),
  void Function(FakeServer server)? serve,
}) async {
  WebViewPlatform.instance = FakePages();
  final fake = fakeSession(signedIn: true);
  serveEverything(fake.server);
  fake.server
    ..serve(homePath, fixture('home_full'))
    ..serve(notificationsPath, fixture('notifications'))
    ..serve(callPath, fixture('call'))
    ..serve(coachChangePath, fixture('coach_change'))
    ..serve(matchesPath, fixture('matches')['matches'] as Json)
    ..serve('/api/app/v1/auth/web-session/', {
      'url': 'https://test.crush.lu/one-time/',
    });
  serve?.call(fake.server);
  await openApp(tester, fake, locale: locale);
  if (path != null) {
    openCrushPath(tester.state<NavigatorState>(find.byType(Navigator)), path);
    await tester.pumpAndSettle();
  }
  return fake.server;
}

List<Object?> sentTo(FakeServer server, String path) => [
  for (final request in server.requests)
    if (request.method == 'POST' && request.url.path == path)
      jsonDecode(request.body),
];

Future<void> tapText(WidgetTester tester, String text) async {
  final button = find.text(text);
  await tester.ensureVisible(button);
  await tester.pump();
  await tester.tap(button);
  await tester.pumpAndSettle();
}

/// Down to where [text] is, on a list that builds only what is visible.
Future<void> scrollTo(WidgetTester tester, String text) async {
  await tester.scrollUntilVisible(
    find.text(text),
    200,
    scrollable: find.byType(Scrollable).last,
  );
  await tester.pumpAndSettle();
}

Future<void> goBack(WidgetTester tester) async {
  await tester.pageBack();
  await tester.pumpAndSettle();
}

void main() {
  group('the start page', () {
    testWidgets('a card sends what its button says', (tester) async {
      const resume = '${homePath}resume/';
      final server = await start(
        tester,
        serve: (server) => server.serve(resume, {'message': 'Welcome back!'}),
      );
      server.serve(homePath, {...fixture('home_full'), 'cards': <Json>[]});
      await tapText(tester, 'Resume');
      expect(sentTo(server, resume), hasLength(1));
      expect(find.text('Welcome back!'), findsOneWidget);
      // The page was asked for again.
      expect(find.text('Resume'), findsNothing);
    });

    testWidgets('a card that could not send stays', (tester) async {
      const resume = '${homePath}resume/';
      await start(
        tester,
        serve: (server) => server.serve(resume, {
          'code': 'refused',
          'message': 'Not now.',
        }, status: 409),
      );
      await tapText(tester, 'Resume');
      expect(find.text('Not now.'), findsOneWidget);
      expect(
        tester
            .widget<FilledButton>(find.widgetWithText(FilledButton, 'Resume'))
            .onPressed,
        isNotNull,
      );
    });

    testWidgets('cards and numbers lead to screens', (tester) async {
      await start(tester);
      await tapText(tester, 'View all requests');
      expect(find.byType(MatchesPage), findsOneWidget);
      await goBack(tester);

      await scrollTo(tester, 'Attended');
      await tapText(tester, 'Attended');
      expect(find.byType(EventsPage), findsWidgets);
      // On the member's own bookings.
      expect(find.text('Confirmed'), findsWidgets);
      await goBack(tester);

      // The numbers have the way to the matches already.
      expect(find.text('My matches'), findsNothing);
    });

    testWidgets('the coach can be written to and changed', (tester) async {
      final browser = fakeBrowser(tester);
      final home = fixture('home_full');
      home['coach'] = {
        ...home['coach'] as Json,
        'languages': ['Deutsch', 'Français'],
        'whatsapp': {
          'button': 'Message on WhatsApp',
          'text': 'Usually answers the same day.',
          'url': 'https://wa.me/352621000000',
        },
      };
      await start(tester, serve: (server) => server.serve(homePath, home));
      await scrollTo(tester, 'Speaks: Deutsch · Français');
      await scrollTo(tester, 'Contact Coach');
      await tapText(tester, 'Contact Coach');
      await scrollTo(tester, 'Message on WhatsApp');
      await tapText(tester, 'Message on WhatsApp');
      expect(browser, [
        'mailto:coco@example.com',
        'https://wa.me/352621000000',
      ]);
      await scrollTo(tester, 'Ask for a different coach');
      await tapText(tester, 'Ask for a different coach');
      expect(find.byType(CoachChangePage), findsOneWidget);
    });

    testWidgets('the card for the wallet and the link to share', (
      tester,
    ) async {
      final browser = fakeBrowser(tester);
      final shared = <Object?>[];
      const channel = MethodChannel('dev.fluttercommunity.plus/share');
      final messenger = tester.binding.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(channel, (call) async {
        shared.add((call.arguments as Map)['text']);
        return 'done';
      });
      addTearDown(() => messenger.setMockMethodCallHandler(channel, null));

      const wallet = '${homePath}wallet/';
      const save = 'https://pay.google.com/gp/v/save/abc';
      await start(
        tester,
        serve: (server) => server.serve(wallet, {'url': save}),
      );
      await scrollTo(tester, 'Add to Google Wallet');
      await tapText(tester, 'Add to Google Wallet');
      expect(browser, [save]);

      await scrollTo(tester, 'Share Referral Link');
      await tapText(tester, 'Share Referral Link');
      final membership = fixture('home_full')['membership'] as Json;
      final url = (membership['referral'] as Json)['url'];
      expect(shared, ['Join me on Crush.lu\n$url']);
    });

    testWidgets('linking LuxID begins in the browser', (tester) async {
      final browser = fakeBrowser(tester);
      final home = fixture('home_full');
      home['connect'] = {
        ...home['connect'] as Json,
        'actions': [
          {
            'button': 'Verify with LuxID',
            'path': '/accounts/oidc/luxid/login/?process=connect',
          },
        ],
      };
      final server = await start(
        tester,
        serve: (server) => server.serve(homePath, home),
      );
      await scrollTo(tester, 'Verify with LuxID');
      await tapText(tester, 'Verify with LuxID');
      expect(browser, ['https://test.crush.lu/one-time/']);
      expect(sentTo(server, '/api/app/v1/auth/web-session/'), hasLength(1));
    });

    testWidgets('a copy saved by an older version still opens', (tester) async {
      final home = fixture('home_full');
      for (final key in ['cards', 'connect', 'stats', 'coach', 'membership']) {
        home.remove(key);
      }
      await start(tester, serve: (server) => server.serve(homePath, home));
      expect(find.text('Hello Lea'), findsOneWidget);
      expect(find.text('Resume'), findsNothing);
      await scrollTo(tester, 'My matches');
    });
  });

  group('the bell', () {
    testWidgets('one is read when it is opened, or all at once', (
      tester,
    ) async {
      final items = (fixture('notifications')['items'] as List).cast<Json>();
      final match = items.firstWhere((item) => item['title'] == 'Match');
      final readOne = '$notificationsPath${match['id']}/read/';
      const readAll = '${notificationsPath}read/';
      final server = await start(
        tester,
        serve: (server) => server
          ..serve('${matchesPath}3/', fixture('matches')['match'] as Json)
          ..serve(readOne, {'unread': 1})
          ..serve(readAll, {'unread': 0}),
      );
      await tester.tap(find.byTooltip('Notifications'));
      await tester.pumpAndSettle();
      expect(find.byType(NotificationsPage), findsOneWidget);
      expect(find.bySemanticsLabel(RegExp('Not read yet')), findsNWidgets(2));

      await tester.tap(find.text('Match'));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      expect(find.byType(MatchPage), findsOneWidget);
      expect(sentTo(server, readOne), hasLength(1));

      server.serve(notificationsPath, {
        'unread': 0,
        'items': [
          for (final item in items) {...item, 'isUnread': false},
        ],
      });
      Navigator.of(tester.element(find.byType(MatchPage))).pop();
      await tester.pumpAndSettle();
      expect(find.text('Mark all read'), findsNothing);
    });

    testWidgets('marks all read', (tester) async {
      const readAll = '${notificationsPath}read/';
      final server = await start(
        tester,
        path: '/en/notifications/',
        serve: (server) => server.serve(readAll, {'unread': 0}),
      );
      server.serve(notificationsPath, {'unread': 0, 'items': <Json>[]});
      await tapText(tester, 'Mark all read');
      expect(sentTo(server, readAll), hasLength(1));
      expect(find.text('No notifications yet'), findsOneWidget);
    });
  });

  group('my events', () {
    testWidgets('leads to the ticket, cancelling and what comes after', (
      tester,
    ) async {
      final bookings = fixture('bookings');
      final past = (bookings['past'] as List).cast<Json>().first;
      final eventId = (past['event'] as Json)['id'];
      final upcoming = (bookings['upcoming'] as List).cast<Json>().first;
      final deck = fixture('matches')['deck'] as Json;
      await start(
        tester,
        path: '/en/my-events/',
        serve: (server) => server
          ..serve('/api/app/v1/bookings/', {
            ...bookings,
            'matchesPath': '/en/connections/',
            'past': [
              {...past, 'matches': '1 mutual match'},
            ],
          })
          ..serve('/api/app/v1/events/$eventId/deck/', deck),
      );
      expect(find.text('View ticket'), findsOneWidget);
      await tapText(tester, upcoming['cancel'] as String);
      expect(find.byType(CancelPage), findsOneWidget);
      await goBack(tester);

      await scrollTo(tester, '1 mutual match');
      await scrollTo(tester, 'My connections');
      await tapText(tester, 'My connections');
      expect(find.byType(DeckPage), findsOneWidget);
      await goBack(tester);

      await scrollTo(tester, 'My matches');
      await tapText(tester, 'My matches');
      expect(find.byType(MatchesPage), findsOneWidget);
    });
  });

  group('requests', () {
    final matches = fixture('matches')['matches'] as Json;
    final request = (matches['received'] as List).cast<Json>().single;
    final name = (request['member'] as Json)['name'];
    final answerPath = '$matchesPath${request['id']}/answer/';

    Future<FakeServer> open(WidgetTester tester) async {
      final server = await start(
        tester,
        path: '/en/connections/',
        serve: (server) => server
          ..serve(matchesPath, {
            ...matches,
            'received': [
              {...request, 'note': 'We talked about hiking.'},
            ],
          })
          ..serve(answerPath, {'message': 'Done.'}),
      );
      expect(find.text('$name wants to connect'), findsOneWidget);
      expect(find.text('“We talked about hiking.”'), findsOneWidget);
      return server;
    }

    testWidgets('can be accepted', (tester) async {
      final server = await open(tester);
      server.serve(matchesPath, {...matches, 'received': <Json>[]});
      await tapText(tester, 'Accept');
      expect(sentTo(server, answerPath), [
        {'accept': true},
      ]);
      expect(find.text('Done.'), findsOneWidget);
      expect(find.text('$name wants to connect'), findsNothing);
    });

    testWidgets('are declined only after a question', (tester) async {
      final server = await open(tester);
      await tapText(tester, 'Decline');
      expect(find.text('Decline this request?'), findsOneWidget);
      await tapText(tester, 'Cancel');
      expect(sentTo(server, answerPath), isEmpty);

      await tapText(tester, 'Decline');
      await tester.tap(find.text('Decline').last);
      await tester.pumpAndSettle();
      expect(sentTo(server, answerPath), [
        {'accept': false},
      ]);
    });
  });

  group('the call with a coach', () {
    final call = fixture('call');
    final choices = (call['choices'] as List).cast<Json>();

    testWidgets('a time is chosen and confirmed', (tester) async {
      final server = await start(tester, path: '/en/verification/call/');
      expect(find.byType(CallPage), findsOneWidget);
      final confirm = find.widgetWithText(
        FilledButton,
        call['confirm'] as String,
      );
      expect(tester.widget<FilledButton>(confirm).onPressed, isNull);

      await tapText(tester, choices.last['time'] as String);
      // The same address answers the invitation.
      server.answers[callPath] = (request) => FakeServer.json(
        request.method == 'POST'
            ? {'message': 'Your call is booked.'}
            : fixture('call_booked'),
      );
      await tester.tap(confirm);
      await tester.pumpAndSettle();
      expect(sentTo(server, callPath), [
        {
          'action': 'book',
          'choice': choices.last['value'],
          'revision': call['revision'],
        },
      ]);
      expect(find.text('Your call is booked.'), findsOneWidget);
      expect(find.text(fixture('call_booked')['when'] as String), findsOne);
      expect(confirm, findsNothing);
    });

    testWidgets('giving up a booked time asks first', (tester) async {
      final booked = fixture('call_booked');
      final server = await start(
        tester,
        path: '/en/verification/call/',
        serve: (server) => server.serve(callPath, booked),
      );
      await tapText(tester, booked['otherTimes'] as String);
      expect(find.text('Need to reschedule?'), findsOneWidget);
      await tapText(tester, 'Cancel');
      expect(sentTo(server, callPath), isEmpty);

      await tapText(tester, booked['otherTimes'] as String);
      server.answers[callPath] = (request) => FakeServer.json(
        request.method == 'POST' ? {'message': 'We told your coach.'} : call,
      );
      await tapText(tester, 'Ask for other times');
      expect(sentTo(server, callPath), [
        {'action': 'request', 'revision': booked['revision']},
      ]);
    });

    testWidgets('a time that is gone shows the others', (tester) async {
      final server = await start(tester, path: '/en/verification/call/');
      await tapText(tester, choices.first['time'] as String);
      server.answers[callPath] = (request) => request.method == 'POST'
          ? FakeServer.json({
              'code': 'refused',
              'message': 'This time is no longer available.',
            }, status: 409)
          : FakeServer.json({
              ...call,
              'choices': [choices.last],
            });
      await tapText(tester, call['confirm'] as String);
      expect(find.text('This time is no longer available.'), findsOneWidget);
      expect(find.text(choices.first['time'] as String), findsNothing);
      expect(find.text(choices.last['time'] as String), findsOneWidget);
    });
  });

  group('another coach', () {
    testWidgets('a reason is enough', (tester) async {
      final change = fixture('coach_change');
      final server = await start(tester, path: '/en/my-coach/change/');
      final submit = find.widgetWithText(
        FilledButton,
        change['submit'] as String,
      );
      expect(tester.widget<FilledButton>(submit).onPressed, isNull);
      await tapText(tester, 'Something else');
      await tester.enterText(find.byType(TextField), 'Another evening');
      server.serve(coachChangePath, {'message': 'Thank you.'});
      await tapText(tester, change['submit'] as String);
      expect(sentTo(server, coachChangePath), [
        {'reason': 'other', 'note': 'Another evening'},
      ]);
      expect(find.text('Thank you.'), findsOneWidget);
      expect(find.byType(CoachChangePage), findsNothing);
    });

    testWidgets('one request at a time', (tester) async {
      await start(
        tester,
        path: '/en/my-coach/change/',
        serve: (server) => server.serve(coachChangePath, {
          ...fixture('coach_change'),
          'waiting': {
            'title': 'We got your request',
            'text': 'The team will be in touch.',
          },
        }),
      );
      expect(find.text('We got your request'), findsOneWidget);
      expect(find.byType(TextField), findsNothing);
    });
  });

  testWidgets('everything fits a small phone with large text', (tester) async {
    await start(
      tester,
      locale: const Locale('de'),
      serve: (server) => server.serve('/api/app/v1/bookings/', {
        ...fixture('bookings'),
        'past': [
          {
            ...(fixture('bookings')['past'] as List).first as Json,
            'matches': '2 gegenseitige Matches',
          },
        ],
      }),
    );
    await useSmallPhone(tester);
    final navigator = tester.state<NavigatorState>(find.byType(Navigator));
    Future<void> toTheEnd() async {
      for (var i = 0; i < 12; i++) {
        await tester.drag(
          find.byType(Scrollable).last,
          const Offset(0, -400),
          warnIfMissed: false,
        );
        await tester.pump();
      }
      await tester.pumpAndSettle();
    }

    await toTheEnd();
    for (final path in [
      '/de/notifications/',
      '/de/my-events/',
      '/de/connections/',
      '/de/verification/call/',
      '/de/my-coach/change/',
    ]) {
      openCrushPath(navigator, path);
      await tester.pumpAndSettle();
      await toTheEnd();
      navigator.pop();
      await tester.pumpAndSettle();
    }
    expect(find.byType(EventPage), findsNothing);
  });
}
