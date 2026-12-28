import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;
import 'package:http/http.dart' as http;

import 'fakes.dart';
import 'server_screens.dart';

/// A coach hosts a quiz night.
void main() {
  final address = addressOf('hostQuestion');
  final board = blocksOf(screenOf('hostQuestion'), 'scores').single;
  final question = ((board['action'] as Json)['data'] as Json)['question_id'];
  final [first as Json, second as Json] = board['tables'] as List;
  const done = {'message': null, 'path': null, 'back': false};

  /// The question, while [scored] of its tables have a score.
  Json asking(List<Json> scored) => {
    ...screenOf('hostQuestion'),
    'blocks': [
      {
        ...board,
        'tables': [
          for (final table in [first, second])
            {...table, 'isScored': scored.contains(table)},
        ],
      },
    ],
  };

  /// A server whose quiz the test moves on with [shown].
  late Json shown;
  http.Response answer(http.Request request) =>
      FakeServer.json(request.method == 'GET' ? shown : done);

  Future<Fake> openPanel(WidgetTester tester) => open(
    tester,
    pathOf('hostQuestion'),
    serve: (server) => server.answers[address] = answer,
  );

  Finder mark(Json table, {required bool isCorrect}) =>
      find.bySemanticsLabel(table[isCorrect ? 'yes' : 'no'] as String);

  List<Object?> sent(Fake fake, String key) => [
    for (final request in fake.server.sentTo(address))
      (jsonDecode(request.body) as Json)[key],
  ];

  void tell(Fake fake, Json data) => fake.server.sockets.last.receive({
    'type': 'quiz.score_hold',
    'data': {'question_id': question, ...data},
  });

  setUp(() => shown = asking([]));

  testWidgets('the last table waits for an Undo', (tester) async {
    final fake = await openPanel(tester);
    await tap(tester, mark(first, isCorrect: true));
    expect(sent(fake, 'action'), ['score_table']);
    expect(sent(fake, 'table_id'), [first['id']]);

    await tap(tester, mark(second, isCorrect: false));
    expect(find.text('Revealing in 3s'), findsOneWidget);
    expect(sent(fake, 'action'), ['score_table', 'hold_score']);
    await tester.pump(const Duration(seconds: 1));
    expect(find.text('Revealing in 2s'), findsOneWidget);
    await tap(tester, find.text('Undo'));
    expect(sent(fake, 'action').last, 'cancel_hold');
    await tester.pump(const Duration(seconds: 5));
    expect(sent(fake, 'action'), hasLength(3));

    // Now the right one.
    await tap(tester, mark(second, isCorrect: true));
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(find.textContaining('Revealing'), findsNothing);
    expect(sent(fake, 'action').last, 'score_table');
    expect(sent(fake, 'table_id').last, second['id']);
    expect(sent(fake, 'is_correct').last, true);
  });

  testWidgets('a mistake can be put right before the reveal', (tester) async {
    shown = asking([first]);
    final fake = await openPanel(tester);
    await tap(tester, mark(first, isCorrect: false));
    await tap(tester, mark(first, isCorrect: false));
    await tap(tester, mark(first, isCorrect: true));
    expect(sent(fake, 'is_correct'), [false, true]);

    shown = screenOf('hostScored');
    fake.server.sockets.last.receive({'type': 'quiz.reveal_scores'});
    await tester.pump(const Duration(milliseconds: 300));
    await tester.pumpAndSettle();
    expect(find.text('Next Question'), findsOneWidget);
    await tap(tester, mark(first, isCorrect: false));
    expect(sent(fake, 'is_correct'), hasLength(2));
  });

  testWidgets('a score that did not arrive can be sent again', (tester) async {
    final fake = await openPanel(tester);
    fake.server.offline = true;
    await tap(tester, mark(first, isCorrect: true));
    fake.server.offline = false;
    await tester.pump(const Duration(seconds: 5));
    await tap(tester, mark(first, isCorrect: true));
    expect(sent(fake, 'action'), ['score_table']);
  });

  testWidgets('another host holds the last table', (tester) async {
    shown = asking([first]);
    final fake = await openPanel(tester);
    expect(fake.server.sockets.single.address.path, startsWith('/ws/quiz/'));
    final hold = {
      'table_id': second['id'],
      'is_correct': true,
      'active': true,
      'seconds': 3,
    };
    tell(fake, hold);
    await tester.pumpAndSettle();
    expect(find.text('Revealing in 3s'), findsOneWidget);
    // Theirs to send.
    await tap(tester, mark(second, isCorrect: false));
    await tester.pump(const Duration(seconds: 4));
    expect(find.text('Revealing in 0s'), findsOneWidget);
    expect(fake.server.sentTo(address), isEmpty);
    // They are gone: the table is free again.
    await tester.pump(const Duration(seconds: 2));
    expect(find.textContaining('Revealing'), findsNothing);

    tell(fake, hold);
    await tester.pumpAndSettle();
    tell(fake, {...hold, 'active': false});
    await tester.pumpAndSettle();
    expect(find.textContaining('Revealing'), findsNothing);
    tell(fake, {...hold, 'question_id': -1});
    await tester.pumpAndSettle();
    expect(find.textContaining('Revealing'), findsNothing);
  });

  testWidgets('what others do is on the screen at once', (tester) async {
    shown = screenOf('hostDraft');
    final fake = await openPanel(tester);
    expect(find.text('Start Quiz'), findsOneWidget);
    expect(find.text('1. Icebreaker'), findsOneWidget);
    final before = fake.server.timesShown(address);
    shown = screenOf('hostQuestion');
    final socket = fake.server.sockets.last;
    for (final type in ['quiz.status', 'quiz.question']) {
      socket.receive({'type': type, 'data': const <String, Object?>{}});
    }
    await tester.pump(const Duration(milliseconds: 300));
    await tester.pumpAndSettle();
    expect(fake.server.timesShown(address), before + 1);
    expect(find.text('Start Quiz'), findsNothing);
    // What was only of use before the start is folded.
    expect(find.text('1. Icebreaker'), findsNothing);
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(socket.isClosed, isTrue);
  });

  for (final name in ['hostDraft', 'hostQuestion', 'hostBreak']) {
    testWidgets('$name fits on a small phone', (tester) async {
      shown = screenOf(name);
      await openPanel(tester);
      await useSmallPhone(tester);
    });
  }
}
