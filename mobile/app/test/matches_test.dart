import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/chat_page.dart';
import 'package:crush_app/src/screens/deck_page.dart';
import 'package:crush_app/src/screens/match_page.dart';
import 'package:crush_app/src/screens/matches_page.dart';
import 'package:crush_app/src/server_view.dart';
import 'package:crush_app/src/swipe_deck.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

import 'fakes.dart';

const deckPath = '/api/app/v1/events/7/deck/';
const swipePath = '${deckPath}swipe/';
const matchesPath = '/api/app/v1/matches/';

final answers = fixture('matches');
Json answer(String name) => answers[name] as Json;
final matchId = answer('match')['id'] as int;
final matchPath = '$matchesPath$matchId/';
final cards = (answer('deck')['cards'] as List).cast<Json>();
final names = [for (final card in cards) card['name'] as String];

Json refusal(String code, {String? message, String? path}) => {
  'code': code,
  'message': ?message,
  'path': ?path,
};

/// Opens a crush.lu path the way a link or a notification does.
Future<({FakeServer server, FakePages pages})> open(
  WidgetTester tester,
  String path, {
  Locale locale = const Locale('en'),
  void Function(FakeServer server)? serve,
}) async {
  final pages = FakePages();
  WebViewPlatform.instance = pages;
  final fake = fakeSession(signedIn: true);
  serveEverything(fake.server);
  fake.server
    ..serve(deckPath, answer('deck'))
    ..serve(swipePath, {'match': null})
    ..serve('/api/app/v1/auth/web-session/', {
      'url': 'https://test.crush.lu/one-time/',
    })
    ..serve(matchesPath, answer('matches'))
    ..serve(matchPath, answer('match'))
    ..serve('${matchPath}messages/', {
      ...answer('match'),
      'messages': <Json>[],
    });
  serve?.call(fake.server);
  await openApp(tester, fake, locale: locale);
  openCrushPath(tester.state<NavigatorState>(find.byType(Navigator)), path);
  // A page of the website never settles in tests: it keeps loading.
  await tester.pump();
  await tester.pump(const Duration(seconds: 1));
  await tester.pump();
  return (server: fake.server, pages: pages);
}

List<Object?> sentTo(FakeServer server, String path) => [
  for (final request in server.requests)
    if (request.method == 'POST' && request.url.path == path)
      jsonDecode(request.body),
];

Finder button(String label) => find.byTooltip(label);

