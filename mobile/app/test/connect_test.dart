import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/screens/chat_page.dart';
import 'package:crush_app/src/screens/today_page.dart';
import 'package:crush_app/src/swipe_deck.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';

typedef Fake = ({dynamic session, FakeServer server, MemoryStore store});

Json sentTo(FakeServer server, String path) =>
    jsonDecode(server.last(path).body) as Json;

List<Json> allSentTo(FakeServer server, String path) => [
  for (final request in server.requests)
    if (request.url.path == path) jsonDecode(request.body) as Json,
];

/// Opens the Connect tab and, with [section], one of its lists.
Future<Fake> openConnect(
  WidgetTester tester, {
  String? section,
  Locale locale = const Locale('en'),
  void Function(FakeServer server)? serve,
}) async {
  final fake = fakeSession(signedIn: true);
  serveEverything(fake.server);
  serve?.call(fake.server);
  await openApp(tester, fake, locale: locale);
  await tester.tap(find.text('Connect'));
  await tester.pumpAndSettle();
  if (section != null) {
    await tester.tap(find.widgetWithText(Tab, section));
    await tester.pumpAndSettle();
  }
  return fake;
}

Future<Fake> openChat(
  WidgetTester tester, {
  void Function(FakeServer server)? serve,
}) async {
  final fake = await openConnect(tester, section: 'Chats', serve: serve);
  await tester.tap(find.text('Marc'));
  await tester.pumpAndSettle();
  return fake;
}

Json message(int id, String text, {bool mine = false}) => {
  'id': id,
  'text': text,
  'mine': mine,
  'sent_at': '2026-12-26T14:40:00+00:00',
};

Json page(List<Json> messages, {bool open = true}) => {
  ...fixture('connect_messages'),
  'is_open': open,
  'messages': messages,
};

