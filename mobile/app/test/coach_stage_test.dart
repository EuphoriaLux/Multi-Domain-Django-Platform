import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/map_layers.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';
import 'server_screens.dart';

/// What a coach controls while an event is on.
void main() {
  const done = {'message': 'Done', 'path': null, 'back': false};

  /// Where [button] on the screen [name] sends to.
  String targetOf(String name, String button) {
    Iterable<Json> buttons(Object? part) => switch (part) {
      {'button': _, 'send': String()} => [part as Json],
      final Map<Object?, Object?> json => json.values.expand(buttons),
      final List<Object?> list => list.expand(buttons),
      _ => const [],
    };
    return buttons(screenOf(name))
            .firstWhere((action) => action['button'] == button)['send']
        as String;
  }

  testWidgets('the next presenter comes after a question', (tester) async {
    final target = targetOf('presentationsOn', 'Next Presenter →');
    final fake = await open(
      tester,
      pathOf('presentationsOn'),
      serve: (server) => server
        ..serveScreen('presentationsOn')
        ..serve(target, done),
    );
    await tap(tester, find.text('Next Presenter →'));
    expect(find.text('Advance to the next presenter?'), findsOneWidget);
    expect(fake.server.sentTo(target), isEmpty);
    await tap(tester, find.text('Yes'));
    expect(fake.server.sentTo(target), hasLength(1));
    await useSmallPhone(tester);
  });

  group('a hunt', () {
    setUp(fakeMap);

    testWidgets('shows its stations and teams on a map', (tester) async {
      await open(
        tester,
        pathOf('huntOn'),
        serve: (server) => server.serveScreen('huntOn'),
      );
      final pin = find.byTooltip('1. Gëlle Fra');
      await tester.ensureVisible(pin);
      await tester.pumpAndSettle();
      expect(find.byType(MapTiles), findsOneWidget);
      expect(find.byTooltip('3. Pont Adolphe'), findsOneWidget);
      expect(find.byTooltip('The Foxes'), findsOneWidget);
      await tester.tap(pin);
      await tester.pumpAndSettle();
      expect(find.text('1. Gëlle Fra'), findsOneWidget);
      await tester.pump(const Duration(seconds: 3));
      await useSmallPhone(tester);
    });

    testWidgets('goes on when the coach has seen the team', (tester) async {
      final target = targetOf('huntOn', 'Mark as arrived');
      final fake = await open(
        tester,
        pathOf('huntOn'),
        serve: (server) => server
          ..serveScreen('huntOn')
          ..serve(target, done),
      );
      await tap(tester, find.text('Mark as arrived'));
      expect(find.text('Is The Foxes at Gëlle Fra?'), findsOneWidget);
      await tap(
        tester,
        find.descendant(
          of: find.byType(AlertDialog),
          matching: find.widgetWithText(TextButton, 'Mark as arrived'),
        ),
      );
      expect(fake.server.lastSentTo(target).keys, {'team_id', 'station_id'});
    });

    testWidgets('with rounds shows the time that is left', (tester) async {
      final round = screenOf('walkOn');
      final change = {
        ...round,
        'blocks': [
          for (final block in (round['blocks'] as List).cast<Json>())
            block['kind'] == 'clock'
                ? {'kind': 'clock', 'text': 'Starts in', 'seconds': 50}
                : block,
        ],
      };
      final screens = [round, change];
      await open(
        tester,
        pathOf('walkOn'),
        serve: (server) => server.answers[addressOf('walkOn')] = (_) =>
            FakeServer.json(
              screens.length > 1 ? screens.removeAt(0) : screens.single,
            ),
      );
      expect(find.textContaining(RegExp(r'^0[45]:\d\d$')), findsOneWidget);
      await tester.pump(const Duration(seconds: 4));
      await tester.pumpAndSettle();
      expect(find.textContaining(RegExp(r'^Starts in 00:')), findsOneWidget);
    });
  });
}
