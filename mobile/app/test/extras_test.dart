import 'dart:ui' show CheckedState;

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:crush_app/src/screens/server_page.dart';
import 'package:crush_app/src/server_view.dart';
import 'package:flutter/gestures.dart';

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_scanner/mobile_scanner.dart';
import 'package:video_player_platform_interface/video_player_platform_interface.dart';

import 'fakes.dart';
import 'server_screens.dart';

/// Polls, feedback, journeys, gifts and the Advent calendar.
void main() {
  Json goTo(String path) => {
    'message': null,
    'path': path,
    'back': false,
    'screen': null,
  };

  Future<void> back(WidgetTester tester) async {
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
  }

  bool isChecked(WidgetTester tester, String option) =>
      tester.getSemantics(find.text(option)).flagsCollection.isChecked ==
      CheckedState.isTrue;

  group('a poll', () {
    testWidgets('has options with a text and a picture', (tester) async {
      final semantics = tester.ensureSemantics();
      final address = addressOf('poll');
      final fake = await open(
        tester,
        pathOf('poll'),
        serve: (server) => server.serveScreen(
          'poll',
          answers: [answerOf('poll', 0), answerOf('poll', 1)],
        ),
      );
      expect(find.text('Karaoke with everybody.'), findsOneWidget);

      await tap(tester, find.text('Submit Vote'));
      expect(fake.server.lastSentTo(address), {'option_ids': ''});
      expect(find.text('No options selected'), findsOneWidget);

      await tap(tester, find.text('🎤 Wine tasting'));
      expect(isChecked(tester, '🎤 Wine tasting'), isTrue);
      expect(isChecked(tester, '🎤 Karaoke'), isFalse);
      final shown = fake.server.timesShown(address);
      await tap(tester, find.text('Submit Vote'));
      expect(fake.server.lastSentTo(address), {'option_ids': '2'});
      expect(fake.server.timesShown(address), greaterThan(shown));
      semantics.dispose();
    });

    testWidgets('can take more than one answer', (tester) async {
      final fake = await open(
        tester,
        pathOf('manyChoices'),
        serve: (server) =>
            server.serveScreen('manyChoices', answers: [answerOf('poll', 1)]),
      );
      for (final option in ['Wine tasting', 'Karaoke', 'Wine tasting']) {
        await tap(tester, find.text('🎤 $option'));
      }
      await tap(tester, find.text('🎤 Wine tasting'));
      await tap(tester, find.text('Submit Vote'));
      final sent = fake.server.lastSentTo(addressOf('manyChoices'));
      expect(sent['option_ids'], hasLength(2));
    });
  });

  testWidgets('feedback has a scale', (tester) async {
    final fake = await open(
      tester,
      pathOf('feedback'),
      serve: (server) =>
          server.serveScreen('feedback', answers: [answerOf('feedback', 0)]),
    );
    final slider = find.byType(Slider);
    await tester.tapAt(tester.getTopRight(slider) + const Offset(-30, 24));
    await tester.pumpAndSettle();
    await tap(tester, find.text('Submit feedback'));
    expect(
      fake.server.lastSentTo(addressOf('feedback')),
      containsPair('nps_score', '10'),
    );
  });

  testWidgets('an event has more to say on a screen of its own', (
    tester,
  ) async {
    final event = fixture('event');
    final address = ServerView.addressFor(event['webPath'] as String);
    await open(
      tester,
      event['webPath'] as String,
      serve: (server) => server.serve(address, screenOf('event')),
    );
    expect(find.byType(EventPage), findsOneWidget);
    await tester.scrollUntilVisible(
      find.text('More about this event'),
      200,
      scrollable: find.byType(Scrollable).first,
    );
    expect(find.text('Share this event'), findsOneWidget);
    await tap(tester, find.text('More about this event'));
    expect(find.byType(ServerPage), findsOneWidget);
    expect(find.text('🍷 Tasting formulas'), findsOneWidget);
    await useSmallPhone(tester);
  });

  group('a journey', () {
    testWidgets('goes back to the chapter, not to a second one', (
      tester,
    ) async {
      final fake = await open(
        tester,
        pathOf('journeyMap'),
        serve: (server) => server
          ..serveScreen('journeyMap')
          ..serveScreen('chapter')
          ..serveScreen('riddle'),
      );
      final navigator = tester.state<NavigatorState>(find.byType(Navigator));
      await tap(tester, find.text('Revisit Chapter 💕').first);
      openCrushPath(navigator, pathOf('riddle'));
      await tester.pumpAndSettle();
      final shown = fake.server.timesShown(addressOf('chapter'));
      await tap(tester, find.text('Back to Chapter'));
      expect(find.text('Down the Rabbit Hole'), findsWidgets);
      expect(fake.server.timesShown(addressOf('chapter')), greaterThan(shown));
      await back(tester);
      expect(find.text('Total Points'), findsOneWidget);
    });

    testWidgets('gives a hint and says when an answer is wrong', (
      tester,
    ) async {
      final fake = await open(
        tester,
        pathOf('riddle'),
        serve: (server) => server.serveScreen(
          'riddle',
          answers: [answerOf('riddle', 0), answerOf('riddle', 1)],
        ),
      );
      await tester.enterText(find.byType(TextField), 'x');
      await tap(tester, find.text('Submit Answer'));
      expect(fake.server.lastSentTo(addressOf('riddle')), {'answer': 'x'});
      expect(find.textContaining('Not quite right'), findsOneWidget);
      await tap(tester, find.textContaining('Hint 1'));
      expect(fake.server.lastSentTo(addressOf('riddle')), {'hint_number': 1});
    });

    testWidgets('has things to put in order', (tester) async {
      final fake = await open(
        tester,
        pathOf('timeline'),
        serve: (server) => server.serveScreen(
          'timeline',
          answers: [answerOf('timeline', 0), answerOf('timeline', 0)],
        ),
      );
      final address = addressOf('timeline');
      final start = [
        for (final row in tester.widgetList<Text>(find.textContaining('. ')))
          row.data!.substring(3),
      ];
      expect(start, hasLength(5));
      await tap(tester, find.byTooltip('Move down').first);
      expect(find.text('2. ${start.first}'), findsOneWidget);
      await tap(tester, find.byTooltip('Move up').at(1));
      expect(find.text('1. ${start.first}'), findsOneWidget);

      final handle = find.byIcon(Icons.drag_handle).first;
      await tester.ensureVisible(handle);
      await tester.pumpAndSettle();
      final gesture = await tester.startGesture(tester.getCenter(handle));
      await tester.pump(kPressTimeout);
      for (var step = 0; step < 10; step++) {
        await gesture.moveBy(const Offset(0, 35));
        await tester.pump(const Duration(milliseconds: 50));
      }
      await gesture.up();
      await tester.pumpAndSettle();
      expect(find.text('1. ${start.first}'), findsNothing);
      expect(find.textContaining('. ${start.first}'), findsOneWidget);

      await tap(tester, find.text('Submit Timeline'));
      expect((fake.server.lastSentTo(address)['answer'] as List).toSet(), {
        '0',
        '1',
        '2',
        '3',
        '4',
      });
    });

    testWidgets('has a photo behind a puzzle', (tester) async {
      final semantics = tester.ensureSemantics();
      final fake = await open(
        tester,
        pathOf('puzzle'),
        serve: (server) =>
            server.serveScreen('puzzle', answers: [answerOf('puzzle', 0)]),
      );
      final piece = find.bySemanticsLabel(RegExp(r'^6\. Puzzle piece: locked'));
      final shown = fake.server.timesShown(addressOf('puzzle'));
      await tap(tester, piece);
      expect(fake.server.lastSentTo(addressOf('puzzle')), {'piece_index': 5});
      expect(find.text('Piece unlocked! -50 points'), findsOneWidget);
      expect(fake.server.timesShown(addressOf('puzzle')), shown + 1);
      semantics.dispose();
    });

    testWidgets('has a letter with a film and a song', (tester) async {
      final player = VideoPlayerPlatform.instance = FakePlayer();
      await open(
        tester,
        pathOf('letter'),
        serve: (server) => server.serveScreen('letter'),
      );
      expect(player.opened, hasLength(2));
      await tap(tester, find.byTooltip('Play').first);
      expect(player.played.last, 'play');
      await tester.tap(find.byTooltip('Pause'));
      await tester.pump();
      expect(player.played.last, 'pause');
      await back(tester);
      await player.close(tester);
      expect(player.played.where((call) => call == 'dispose'), hasLength(2));
    });

    testWidgets('says when a film is not there', (tester) async {
      VideoPlayerPlatform.instance = FakePlayer()..isBroken = true;
      await open(
        tester,
        pathOf('letter'),
        serve: (server) => server.serveScreen('letter'),
      );
      expect(find.text('Media unavailable'), findsWidgets);
      expect(find.byTooltip('Play'), findsNothing);
    });
  });

  group('the Advent calendar', () {
    testWidgets('opens a door', (tester) async {
      final semantics = tester.ensureSemantics();
      await open(
        tester,
        pathOf('advent'),
        serve: (server) => server
          ..serveScreen('advent')
          ..serveScreen('door'),
      );
      // A door of the days to come.
      await tap(tester, find.text('6'));
      expect(find.text('1/24 doors opened · Day 5'), findsOneWidget);
      await tap(tester, find.bySemanticsLabel('Door 2, ready to open'));
      expect(find.text("You've opened Door 2!"), findsOneWidget);
      semantics.dispose();
    });

    testWidgets('reads the code on a gift once', (tester) async {
      final scanner = FakeScanner();
      MobileScannerPlatform.instance = scanner;
      final address = addressOf('scanner');
      final fake = await open(
        tester,
        pathOf('scanner'),
        serve: (server) => server
          ..serveScreen(
            'scanner',
            answers: [answerOf('scanner', 0), goTo(pathOf('door'))],
          )
          ..serveScreen('door'),
      );
      for (var frame = 0; frame < 2; frame++) {
        scanner.see('https://example.org/menu');
        await tester.pumpAndSettle();
      }
      expect(fake.server.sentTo(address), hasLength(1));
      expect(find.text('Invalid QR code.'), findsOneWidget);
      scanner.see('https://crush.lu/en/advent/qr/a/');
      await tester.pumpAndSettle();
      expect(fake.server.lastSentTo(address), {
        'code': 'https://crush.lu/en/advent/qr/a/',
      });
      expect(find.text("You've opened Door 2!"), findsOneWidget);
    });
  });
}
