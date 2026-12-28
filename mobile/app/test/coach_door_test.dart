import 'package:crush_app/src/api.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;
import 'package:material_ui/material_ui.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import 'fakes.dart';
import 'server_screens.dart';

/// The check-in at the door of an event.
void main() {
  final address = addressOf('checkIn');

  /// Where [button] of the first guest who has it sends to.
  String targetOf(String button) =>
      blocksOf(screenOf('checkIn'), 'tools')
              .expand((tools) => (tools['actions'] as List).cast<Json>())
              .firstWhere((action) => action['button'] == button)['send']
          as String;

  Finder guest(String name) =>
      find.descendant(of: find.byType(Card), matching: find.text(name));

  testWidgets('finds a guest by name', (tester) async {
    await open(
      tester,
      pathOf('checkIn'),
      serve: (server) => server.serveScreen('checkIn'),
    );
    final field = find.byType(TextField);
    await tester.ensureVisible(field);
    expect(guest('Ben ♂'), findsOneWidget);
    // Ana stands once more among the last arrivals.
    expect(guest('Ana ♂'), findsNWidgets(2));

    await tester.enterText(field, ' BEN');
    await tester.pumpAndSettle();
    expect(guest('Ben ♂'), findsOneWidget);
    expect(guest('Ana ♂'), findsOneWidget);

    await tester.enterText(field, 'nobody');
    await tester.pumpAndSettle();
    expect(guest('Ben ♂'), findsNothing);
    expect(find.text('No attendees match your search.'), findsOneWidget);

    await tester.enterText(field, '');
    await tap(tester, find.text('Show only who has not arrived'));
    expect(guest('Ben ♂'), findsOneWidget);
    expect(guest('Ana ♂'), findsOneWidget);
    await useSmallPhone(tester);
  });

  testWidgets('keeps the search when someone else arrives', (tester) async {
    final empty = screenOf('checkIn');
    final blocks = (empty['blocks'] as List).cast<Json>();
    final recent = blocks.indexWhere(
      (block) => block['text'] == 'Recent Check-ins',
    );
    final screens = [
      {
        ...empty,
        'blocks': [
          ...blocks.take(recent),
          ...blocks.skip(recent + 2).where((block) => block['kind'] != 'fold'),
        ],
      },
      empty,
    ];
    await open(
      tester,
      pathOf('checkIn'),
      serve: (server) => server.answers[address] = (_) => FakeServer.json(
        screens.length > 1 ? screens.removeAt(0) : screens.first,
      ),
    );
    expect(find.text('Recent Check-ins'), findsNothing);
    await tester.enterText(find.byType(TextField), 'ben');
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('Recent Check-ins'), findsOneWidget);
    expect(find.text('ben'), findsOneWidget);
    expect(guest('Ana ♂'), findsOneWidget);
  });

  testWidgets('scans one ticket after the other', (tester) async {
    final scanner = FakeScanner();
    MobileScannerPlatform.instance = scanner;
    final fake = await open(
      tester,
      pathOf('checkIn'),
      serve: (server) => server.serveScreen(
        'checkIn',
        answers: [for (var i = 0; i < 3; i++) answerOf('checkIn', 0)],
      ),
    );
    await tap(tester, find.text('QR Scanner'));

    Future<void> see(String ticket) async {
      scanner.see(ticket);
      await tester.pumpAndSettle();
    }

    int sent() => fake.server.sentTo(address).length;

    const ticket = 'https://crush.lu/api/events/checkin/5/abc/';
    await see(ticket);
    await see(ticket);
    expect(sent(), 1);
    expect(fake.server.lastSentTo(address), containsPair('code', ticket));
    expect(find.text('Ben has been checked in! → Table 1'), findsOneWidget);

    await see('https://crush.lu/api/events/checkin/6/def/');
    expect(sent(), 2);

    // Undone by a coach: the same guest shows the ticket once more.
    await tester.pump(const Duration(seconds: 4));
    await see('https://crush.lu/api/events/checkin/6/def/');
    expect(sent(), 3);
  });

  testWidgets('prints a ticket on demand, or every one of them', (
    tester,
  ) async {
    final opened = fakeBrowser(tester);
    final fake = await open(
      tester,
      pathOf('checkIn'),
      serve: (server) => server
        ..serveScreen('checkIn')
        ..serve(targetOf('Check In'), answerOf('checkIn', 0))
        ..serve(targetOf('Print'), answerOf('checkIn', 1)),
    );
    await tap(tester, find.text('Check In').last);
    expect(opened, isEmpty);

    await tap(tester, find.text('Print').first);
    expect(opened, ['rawbt:base64,G0AB']);

    expect(find.text('Printer: OFF'), findsOneWidget);
    await tap(tester, find.byType(Switch));
    expect(find.text('Printer: ON'), findsOneWidget);
    expect(fake.store.values, contains('setting:printer'));
    await tap(tester, find.text('Check In').last);
    expect(opened, hasLength(2));
  });
}
