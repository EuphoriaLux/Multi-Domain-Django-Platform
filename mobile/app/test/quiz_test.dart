import 'dart:convert';
import 'dart:io';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/quiz.dart';
import 'package:crush_app/src/quiz_media.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:crush_app/src/screens/quiz_page.dart';
import 'package:crush_app/src/screens/ticket_page.dart';
import 'package:crush_app/src/web_page.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

import 'fakes.dart';

typedef Fake = ({dynamic session, FakeServer server, MemoryStore store});

const quizPath = '/api/app/v1/events/1/quiz/';

/// An evening as the server's own tests recorded it on a guest's phone: at
/// every step the messages and the answer about the quiz and the seat.
Map<String, Json> steps(String name) {
  final file = File('test/fixtures/$name.json');
  return {
    for (final step in jsonDecode(file.readAsStringSync()) as List)
      (step as Json)['name'] as String: step,
  };
}

/// The first message of [type] in an evening, to change and send.
Json messageOf(Map<String, Json> evening, String type) => evening.values
    .expand((step) => (step['messages'] as List).cast<Json>())
    .firstWhere((message) => message['type'] == 'quiz.$type');

void main() {
  late FakePages pages;

  setUp(() => WebViewPlatform.instance = pages = FakePages());

  Future<Fake> openQuiz(
    WidgetTester tester,
    Json step, {
    Locale locale = const Locale('en'),
  }) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    fake.server
      ..serve('/api/app/v1/home/', fixture('home_evening'))
      ..serve(quizPath, step['quiz'] as Json);
    await openApp(tester, fake, locale: locale);
    tester
        .state<NavigatorState>(find.byType(Navigator).first)
        .push(MaterialPageRoute<void>(builder: (_) => const QuizPage(1)));
    await tester.pumpAndSettle();
    return fake;
  }

  /// Plays one step of an evening on the newest connection.
  Future<void> play(WidgetTester tester, Fake fake, Json step) async {
    fake.server.serve(quizPath, step['quiz'] as Json);
    for (final message in (step['messages'] as List).cast<Json>()) {
      fake.server.sockets.last.receive(message);
      await tester.pump();
    }
    // Not to the end of the countdown.
    await tester.pump(const Duration(milliseconds: 300));
    await tester.pump(const Duration(milliseconds: 300));
  }

  /// The connection breaks, and the phone connects again.
  Future<void> reconnect(WidgetTester tester, Fake fake) async {
    final before = fake.server.sockets.length;
    fake.server.sockets.last.drop();
    await tester.pump(const Duration(milliseconds: 10));
    await tester.pump(const Duration(milliseconds: 10));
    expect(find.text('Reconnecting…'), findsOneWidget);
    await tester.pump(const Duration(seconds: 1));
    await tester.pump();
    expect(fake.server.sockets, hasLength(before + 1));
    expect(find.text('Reconnecting…'), findsNothing);
  }

  testWidgets('a whole quiz night', (tester) async {
    final evening = steps('quiz_night');
    final fake = await openQuiz(tester, evening['waiting']!);
    Future<void> next(String name) => play(tester, fake, evening[name]!);

    expect(
      '${fake.server.sockets.single.address}',
      'wss://test.crush.lu${(evening['waiting']!['quiz'] as Json)['socketPath']}',
    );
    await next('waiting');
    expect(find.text('Waiting for the quiz to start…'), findsOneWidget);
    expect(find.text('Table 1'), findsOneWidget);
    expect(find.text('0 points'), findsOneWidget);
    expect(find.text('Paul'), findsNothing);
    await tester.tap(find.text('Table 1'));
    await tester.pumpAndSettle();
    expect(find.text('Paul'), findsOneWidget);
    expect(find.text('You change tables after each round.'), findsOneWidget);
    await tester.tap(find.text('Table 1'));

    await next('first question');
    expect(find.text('Icebreaker'), findsOneWidget);
    expect(find.text('1 / 2'), findsOneWidget);
    expect(find.text('30 s'), findsOneWidget);
    expect(find.text('What is the capital of Luxembourg?'), findsOneWidget);
    expect(find.text('Esch-sur-Alzette'), findsOneWidget);
    // The table answers aloud: nothing to choose, no leaderboard to look up.
    await tester.tap(find.text('Esch-sur-Alzette'));
    expect(find.text('Submit answer'), findsNothing);
    expect(find.text('Leaderboard'), findsNothing);
    await tester.pump(const Duration(seconds: 10));
    expect(find.text('20 s'), findsOneWidget);
    await tester.pump(const Duration(seconds: 25));
    expect(find.text('0 s'), findsOneWidget);

    await next('right');
    expect(find.text('+10 points!'), findsOneWidget);
    expect(find.text('Waiting for the next question…'), findsOneWidget);
    expect(find.text('10 points'), findsNWidgets(2), reason: 'question, score');
    await tester.tap(find.text('Leaderboard'));
    await tester.pumpAndSettle();
    expect(find.textContaining('#1', findRichText: true), findsOneWidget);
    expect(find.text('#2  Table 2', findRichText: true), findsOneWidget);
    expect(find.text('Marie', findRichText: true), findsOneWidget);
    await tester.tap(find.text('Leaderboard'));

    await next('hidden word');
    expect(find.bySemanticsLabel(RegExp('gap')), findsOneWidget);
    expect(find.textContaining('___'), findsNothing);

    await next('wrong');
    expect(find.text('Incorrect'), findsOneWidget);
    expect(
      find.text('With the taste of the poison, paradise', findRichText: true),
      findsOneWidget,
    );

    await next('round over');
    expect(find.text('Round complete!'), findsOneWidget);
    expect(find.text('Next round: you move to table 2'), findsOneWidget);
    await reconnect(tester, fake);
    await next('opened again');
    expect(find.text('Next round: you move to table 2'), findsOneWidget);

    await next('move');
    expect(find.text('Move to table 2!'), findsOneWidget);
    expect(find.text('Table 2'), findsOneWidget);
    expect(find.text('Pictures'), findsOneWidget);

    await next('video');
    expect(find.text('x2 bonus'), findsOneWidget);
    expect(pages.shown.single, contains('youtube-nocookie.com/embed/'));
    // The host pauses and goes on: the film does not start again.
    await next('pause');
    expect(pages.shown, hasLength(1));

    await next('standings');
    expect(pages.shown.last, '<html></html>', reason: 'the film stops');
    // The host asked everyone to look at them.
    expect(find.textContaining('#1', findRichText: true), findsOneWidget);

    await next('finished');
    expect(find.text('Quiz complete!'), findsOneWidget);
    expect(find.text('Your score: 30 points'), findsOneWidget);
    await tester.scrollUntilVisible(find.text('Back to the event'), 200);
    await tester.tap(find.text('Back to the event'));
    await tester.pumpAndSettle();
    expect(find.byType(EventPage), findsOneWidget);
    expect(fake.server.sockets.last.isClosed, isTrue);
  });

  testWidgets('an evening without scores', (tester) async {
    final evening = steps('quiz_parents');
    final fake = await openQuiz(tester, evening['waiting']!);
    Future<void> next(String name) => play(tester, fake, evening[name]!);
    final field = find.byType(TextField);
    String draft() => tester.widget<TextField>(field).controller!.text;

    await next('waiting');
    expect(find.text('Live evening'), findsOneWidget);
    expect(find.text('The evening starts soon…'), findsOneWidget);
    expect(find.textContaining('point'), findsNothing);

    await next('question');
    expect(find.text('30 s'), findsNothing);
    expect(find.textContaining('point'), findsNothing);
    final send = find.widgetWithText(FilledButton, 'Send our answer');
    await tester.ensureVisible(send);
    expect(tester.widget<FilledButton>(send).onPressed, isNull);

    await next('a tablemate answers');
    expect(draft(), 'A picnic');
    expect(find.text('Sent to the coaches:'), findsOneWidget);

    await tester.enterText(field, ' Karaoke ');
    await tester.pump();
    await tester.ensureVisible(find.text('Update our answer'));
    await tester.tap(find.text('Update our answer'));
    expect(fake.server.sockets.last.sent.single, {
      'action': 'submit_table_answer',
      'question_id': 1,
      'text': 'Karaoke',
    });
    await next('own answer, then an empty one');
    expect(find.text('Karaoke'), findsOneWidget);
    expect(find.textContaining("didn't go through"), findsOneWidget);

    // Someone else at the table is quicker: keep what is being written.
    await tester.enterText(field, 'Karaoke and tapas');
    await play(tester, fake, evening['a tablemate answers']!);
    expect(draft(), 'Karaoke and tapas');
    expect(find.text('A picnic'), findsOneWidget);

    await next('on the screen');
    expect(find.text('The answers are on the screen now!'), findsOneWidget);
    await reconnect(tester, fake);
    await next('opened again');
    expect(draft(), 'Karaoke and tapas');
    expect(find.text('Karaoke'), findsOneWidget);
    expect(find.text('The answers are on the screen now!'), findsOneWidget);

    await next('finished');
    expect(find.text('Thanks for joining the evening!'), findsOneWidget);
    expect(find.text('Table 2'), findsNothing);
  });

  testWidgets('questions are in the language of the phone', (tester) async {
    final evening = steps('quiz_night');
    final fake = await openQuiz(
      tester,
      evening['waiting']!,
      locale: const Locale('de'),
    );
    await play(tester, fake, evening['first question']!);
    expect(find.text('Aufwärmen'), findsOneWidget);
    expect(
      find.text('Wie heißt die Hauptstadt von Luxemburg?'),
      findsOneWidget,
    );
    expect(find.text('Luxemburg-Stadt'), findsOneWidget);
    expect(find.text('10 Punkte'), findsOneWidget);
    // This one was never translated.
    await play(tester, fake, evening['hidden word']!);
    expect(
      find.textContaining('With the taste of', findRichText: true),
      findsOneWidget,
    );
  });

  testWidgets('a phone that was away catches up', (tester) async {
    final evening = steps('quiz_night');
    final fake = await openQuiz(tester, evening['waiting']!);
    await play(tester, fake, evening['waiting']!);

    // In a pocket during the first round, back while everyone moves.
    void lifecycle(List<AppLifecycleState> states) =>
        states.forEach(tester.binding.handleAppLifecycleStateChanged);
    lifecycle([AppLifecycleState.inactive, AppLifecycleState.hidden]);
    expect(fake.server.sockets.single.isClosed, isTrue);
    lifecycle([AppLifecycleState.inactive, AppLifecycleState.resumed]);
    await tester.pump();
    expect(fake.server.sockets, hasLength(2));
    final between = messageOf(evening, 'state');
    final data = (evening['opened again']!['messages'] as List).first as Json;
    (between['data'] as Json).addAll({
      ...data['data'] as Json,
      'question': null,
      'round_complete': null,
      'rounds': [
        {'status': 'done'},
        {'status': 'current'},
      ],
    });
    await play(tester, fake, {
      'quiz': evening['move']!['quiz'],
      'messages': [between, messageOf(evening, 'my_assignment')],
    });
    expect(find.text('Move to table 2!'), findsOneWidget);

    // Back when every table already has its points.
    final state = data['data'] as Json;
    await play(tester, fake, {
      'quiz': evening['move']!['quiz'],
      'messages': [
        {
          'type': 'quiz.state',
          'data': {...state, 'round_complete': false},
        },
      ],
    });
    expect(find.text('Waiting for the next question…'), findsOneWidget);
  });

  testWidgets('without a network it keeps trying', (tester) async {
    final evening = steps('quiz_night');
    final fake = await openQuiz(tester, evening['waiting']!);
    await play(tester, fake, evening['first question']!);
    fake.server.offline = true;
    fake.server.sockets.last.drop();
    await tester.pump(const Duration(minutes: 5));
    expect(find.text('Reconnecting…'), findsOneWidget);
    expect(find.text('What is the capital of Luxembourg?'), findsOneWidget);
    fake.server.offline = false;
    await tester.pump(const Duration(seconds: 30));
    await tester.pump();
    expect(find.text('Reconnecting…'), findsNothing);
    expect(fake.server.sockets, hasLength(2));
  });

  testWidgets('the quiz is for checked-in guests', (tester) async {
    final evening = steps('quiz_night');
    final fake = await openQuiz(tester, evening['waiting']!);
    // The check-in was a mistake.
    fake.server.answers.remove(quizPath);
    fake.server.sockets.single.receive({
      'type': 'quiz.table_update',
      'data': <String, dynamic>{},
    });
    await tester.pumpAndSettle();
    expect(find.text('The quiz is not open yet'), findsOneWidget);
    expect(find.text('Table 1'), findsNothing);
    expect(fake.server.sockets.single.isClosed, isTrue);
  });

  testWidgets('without tables everyone answers alone', (tester) async {
    final evening = steps('quiz_night');
    final fake = await openQuiz(tester, evening['waiting']!);
    final socket = fake.server.sockets.single;
    final state = messageOf(evening, 'state');
    (state['data'] as Json)['table_rotation'] = false;
    await play(tester, fake, {
      'quiz': {
        ...evening['waiting']!['quiz'] as Json,
        'tables': false,
        'seat': {
          ...(evening['waiting']!['quiz'] as Json)['seat'] as Json,
          'table_number': null,
          'tablemates': <Json>[],
        },
      },
      'messages': [state, messageOf(evening, 'question')],
    });
    final submit = find.widgetWithText(FilledButton, 'Submit answer');
    expect(tester.widget<FilledButton>(submit).onPressed, isNull);
    await tester.tap(find.text('Differdange'));
    await tester.tap(find.text('Luxembourg City'));
    await tester.pump();
    await tester.tap(submit);
    expect(socket.sent.single, {
      'action': 'table_answer',
      'question_id': 1,
      'answer': 'Luxembourg City',
    });
    socket.receive({
      'type': 'quiz.answer_result',
      'data': {
        'question_id': 1,
        'is_correct': true,
        'points_earned': 10,
        'correct_answer': 'Luxembourg City',
      },
    });
    await tester.pump();
    await tester.pump();
    expect(find.text('Correct!'), findsOneWidget);
    expect(find.text('+10 points!'), findsOneWidget);
  });

  testWidgets('nothing is cut off on a small phone with large text', (
    tester,
  ) async {
    for (final name in ['quiz_night', 'quiz_parents']) {
      for (final language in ['de', 'fr']) {
        final evening = steps(name);
        final fake = await openQuiz(
          tester,
          evening['waiting']!,
          locale: Locale(language),
        );
        tester.view.physicalSize = const Size(320 * 3, 568 * 3);
        tester.platformDispatcher.textScaleFactorTestValue = 2;
        addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
        for (final step in evening.values) {
          await play(tester, fake, step);
          await tester.dragFrom(const Offset(160, 400), const Offset(0, -2000));
          await tester.pump();
        }
        tester.platformDispatcher.clearTextScaleFactorTestValue();
        await tester.pumpWidget(const SizedBox());
      }
    }
  });

  testWidgets('the way in is on the start page, the event and the ticket', (
    tester,
  ) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    final home = fixture('home_evening');
    final evening = (home['evenings'] as List).single as Json;
    final event = evening['event'] as Json;
    final eventPath = '/api/app/v1/events/${event['id']}/';
    final actions = [
      ...evening['actions'] as List,
      {'label': 'Something new', 'path': '/en/events/1/something-new/'},
    ];
    evening['actions'] = actions;
    fake.server
      ..serve('/api/app/v1/home/', home)
      ..serve(
        '${eventPath}quiz/',
        steps('quiz_night')['waiting']!['quiz'] as Json,
      )
      ..serve('/api/app/v1/auth/web-session/', {
        'url': 'https://test.crush.lu/one-time/',
      })
      ..serve(eventPath, {
        ...fixture('event'),
        ...event,
        'evening': actions,
        'hasTicket': true,
      })
      ..serve('${eventPath}ticket/', {
        ...fixture('ticket'),
        'event': event,
        'evening': actions,
      });
    await openApp(tester, fake);

    Future<void> open(String button, Type screen) async {
      await tester.ensureVisible(find.text(button));
      await tester.pump();
      await tester.tap(find.text(button));
      // A page would never settle: nothing loads here. It takes the place of
      // the screen that the server does not have.
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      await tester.pump(const Duration(seconds: 1));
      expect(find.byType(screen), findsOneWidget);
    }

    Future<void> back() async {
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
    }

    expect(find.text('Live now'), findsOneWidget);
    // The same event is the next booking: one card is enough.
    expect(find.text('View ticket'), findsNothing);
    await open('Join Quiz', QuizPage);
    await back();
    // The app has no screen for this.
    await open('Something new', WebPage);
    expect(pages.opened.single, 'https://test.crush.lu/one-time/');
    await back();

    await open(event['title'] as String, EventPage);
    await open('Join Quiz', QuizPage);
    await back();
    await open('View ticket', TicketPage);
    await open('Join Quiz', QuizPage);
  });

  test('the page with a film of YouTube shows nothing else', () {
    final media = QuizMedia.fromJson({
      'kind': 'video',
      'source': 'external',
      'url': 'https://example.org/a',
      'description': 'A "castle" <on> a hill',
    });
    final page = playerPage(
      media,
      Uri.parse('https://example.org/a?b=1&c="><script>'),
    );
    expect(page, contains('<iframe src="https://example.org/a?b=1&amp;c=%22'));
    expect(page, isNot(contains('<script>')));
    expect(page, contains('title="A &quot;castle&quot; &lt;on&gt;'));
  });

  testWidgets('a film and music of crush.lu play in the app', (tester) async {
    final player = VideoPlayerPlatform.instance = FakePlayer();
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    await openApp(tester, fake);
    final navigator = tester.state<NavigatorState>(find.byType(Navigator));
    for (final kind in ['video', 'audio']) {
      final media = QuizMedia.fromJson({
        'kind': kind,
        'source': 'upload',
        'url': '/media/quiz/castle',
        'description': 'A castle',
      });
      navigator.push(
        MaterialPageRoute<void>(
          builder: (_) => Scaffold(body: QuizMediaView(media)),
        ),
      );
      await tester.pumpAndSettle();
      expect(player.opened.last.uri, 'https://test.crush.lu/media/quiz/castle');
      expect(pages.opened, isEmpty);
      await tester.tap(find.byTooltip('Play'));
      await tester.pumpAndSettle();
      expect(player.played.last, 'play');
      navigator.pop();
      await tester.pumpAndSettle();
      await player.close(tester);
      expect(player.played.last, 'dispose');
    }
  });
}
