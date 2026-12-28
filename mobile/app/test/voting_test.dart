import 'dart:convert';
import 'dart:io';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/screens/presentations_page.dart';
import 'package:crush_app/src/screens/voting_page.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';

typedef Fake = ({dynamic session, FakeServer server, MemoryStore store});

const votingPath = '/api/app/v1/events/1/voting/';
const roundPath = '/api/app/v1/events/1/presentations/';

/// An evening as the server's own tests recorded it for a guest.
final Map<String, Json> evening = {
  for (final step in jsonDecode(
    File('test/fixtures/voting.json').readAsStringSync(),
  ) as List)
    (step as Json)['name'] as String: step,
};

Json answerAt(String name) => evening[name]!['answer'] as Json;

/// The id of the option called [name].
int option(String name) =>
    [
          for (final category in answerAt('open')['categories'] as List)
            ...((category as Json)['options'] as List).cast<Json>(),
        ].firstWhere((option) => option['name'] == name)['id']
        as int;

void main() {
  Future<Fake> openPage(
    WidgetTester tester,
    String path,
    Json answer, {
    Locale locale = const Locale('en'),
  }) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    fake.server.serve(path, answer);
    await openApp(tester, fake, locale: locale);
    tester
        .state<NavigatorState>(find.byType(Navigator).first)
        .push(
          MaterialPageRoute<void>(
            builder: (_) => path == votingPath
                ? const VotingPage(1)
                : const PresentationsPage(1),
          ),
        );
    await tester.pumpAndSettle();
    return fake;
  }

  /// The next time the phone asks, things are as at [name].
  Future<void> play(WidgetTester tester, Fake fake, String name) async {
    final path = evening[name]!['page'] == 'voting' ? votingPath : roundPath;
    fake.server.serve(path, answerAt(name));
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.ensureVisible(finder);
    await tester.pumpAndSettle();
    await tester.tap(finder);
    await tester.pumpAndSettle();
  }

  Future<void> show(WidgetTester tester, Finder finder) =>
      tester.scrollUntilVisible(
        finder,
        200,
        scrollable: find.byType(Scrollable).last,
      );

  Finder button(String label) => find.widgetWithText(FilledButton, label);

  bool isEnabled(WidgetTester tester, Finder finder) =>
      tester.widget<FilledButton>(finder).onPressed != null;

  testWidgets('from the check-in to the results', (tester) async {
    final fake = await openPage(tester, votingPath, answerAt('not checked in'));
    expect(find.text('Voting starts soon'), findsOneWidget);
    expect(find.text('Voting starts in'), findsOneWidget);
    expect(find.text('01:59'), findsOneWidget);
    await tester.pump(const Duration(seconds: 1));
    expect(find.text('01:58'), findsOneWidget);
    expect(find.text('Check-in required'), findsOneWidget);
    await show(tester, find.text('Forbidden Word Challenge'));
    expect(find.byType(RadioListTile<int>), findsNothing);

    await play(tester, fake, 'checked in');
    expect(find.text('Check-in required'), findsNothing);

    await play(tester, fake, 'open');
    expect(find.text('Voting open'), findsOneWidget);
    expect(isEnabled(tester, button('Choose one in each category')), isFalse);
    await tap(tester, find.text('With Favorite Music'));
    expect(isEnabled(tester, button('Choose one in each category')), isFalse);
    await show(tester, find.text('Spicy Questions First'));
    await tap(tester, find.text('Spicy Questions First'));

    // Asking again does not undo what is picked.
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
    fake.server
      ..serve('${votingPath}vote/', answerAt('voted'))
      ..serve(votingPath, answerAt('voted'));
    await tester.tap(button('Submit my votes'));
    await tester.pumpAndSettle();
    expect(jsonDecode(fake.server.last('${votingPath}vote/').body), {
      'options': [
        option('With Favorite Music'),
        option('Spicy Questions First'),
      ],
    });
    expect(find.text("You've voted in both categories!"), findsOneWidget);
    expect(find.text('Results so far'), findsOneWidget);
    expect(find.text('Your vote'), findsWidgets);
    expect(find.text('1 vote · 50%'), findsWidgets);
    expect(find.byType(RadioListTile<int>), findsNothing);

    await play(tester, fake, 'closed');
    expect(find.text('Voting closed'), findsOneWidget);
    expect(
      find.text(
        'Everyone presents with “With Favorite Music”, then speed dating '
        'begins with “Spicy Questions First”!',
      ),
      findsOneWidget,
    );
    await show(tester, find.text('Voting results'));
    expect(find.text('Most voted'), findsOneWidget);
    expect(find.text('3 votes · 100%'), findsOneWidget);
    await tester.drag(find.byType(Scrollable).last, const Offset(0, 2000));
    await tester.pumpAndSettle();

    fake.server.serve(roundPath, answerAt('before the first'));
    await tap(tester, button('Go to presentations'));
    expect(find.byType(PresentationsPage), findsOneWidget);
  });

  testWidgets('changing a vote', (tester) async {
    final fake = await openPage(tester, votingPath, answerAt('voted'));
    await tap(tester, find.text('Change your vote'));
    expect(isEnabled(tester, button('Update my votes')), isTrue);
    await tap(tester, find.text('5 Predefined Questions'));

    // It closed a moment ago: crush.lu says so, and the page follows.
    fake.server.serve('${votingPath}vote/', {
      'code': 'voting_closed',
      'message': 'Voting is not currently open for this event.',
    }, status: 409);
    await tester.tap(button('Update my votes'));
    await tester.pumpAndSettle();
    expect(find.textContaining('not currently open'), findsOneWidget);
    expect(jsonDecode(fake.server.last('${votingPath}vote/').body), {
      'options': [
        option('5 Predefined Questions'),
        option('Spicy Questions First'),
      ],
    });
    await play(tester, fake, 'closed');
    expect(find.text('Voting closed'), findsOneWidget);
    expect(find.byType(RadioListTile<int>), findsNothing);
  });

  testWidgets('a late coach, a room that wants no presentations, no votes', (
    tester,
  ) async {
    final fake = await openPage(tester, votingPath, {
      ...answerAt('checked in'),
      'secondsLeft': 0,
    });
    expect(find.text('Your coach opens the vote in a moment.'), findsOneWidget);

    fake.server.serve(votingPath, {
      ...answerAt('closed'),
      'skipsPresentations': true,
      'presentationsPath': null,
    });
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
    expect(find.text('The group voted to skip presentations!'), findsOneWidget);
    expect(button('Go to presentations'), findsNothing);

    fake.server.serve(votingPath, {
      ...answerAt('open'),
      'kind': 'closed',
      'voters': 0,
      'presentationsPath': '/en/events/1/presentations/',
    });
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
    expect(find.text('Voting has ended'), findsOneWidget);
    expect(find.textContaining('You did not vote'), findsOneWidget);
    expect(find.text('Voting results'), findsNothing);
    expect(button('Go to presentations'), findsOneWidget);
  });

  testWidgets('the presentations, one after the other', (tester) async {
    final fake = await openPage(
      tester,
      roundPath,
      answerAt('before the first'),
    );
    expect(find.text('0 of 3 done'), findsOneWidget);
    expect(find.textContaining('With Favorite Music'), findsOneWidget);
    expect(
      find.textContaining('Waiting for the presentations'),
      findsOneWidget,
    );

    await play(tester, fake, 'somebody');
    expect(find.text('Paul'), findsOneWidget);
    expect(find.text('Concerts'), findsOneWidget);
    expect(find.text('Warm'), findsOneWidget);
    expect(find.text('Up next: Marie'), findsOneWidget);
    expect(find.text('Your choice is completely anonymous.'), findsOneWidget);
    final paul = (answerAt('somebody')['presenter'] as Json)['id'];
    fake.server
      ..serve('${roundPath}impression/', answerAt('liked'))
      ..serve(roundPath, answerAt('liked'));
    await tap(tester, find.text('Yes!'));
    expect(jsonDecode(fake.server.last('${roundPath}impression/').body), {
      'presenter': paul,
      'liked': true,
    });
    expect(button('Yes!'), findsOneWidget);
    expect(button('Pass'), findsNothing);
    expect(find.textContaining('You can still change it'), findsOneWidget);
    await tap(tester, find.text('Pass'));
    expect(jsonDecode(fake.server.last('${roundPath}impression/').body), {
      'presenter': paul,
      'liked': false,
    });

    await play(tester, fake, 'oneself');
    expect(find.text("You're presenting!"), findsOneWidget);
    expect(find.text('First impression?'), findsNothing);

    await play(tester, fake, 'last');
    expect(find.textContaining('Up next'), findsNothing);
    fake.server.offline = true;
    await tester.pump(const Duration(seconds: 90));
    await tester.pumpAndSettle();
    expect(find.text("Time's up!"), findsOneWidget);
    expect(find.text('Reconnecting…'), findsOneWidget);
    fake.server.offline = false;

    await play(tester, fake, 'finished');
    expect(find.text('All presentations done!'), findsOneWidget);
    expect(find.textContaining('completely private'), findsOneWidget);
    expect(find.text('Reconnecting…'), findsNothing);
  });

  testWidgets('a break, and a round that never was', (tester) async {
    final fake = await openPage(tester, roundPath, {
      ...answerAt('before the first'),
      'done': 1,
    });
    expect(find.text('Who is next?'), findsOneWidget);
    fake.server.serve(roundPath, {
      ...answerAt('before the first'),
      'kind': 'skipped',
      'total': 0,
    });
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(find.text('The group voted to skip presentations!'), findsOneWidget);
  });

  testWidgets('presentations are for those who are there', (tester) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    fake.server.serve(roundPath, {
      'code': 'not_checked_in',
      'message': 'You need to check in at the event.',
    }, status: 409);
    await openApp(tester, fake);
    tester
        .state<NavigatorState>(find.byType(Navigator).first)
        .push(
          MaterialPageRoute<void>(builder: (_) => const PresentationsPage(1)),
        );
    await tester.pumpAndSettle();
    expect(find.text('You need to check in at the event.'), findsOneWidget);
    // The coach checks the member in.
    fake.server.serve(roundPath, answerAt('somebody'));
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(find.text('Paul'), findsOneWidget);
  });

  testWidgets('nothing is cut off on a small phone with large text', (
    tester,
  ) async {
    for (final language in ['de', 'fr']) {
      for (final MapEntry(key: name, value: step) in evening.entries) {
        await openPage(
          tester,
          step['page'] == 'voting' ? votingPath : roundPath,
          answerAt(name),
          locale: Locale(language),
        );
        await useSmallPhone(tester);
        for (var screen = 0; screen < 9; screen++) {
          await tester.dragFrom(const Offset(160, 400), const Offset(0, -350));
          await tester.pumpAndSettle();
        }
        await tester.pumpWidget(const SizedBox());
      }
    }
  });
}
