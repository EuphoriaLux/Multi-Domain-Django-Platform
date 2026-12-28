import 'package:crush_app/src/api.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;
import 'package:video_player_platform_interface/video_player_platform_interface.dart';

import 'fakes.dart';
import 'server_screens.dart';

/// A coach answers a member on WhatsApp.
void main() {
  final address = addressOf('whatsappChat');
  final field = find.byType(EditableText);

  Future<Fake> openChat(WidgetTester tester, {List<Json> answers = const []}) {
    VideoPlayerPlatform.instance = FakePlayer();
    return open(
      tester,
      pathOf('whatsappChat'),
      serve: (server) => server.serveScreen('whatsappChat', answers: answers),
    );
  }

  testWidgets('opens at the newest message', (tester) async {
    await useSmallPhone(tester);
    await openChat(tester);
    expect(find.text('Thank you!').hitTestable(), findsOneWidget);
    expect(
      find.text('Hi coach, when is the call?').hitTestable(),
      findsNothing,
    );
  });

  testWidgets('a short chat starts at the top', (tester) async {
    await open(
      tester,
      pathOf('whatsappChatClosed'),
      serve: (server) => server.serveScreen('whatsappChatClosed'),
    );
    expect(tester.getTopLeft(find.text('Sam').last).dy, lessThan(120));
  });

  testWidgets('sends an answer, and asks for the chat again', (tester) async {
    final fake = await openChat(
      tester,
      answers: [
        {'message': null, 'path': null, 'back': false},
      ],
    );
    await tester.enterText(field, 'See you there!');
    await tap(tester, find.text('Send'));
    expect(fake.server.lastSentTo(address)['message'], 'See you there!');
    expect(fake.server.timesShown(address), 2);
    expect(find.text('See you there!'), findsNothing);
  });

  testWidgets('keeps an answer that did not go out', (tester) async {
    await openChat(
      tester,
      answers: [
        {'code': 'refused', 'message': 'WhatsApp said no.'},
      ],
    );
    await tester.enterText(field, 'See you there!');
    await tap(tester, find.text('Send'));
    expect(find.text('WhatsApp said no.'), findsOneWidget);
    expect(find.text('See you there!'), findsOneWidget);
  });

  testWidgets('loads a voice message when it is played', (tester) async {
    await openChat(tester);
    final player = VideoPlayerPlatform.instance as FakePlayer;
    expect(player.opened, isEmpty);
    await tester.ensureVisible(find.byTooltip('Play'));
    await tester.tap(find.byTooltip('Play'));
    await tester.pump();
    await tester.pump();
    expect(player.opened, hasLength(1));
    expect(player.played.last, 'play');
    await tester.tap(find.byTooltip('Pause'));
    await tester.pumpWidget(const SizedBox());
    await player.close(tester);
  });
}
