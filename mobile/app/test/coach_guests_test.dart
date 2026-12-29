import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';
import 'server_screens.dart';

/// Whom a coach invites to an event, and the cards for a guest.
void main() {
  testWidgets('a link for a guest can be copied', (tester) async {
    final copied = <Object?>[];
    final messenger = tester.binding.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') {
        copied.add((call.arguments as Map)['text']);
      }
      return null;
    });
    addTearDown(
      () => messenger.setMockMethodCallHandler(SystemChannels.platform, null),
    );
    await open(
      tester,
      pathOf('invitations'),
      serve: (server) => server.serveScreen('invitations'),
    );
    await tap(tester, find.text('Copy Link').first);
    expect(copied.single, contains('/en/invite/'));
    expect(find.text('Copied'), findsOneWidget);
  });

  group('the cards for a guest', () {
    testWidgets('are for someone of an age', (tester) async {
      final target = addressOf('showcaseFilters');
      final fake = await open(
        tester,
        pathOf('showcaseFilters'),
        serve: (server) => server.serveScreen(
          'showcaseFilters',
          answers: [
            {'message': null, 'path': pathOf('showcase'), 'back': false},
          ],
        ),
      );
      final age = find.widgetWithText(TextField, "Guest's age");
      await tester.ensureVisible(age);
      await tester.enterText(age, 'about 31 years');
      expect(tester.widget<TextField>(age).keyboardType, TextInputType.number);
      expect(tester.widget<TextField>(age).controller!.text, '31');
      await tap(tester, find.text('Show candidates'));
      expect(fake.server.lastSentTo(target)['guest_age'], '31');
    });

    Future<Fake> openCards(WidgetTester tester) => open(
      tester,
      pathOf('showcase'),
      serve: (server) => server.serveScreen('showcase'),
    );

    testWidgets('are swiped, and nothing is sent', (tester) async {
      final fake = await openCards(tester);
      expect(find.text('Card 1 of 2'), findsOneWidget);
      expect(find.textContaining('Lena'), findsWidgets);

      await tester.fling(find.byType(Card).last, const Offset(400, 0), 2000);
      await tester.pumpAndSettle();
      expect(find.text('Card 2 of 2'), findsOneWidget);

      await tap(tester, find.text('Undo'));
      expect(find.text('Card 1 of 2'), findsOneWidget);

      await tap(tester, find.text('Could fit'));
      await tap(tester, find.text('Not for me'));
      expect(find.text('1 of 2 could fit'), findsOneWidget);
      expect(find.text('Lena'), findsOneWidget);
      expect(find.text('Nothing from this round was saved.'), findsOneWidget);
      expect(find.text('Shuffle again'), findsOneWidget);
      expect(
        fake.server.requests.where((request) => request.method == 'POST'),
        isEmpty,
      );
    });

    testWidgets('fit on a small phone', (tester) async {
      await openCards(tester);
      await useSmallPhone(tester);
      await tap(tester, find.text('Could fit'));
      await tap(tester, find.text('Could fit'));
      expect(find.text('Lena, Mara'), findsOneWidget);
    });
  });
}