void main() {
  testWidgets('Connect starts with what needs an answer', (tester) async {
    await openConnect(tester);
    expect(find.text('Someone chose you'), findsOneWidget);
    expect(find.text('A new message'), findsOneWidget);
    expect(find.text('Day 1 of 5 · 0 of 1 done'), findsOneWidget);

    await tester.tap(find.text('See the requests'));
    await tester.pumpAndSettle();
    expect(find.text('Ben chose you'), findsOneWidget);

    // Back leads to the start of Connect, then to Home.
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('See the requests'), findsOneWidget);
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('Hello Lea'), findsOneWidget);
  });

  testWidgets('a chat opened from a notification clears the badge', (
    tester,
  ) async {
    final fake = await openConnect(tester);
    int badges() => find
        .descendant(of: find.byType(NavigationBar), matching: find.text('2'))
        .evaluate()
        .length;
    expect(badges(), 1);

    await tester.binding.handlePushRoute(
      'https://test.crush.lu/en/crush-connect/week/chats/1/',
    );
    await tester.pumpAndSettle();
    expect(find.byType(ChatPage), findsOneWidget);
    fake.server.serve('$connectPath/', {
      ...fixture('connect'),
      'requests': 0,
      'unreadChats': 0,
    });
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.byType(ChatPage), findsNothing);
    expect(badges(), 0);
  });

  testWidgets('without Connect Week there is no Today', (tester) async {
    await openConnect(
      tester,
      serve: (server) =>
          server.serve('$connectPath/', {...fixture('connect'), 'week': null}),
    );
    expect(find.widgetWithText(Tab, 'Today'), findsNothing);
    expect(find.text('You can receive requests'), findsOneWidget);
  });

  testWidgets('a paused member can come back', (tester) async {
    final fake = await openConnect(
      tester,
      serve: (server) => server
        ..serve('$connectPath/', {
          ...fixture('connect'),
          'paused': true,
          'week': null,
        })
        ..serve('$connectPath/reactivate/', {'ok': true}),
    );
    expect(find.text('Someone chose you'), findsNothing);
    fake.server.serve('$connectPath/', fixture('connect'));
    await tester.tap(find.text('Reactivate Crush Connect'));
    await tester.pumpAndSettle();
    expect(find.text('Someone chose you'), findsOneWidget);
    expect(find.widgetWithText(Tab, 'Today'), findsOneWidget);
  });

  testWidgets('swiping right means yes, left means no', (tester) async {
    final card = (fixture('connect_week')['cards'] as List).first as Json;
    final answerPath = '$connectPath/week/cards/${card['id']}/answer/';
    final fake = await openConnect(
      tester,
      section: 'Today',
      serve: (server) => server.serve(answerPath, {'message': 'Saved.'}),
    );
    await tester.tap(find.textContaining('Paul'));
    await tester.pumpAndSettle();
    final ids = [
      for (final question in card['questions'] as List) question['id'] as int,
    ];
    await tester.scrollUntilVisible(
      find.text('Yes'),
      200,
      scrollable: find.byType(Scrollable).last,
    );
    await tester.pumpAndSettle();
    expect(find.text('1/3'), findsOneWidget);

    // A short pull springs back and answers nothing.
    await tester.drag(find.byType(SwipeCard), const Offset(40, 0));
    await tester.pumpAndSettle();
    expect(find.text('1/3'), findsOneWidget);

    final front = find.descendant(
      of: find.byType(SwipeCard),
      matching: find.byType(GestureDetector),
    );
    await tester.drag(front.first, const Offset(250, 0));
    await tester.pumpAndSettle();
    expect(find.text('2/3'), findsOneWidget);
    await tester.drag(front.first, const Offset(-250, 0));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Yes'));
    await tester.pumpAndSettle();

    // Nothing is sent before the member has seen all three again.
    expect(find.text('Your guesses'), findsOneWidget);
    expect(allSentTo(fake.server, answerPath), isEmpty);
    await tester.tap(find.byType(ListTile).last);
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('Save my guesses'));
    await tester.tap(find.text('Save my guesses'));
    await tester.pumpAndSettle();
    expect(sentTo(fake.server, answerPath), {
      'answers': {'${ids[0]}': true, '${ids[1]}': false, '${ids[2]}': false},
    });
    expect(find.byType(GuessPage), findsNothing);
  });

  testWidgets('a photo to settle first leads to its page', (tester) async {
    await openConnect(
      tester,
      section: 'Today',
      serve: (server) => server.serve('$connectPath/week/', {
        'code': 'open_page',
        'path': '/en/id/?section=photos',
        'message': 'Please add a new photo first.',
      }, status: 409),
    );
    expect(find.text('Please add a new photo first.'), findsOneWidget);
    expect(find.text('Open the page'), findsOneWidget);
  });

  testWidgets('the review sends one request, after a question', (tester) async {
    final card = (fixture('connect_review')['cards'] as List).first as Json;
    final requestPath = '$connectPath/review/${card['id']}/request/';
    final fake = await openConnect(
      tester,
      section: 'Today',
      serve: (server) => server
        ..serve('$connectPath/week/', {'reviewOpen': true})
        ..serve(requestPath, {'message': 'Request sent.'}),
    );
    await tester.tap(find.text('Review your week'));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(
      find.text('Choose Paul'),
      300,
      scrollable: find.byType(Scrollable).last,
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Choose Paul'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Cancel'));
    await tester.pumpAndSettle();
    expect(allSentTo(fake.server, requestPath), isEmpty);

    fake.server.serve('$connectPath/review/', {
      ...fixture('connect_review'),
      'sent': {
        'memberId': (card['member'] as Json)['id'],
        'name': 'Paul',
        'status': 'pending',
        'chatId': null,
      },
    });
    await tester.tap(find.text('Choose Paul'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Send request'));
    await tester.pumpAndSettle();
    expect(allSentTo(fake.server, requestPath), hasLength(1));
    expect(find.text('Choose Paul'), findsNothing);
  });

  testWidgets('a yes opens the chat, a no asks first', (tester) async {
    final request =
        (fixture('connect_requests')['items'] as List).first as Json;
    final answerPath = '$connectPath/requests/${request['id']}/answer/';
    final fake = await openConnect(
      tester,
      section: 'Requests',
      serve: (server) => server.serve(answerPath, {
        'message': "It's mutual!",
        'chatId': fixture('connect_chat')['id'],
      }),
    );
    final decline = find.text('Decline request');
    await tester.scrollUntilVisible(
      decline,
      300,
      scrollable: find.byType(Scrollable).last,
    );
    await tester.pumpAndSettle();
    await tester.tap(decline);
    await tester.pumpAndSettle();
    expect(find.textContaining('Ben is not told'), findsOneWidget);
    await tester.tap(find.text('Cancel'));
    await tester.pumpAndSettle();
    expect(allSentTo(fake.server, answerPath), isEmpty);

    await tester.tap(find.text("Yes, let's chat"));
    await tester.pumpAndSettle();
    expect(sentTo(fake.server, answerPath), {'accept': true});
    expect(find.byType(ChatPage), findsOneWidget);
  });

  testWidgets('new messages appear by themselves and are read', (tester) async {
    final fake = await openChat(tester);
    expect(find.text('Hello Marc!'), findsOneWidget);
    final last = (fixture('connect_chat')['messages'] as List).last as Json;

    fake.server.serve('$chatPath/messages/', page([message(50, 'Still up?')]));
    await tester.pump(const Duration(seconds: 4));
    await tester.pump();
    expect(find.text('Still up?'), findsOneWidget);
    expect(
      fake.server.last('$chatPath/messages/').url.queryParameters['after'],
      '${last['id']}',
    );
    expect(sentTo(fake.server, '$chatPath/read/'), {
      'messageIds': [50],
    });

    // The chat ends: no more writing, no more questions to the server.
    fake.server.serve('$chatPath/messages/', page([], open: false));
    await tester.pump(const Duration(seconds: 4));
    await tester.pump();
    expect(find.text('This conversation has ended.'), findsOneWidget);
    expect(find.byType(TextField), findsNothing);
    final asked = fake.server.requests.length;
    await tester.pump(const Duration(seconds: 12));
    expect(fake.server.requests.length, asked);
  });

  testWidgets('no questions to the server from the background', (tester) async {
    final fake = await openChat(tester);
    int asked() => fake.server.requests
        .where((request) => request.url.path == '$chatPath/messages/')
        .length;
    for (final state in [
      AppLifecycleState.inactive,
      AppLifecycleState.hidden,
      AppLifecycleState.paused,
    ]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    final before = asked();
    await tester.pump(const Duration(seconds: 20));
    expect(asked(), before);
    for (final state in [
      AppLifecycleState.hidden,
      AppLifecycleState.inactive,
      AppLifecycleState.resumed,
    ]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    await tester.pump();
    expect(asked(), before + 1);
  });

  testWidgets('a message that did not get through is sent again, once', (
    tester,
  ) async {
    final fake = await openChat(tester);
    fake.server.answers['$chatPath/send/'] = (_) =>
        throw http.ClientException('connection lost');
    await tester.enterText(find.byType(TextField), '  Coffee on Friday?  ');
    await tester.tap(find.byTooltip('Send message'));
    await tester.pump();
    await tester.pump();
    expect(find.text('Coffee on Friday?'), findsOneWidget);
    expect(find.text('Not sent. Tap to try again.'), findsOneWidget);

    fake.server.serve('$chatPath/send/', {
      'message': message(51, 'Coffee on Friday?', mine: true),
      'closes_label': 'Closes Sun 15:18',
    });
    await tester.tap(find.text('Not sent. Tap to try again.'));
    await tester.pump();
    await tester.pump();
    expect(find.text('Coffee on Friday?'), findsOneWidget);
    expect(find.text('Not sent. Tap to try again.'), findsNothing);

    // The same number both times: the server keeps one message.
    final sent = allSentTo(fake.server, '$chatPath/send/');
    expect(sent, hasLength(2));
    expect(sent.first, sent.last);
    expect(sent.first['text'], 'Coffee on Friday?');

    // The next question still starts after the last message the server listed.
    fake.server.serve(
      '$chatPath/messages/',
      page([
        message(50, 'I was first'),
        message(51, 'Coffee on Friday?', mine: true),
      ]),
    );
    await tester.pump(const Duration(seconds: 4));
    await tester.pump();
    expect(find.text('Coffee on Friday?'), findsOneWidget);
    expect(
      tester.getTopLeft(find.text('I was first')).dy,
      lessThan(tester.getTopLeft(find.text('Coffee on Friday?')).dy),
    );
  });

  testWidgets('a suggested coffee can be accepted', (tester) async {
    final chat = fixture('connect_chat');
    final fake = await openChat(
      tester,
      serve: (server) => server.serve('$chatPath/plan/answer/', {
        ...chat,
        'plan': {...chat['plan'] as Json, 'status': 'accepted'},
      }),
    );
    expect(find.text('Marc suggests'), findsOneWidget);
    expect(find.textContaining('Café de Paris'), findsOneWidget);
    await tester.tap(find.text('Accept'));
    await tester.pumpAndSettle();
    expect(sentTo(fake.server, '$chatPath/plan/answer/'), {'action': 'accept'});
    expect(find.text('Both agreed. Enjoy your coffee!'), findsOneWidget);
  });

  testWidgets('a coffee needs a place and a day', (tester) async {
    final chat = {...fixture('connect_chat'), 'plan': null};
    final fake = await openChat(
      tester,
      serve: (server) => server
        ..serve('$chatPath/', chat)
        ..serve('$chatPath/messages/', {...page([]), 'plan': null})
        ..serve('$chatPath/plan/', fixture('connect_chat')),
    );
    await tester.tap(find.text('Plan a coffee'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Somewhere else'));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.widgetWithText(TextField, 'Venue name'),
      'Knopes',
    );
    await tester.tap(find.text('Save plan'));
    await tester.pumpAndSettle();
    expect(allSentTo(fake.server, '$chatPath/plan/'), isEmpty);

    await tester.tap(find.text('Date'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    fake.server.serve('$chatPath/messages/', page([]));
    await tester.tap(find.text('Save plan'));
    await tester.pumpAndSettle();
    expect(sentTo(fake.server, '$chatPath/plan/'), {
      'place': 'Knopes',
      'address': '',
      'date': chat['today'],
      'time': '',
    });
    expect(find.text('Marc suggests'), findsOneWidget);
  });

  testWidgets('blocking and reporting leave the chat', (tester) async {
    final partner = fixture('connect_chat')['partner'] as Json;
    final reportPath = '/api/app/v1/members/${partner['id']}/report/';
    final fake = await openChat(
      tester,
      serve: (server) => server
        ..serve('$chatPath/block/', {'ok': true})
        ..serve(reportPath, {'ok': true}),
    );
    await tester.tap(find.byTooltip('Safety options'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Block this member'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Also let a Crush Coach know'));
    await tester.tap(find.text('Yes, block'));
    await tester.pumpAndSettle();
    expect(sentTo(fake.server, '$chatPath/block/'), {'tellCoach': true});
    expect(find.byType(ChatPage), findsNothing);

    await tester.tap(find.text('Marc'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Safety options'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Report this member'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Spam or solicitation'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('Submit report'));
    await tester.tap(find.text('Submit report'));
    await tester.pumpAndSettle();
    expect(sentTo(fake.server, reportPath), {
      'reason': 'spam',
      'details': '',
      'alsoBlock': false,
      'source': 'connect_chat',
      'sourceId': fixture('connect_chat')['id'],
    });
    expect(find.byType(ChatPage), findsOneWidget);
  });

  testWidgets('what other members wrote never stays on the phone', (
    tester,
  ) async {
    final fake = await openChat(tester);
    expect(
      fake.store.values.keys.where((key) => key.contains('connect')),
      isEmpty,
    );
  });

  test('the session only goes to crush.lu with a photo', () async {
    final CrushApi api = fakeSession(signedIn: true).session.api;
    await api.restore();
    expect(
      api.photoHeaders('https://test.crush.lu/en/media/profile/1/photo_1/'),
      containsPair('Cookie', contains('session-1')),
    );
    for (final other in [
      'https://photos.example/1.jpg',
      'https://test.crush.lu.example/1.jpg',
    ]) {
      expect(api.photoHeaders(other), isNot(contains('Cookie')));
    }
  });

  for (final (language, tabs) in [
    ('de', ['Heute', 'Anfragen', 'Chats']),
    ('fr', ["Aujourd'hui", 'Demandes', 'Discussions']),
  ]) {
    testWidgets('Connect speaks $language, also with large text', (
      tester,
    ) async {
      tester.platformDispatcher.textScaleFactorTestValue = 1.6;
      addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
      await openConnect(tester, locale: Locale(language));
      for (final tab in tabs) {
        await tester.tap(find.widgetWithText(Tab, tab));
        await tester.pumpAndSettle();
      }
      await tester.tap(find.text('Marc'));
      await tester.pumpAndSettle();
      expect(find.byType(ChatPage), findsOneWidget);
    });
  }
}