void main() {
  group('the deck', () {
    testWidgets('one person after the other, by button or swipe', (
      tester,
    ) async {
      final (:server, pages: _) = await open(tester, '/en/events/7/attendees/');
      expect(find.byType(DeckPage), findsOneWidget);
      expect(find.text('${names[0]}, 31'), findsOneWidget);
      expect(find.textContaining('0 of 3 answered'), findsOneWidget);

      await tester.tap(button('Like ${names[0]}'));
      await tester.pumpAndSettle();
      expect(find.textContaining('1 of 3 answered'), findsOneWidget);

      // A small push springs back, a long one is an answer.
      final card = find.byType(SwipeStack);
      await tester.drag(card, const Offset(40, 0));
      await tester.pumpAndSettle();
      expect(find.textContaining('1 of 3 answered'), findsOneWidget);
      await tester.drag(card, const Offset(-200, 0));
      await tester.pumpAndSettle();
      expect(sentTo(server, swipePath), [
        {'member': cards[0]['id'], 'liked': true},
        {'member': cards[1]['id'], 'liked': false},
      ]);

      await tester.tap(button('Pass on ${names[2]}'));
      await tester.pumpAndSettle();
      expect(find.text("You've seen everyone"), findsOneWidget);
      expect(find.textContaining('3 of 3 answered'), findsOneWidget);
    });

    testWidgets('a match opens the chat', (tester) async {
      final match = answer('swiped')['match'] as Json;
      final name = (match['member'] as Json)['name'];
      final (:server, pages: _) = await open(
        tester,
        '/de/events/7/attendees/',
        serve: (server) => server.serve(swipePath, answer('swiped')),
      );
      await tester.tap(button('Like ${names[0]}'));
      await tester.pumpAndSettle();
      expect(find.text("It's a match!"), findsOneWidget);
      expect(find.text('You and $name liked each other.'), findsOneWidget);

      // Meanwhile it is on the list below.
      server.serve(deckPath, {
        ...answer('deck'),
        'matches': [match],
      });
      await tester.tap(find.text('Say hi'));
      await tester.pumpAndSettle();
      expect(find.byType(MatchPage), findsOneWidget);
      await tester.pageBack();
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        find.text('Open chat'),
        200,
        scrollable: find.byType(Scrollable).last,
      );
      expect(find.text('$name'), findsOneWidget);
    });

    testWidgets('an answer that did not count comes back', (tester) async {
      final (:server, pages: _) = await open(tester, '/en/events/7/attendees/');
      server.serve(
        swipePath,
        refusal('refused', message: 'This person is no longer available.'),
        status: 409,
      );
      final asked = server.requests.length;
      await tester.tap(button('Like ${names[0]}'));
      await tester.pumpAndSettle();
      expect(find.text('This person is no longer available.'), findsOneWidget);
      expect(find.text('${names[0]}, 31'), findsOneWidget);
      expect(find.textContaining('0 of 3 answered'), findsOneWidget);
      // The deck was asked for again: they may be gone from it.
      expect(server.requests.length, asked + 2);

      server.answers[swipePath] = (_) => throw http.ClientException('gone');
      await tester.tap(button('Pass on ${names[0]}'));
      await tester.pumpAndSettle();
      expect(find.text('${names[0]}, 31'), findsOneWidget);
    });

    testWidgets('closed, not there, or somewhere else', (tester) async {
      final (:server, pages: _) = await open(
        tester,
        '/en/events/7/attendees/',
        serve: (server) => server.serve(
          deckPath,
          refusal('closed', message: 'The 48 hours are over.'),
          status: 409,
        ),
      );
      expect(find.text('The 48 hours are over.'), findsOneWidget);
      await tester.tap(find.text('My matches'));
      await tester.pumpAndSettle();
      expect(find.byType(MatchesPage), findsOneWidget);

      server.serve(deckPath, refusal('not_found'), status: 404);
      await tester.pageBack();
      await tester.pumpAndSettle();
      expect(
        find.text('This is for guests who were checked in at the event.'),
        findsOneWidget,
      );
    });

    testWidgets('nobody checked in yet', (tester) async {
      await open(
        tester,
        '/en/events/7/attendees/',
        serve: (server) => server.serve(deckPath, {
          ...answer('deck'),
          'total': 0,
          'cards': <Json>[],
        }),
      );
      expect(find.text('Nobody to show yet'), findsOneWidget);
      expect(find.textContaining('answered'), findsNothing);
    });

    testWidgets('fits a small phone with large text', (tester) async {
      await open(tester, '/en/events/7/attendees/', locale: const Locale('de'));
      await useSmallPhone(tester);
      expect(tester.takeException(), isNull);
      await tester.drag(find.byType(ListView).last, const Offset(0, -900));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });
  });

  group('my matches', () {
    testWidgets('are on the start page once there is one', (tester) async {
      final fake = fakeSession(signedIn: true);
      serveEverything(fake.server);
      await openApp(tester, fake);
      expect(find.text('My matches'), findsNothing);

      final again = fakeSession(signedIn: true);
      serveEverything(again.server);
      again.server
        ..serve(matchesPath, answer('matches'))
        ..serve('/api/app/v1/home/', {
          ...fixture('home'),
          'matchesPath': '/en/connections/',
        });
      await tester.pumpWidget(const SizedBox());
      await openApp(tester, again);
      await tester.scrollUntilVisible(find.text('My matches'), 200);
      await tester.tap(find.text('My matches'));
      await tester.pumpAndSettle();
      expect(find.byType(MatchesPage), findsOneWidget);
    });

    testWidgets('open as a chat, or where they stand with the coach', (
      tester,
    ) async {
      final waiting = (answer('matches')['active'] as List)
          .cast<Json>()
          .firstWhere((match) => match['status'] == 'Coach Reviewing');
      final path = waiting['path'] as String;
      final screen = (fixture('screens')['match'] as Json)['screen'] as Json;
      await open(
        tester,
        '/en/connections/',
        serve: (server) => server
          ..serve('$matchesPath${waiting['id']}/', {
            'code': 'open_page',
            'path': path,
          }, status: 409)
          ..serve(ServerView.addressFor(path), screen),
      );
      expect(find.text("Requests you've received"), findsOneWidget);
      expect(find.text('Active matches'), findsOneWidget);
      expect(find.text("Requests you've sent"), findsNothing);
      expect(find.text('Coach Reviewing'), findsOneWidget);
      await tester.tap(find.text('Coach Reviewing'));
      await tester.pumpAndSettle();
      expect(find.text('Consent Required'), findsOneWidget);
      await tester.pageBack();
      await tester.pumpAndSettle();

      await tester.tap(find.text('Hi Lea! That last quiz round was close.'));
      await tester.pumpAndSettle();
      expect(find.byType(MatchPage), findsOneWidget);
    });

    testWidgets('none yet', (tester) async {
      await open(
        tester,
        '/en/connections/',
        serve: (server) => server.serve(matchesPath, {
          'received': <Json>[],
          'active': <Json>[],
          'sent': <Json>[],
          'peopleMet': null,
        }),
      );
      expect(
        find.text('Your first connection starts at an event'),
        findsOneWidget,
      );
    });
  });

  group('one match', () {
    testWidgets('writes and gets messages', (tester) async {
      final (:server, pages: _) = await open(
        tester,
        '/en/connections/$matchId/',
      );
      expect(
        find.text('Hi Lea! That last quiz round was close.'),
        findsOneWidget,
      );
      server.serve('${matchPath}send/', answer('sent'));
      await tester.enterText(find.byType(TextField), 'It was!');
      await tester.tap(find.byTooltip('Send message'));
      await tester.pumpAndSettle();
      expect(find.text('It was!'), findsOneWidget);
      final sent = sentTo(server, '${matchPath}send/').single! as Json;
      expect(sent['text'], 'It was!');
      expect(sent['submissionId'], isNotEmpty);

      server.serve('${matchPath}messages/', {
        ...answer('match'),
        'messages': [
          {
            'id': 90,
            'text': 'How did it go?',
            'mine': false,
            'sent_at': '2026-12-27T14:40:00+00:00',
            'coach': 'Ana',
          },
        ],
      });
      await tester.pump(const Duration(seconds: 4));
      await tester.pump();
      expect(find.text('How did it go?'), findsOneWidget);
      expect(find.textContaining('Coach Ana · '), findsOneWidget);
      // Nothing on crush.lu asks which messages of a match were read.
      expect(sentTo(server, '${matchPath}read/'), isEmpty);
    });

    testWidgets('shows how to reach them and shares my own', (tester) async {
      final (:server, pages: _) = await open(
        tester,
        '/en/connections/$matchId/',
      );
      await tester.tap(find.text('Profile and contact details'));
      await tester.pumpAndSettle();
      Future<void> scrollTo(Finder finder) => tester.scrollUntilVisible(
        finder,
        200,
        scrollable: find.byType(Scrollable).first,
      );
      await scrollTo(find.text('+352 621 123 456'));
      expect(find.text('Marc chose not to share their email.'), findsOneWidget);
      await scrollTo(find.text('Your contact details'));
      final share = find.text('Share my email address with Marc');
      await scrollTo(share);
      // Without a number of their own there is nothing to share.
      expect(find.text('Share my phone number with Marc'), findsNothing);

      server.serve('${matchPath}contact/', answer('contact'));
      await tester.ensureVisible(share);
      await tester.pumpAndSettle();
      await tester.tap(share);
      await tester.pumpAndSettle();
      expect(sentTo(server, '${matchPath}contact/'), [
        {'email': true, 'phone': false},
      ]);
      expect(
        tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
        isTrue,
      );
    });

    testWidgets('chats in Crush Connect when both are there', (tester) async {
      final chat = fixture('connect_chat')['id'];
      await open(
        tester,
        '/en/connections/$matchId/',
        serve: (server) => server.serve(
          matchPath,
          refusal('open_page', path: '/en/crush-connect/week/chats/$chat/'),
          status: 409,
        ),
      );
      expect(find.byType(ChatPage), findsOneWidget);
      expect(find.text('Hello Marc!'), findsOneWidget);
    });

    testWidgets('that is over says so', (tester) async {
      final (:server, pages: _) = await open(
        tester,
        '/en/connections/$matchId/',
      );
      server.serve(
        '${matchPath}messages/',
        refusal('gone', message: 'This connection is no longer available.'),
        status: 409,
      );
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(
        find.text('This connection is no longer available.'),
        findsOneWidget,
      );
      expect(find.byType(TextField), findsNothing);
      final asked = server.requests.length;
      await tester.pump(const Duration(seconds: 12));
      expect(server.requests.length, asked);
    });

    testWidgets('can be reported with the match it is about', (tester) async {
      final partner = (answer('match')['partner'] as Json)['id'];
      final reportPath = '/api/app/v1/members/$partner/report/';
      final (:server, pages: _) = await open(
        tester,
        '/en/connections/$matchId/',
      );
      server.serve(reportPath, {'ok': true});
      await tester.tap(find.byTooltip('Safety options'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Report this member'));
      await tester.pumpAndSettle();
      await tester.tap(find.byType(RadioListTile<String>).first);
      await tester.pumpAndSettle();
      await tester.tap(find.byType(FilledButton).last);
      await tester.pumpAndSettle();
      final sent = sentTo(server, reportPath).single! as Json;
      expect(sent['source'], 'connection');
      expect(sent['sourceId'], matchId);
    });

    testWidgets('fits a small phone with large text', (tester) async {
      await open(
        tester,
        '/de/connections/$matchId/',
        locale: const Locale('de'),
        serve: (server) =>
            server.serve(matchPath, {...answer('match'), 'messages': <Json>[]}),
      );
      await useSmallPhone(tester);
      expect(tester.takeException(), isNull);
      await tester.tap(find.text('Profil und Kontaktdaten'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      await tester.drag(find.byType(ListView).last, const Offset(0, -1200));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });
  });
}
