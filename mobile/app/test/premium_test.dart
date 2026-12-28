import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/home_cards.dart';
import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/home_page.dart';
import 'package:crush_app/src/screens/server_page.dart';
import 'package:crush_app/src/web_page.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';
import 'server_screens.dart';

/// Coaching, Premium, rewards and the founders' campaign.
void main() {
  const homePath = '/api/app/v1/home/';

  group('the Coaching tab', () {
    testWidgets('shows the offers, and a coach to talk to', (tester) async {
      final fake = await start(tester, (server) {
        server
          ..serveScreen('coaching')
          ..serveScreen('offer');
      });
      await tap(tester, find.text('Coaching'));
      expect(find.text('Profile review call'), findsOneWidget);
      expect(find.text('First date workshop'), findsOneWidget);
      expect(find.byType(CrushWebView), findsNothing);

      await tap(tester, find.text('Choose a coach'));
      expect(find.text('Ben'), findsOneWidget);
      expect(find.text('First dates'), findsOneWidget);
      expect(find.text('Booking opens soon'), findsOneWidget);

      // Back in the tab, a tap on it asks again.
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      final before = fake.server.timesShown(addressOf('coaching'));
      await tester.tap(find.byIcon(Icons.school_outlined).last);
      await tester.pumpAndSettle();
      expect(fake.server.timesShown(addressOf('coaching')), before + 1);
    });

    testWidgets('sends to the website when the server is older', (
      tester,
    ) async {
      await start(tester, (server) {
        server.serve(addressOf('coaching'), {'code': 'no_screen'}, status: 404);
      });
      await tap(tester, find.text('Coaching'));
      expect(find.text('This page is only on the website.'), findsOneWidget);
      expect(find.text('Open in the browser'), findsOneWidget);
    });
  });

  testWidgets('choosing a coach leads to the start page', (tester) async {
    final fake = await open(
      tester,
      pathOf('coaches'),
      serve: (server) => server
        ..serve(homePath, fixture('home_full'))
        ..serveScreen('coaches', answers: [answerOf('coaches', 0)]),
    );
    // Not from Home: the first tab comes to the front as well.
    expect(find.text('Hello, I am Ben.'), findsOneWidget);
    await tap(tester, find.text('Choose Ben'));
    final sent = fake.server.lastSentTo(addressOf('coaches'));
    expect(sent.keys, ['coach']);
    expect(find.byType(ServerPage), findsNothing);
    expect(find.byType(HomePage), findsOneWidget);
    expect(find.textContaining("We've reserved Ben for you"), findsOneWidget);
  });

  testWidgets('a link to the dashboard closes what is open', (tester) async {
    await open(
      tester,
      '/en/crush-connect/home/',
      serve: (server) => server.serveScreen('coaching'),
    );
    final navigator = tester.state<NavigatorState>(find.byType(Navigator));
    navigator.popUntil((route) => route.isFirst);
    await tester.pumpAndSettle();
    await tap(tester, find.text('Coaching'));
    expect(find.byType(HomePage), findsNothing);
    openCrushPath(navigator, '/de/dashboard/');
    await tester.pumpAndSettle();
    expect(navigator.canPop(), isFalse);
    expect(find.byType(HomePage), findsOneWidget);
  });

  testWidgets('what Premium adds, also for who can not see', (tester) async {
    await open(
      tester,
      pathOf('premium'),
      serve: (server) => server.serveScreen('premium'),
    );
    expect(find.text('Free vs Premium'), findsOneWidget);
    expect(find.text('Open beta until Premium opens'), findsOneWidget);
    expect(find.bySemanticsLabel('Not included'), findsNWidgets(4));
    expect(find.text('Available outside the mobile app'), findsOneWidget);

    const answer = 'For as long as you are Premium.';
    expect(find.textContaining(answer), findsNothing);
    await tap(tester, find.text('How long does my coach stay with me?'));
    expect(find.textContaining(answer), findsOneWidget);
  });

  testWidgets('the rewards, and Premium that is not renewed', (tester) async {
    final fake = await open(
      tester,
      '/en/dashboard/',
      serve: (server) => server
        ..serve(homePath, fixture('home_full'))
        ..serveScreen('membership', answers: [answerOf('membership', 0)]),
    );
    await tester.scrollUntilVisible(find.text('Membership'), 300);
    await tap(tester, find.text('Membership'));
    expect(find.byType(MembershipCard), findsOneWidget);
    expect(find.text('Reward Levels'), findsOneWidget);
    expect(find.text('+100 points'), findsOneWidget);
    final before = fake.server.timesShown(addressOf('membership'));
    await tap(tester, find.text('Cancel renewal'));
    expect(fake.server.lastSentTo(addressOf('membership')), {
      'renewal': 'stop',
    });
    expect(find.textContaining('Your Premium will not renew.'), findsOneWidget);
    expect(fake.server.timesShown(addressOf('membership')), before + 1);
  });

  testWidgets('a supporter has a badge', (tester) async {
    final home = fixture('home_full');
    final membership = home['membership'] as Json;
    await start(tester, (server) {
      server.serve(homePath, {
        ...home,
        'membership': {...membership, 'badge': 'Community Supporter'},
      });
    });
    await tester.scrollUntilVisible(find.text('Community Supporter'), 300);
  });

  for (final name in premiumScreens.keys) {
    testWidgets('"$name" fits an old, small phone', (tester) async {
      await open(
        tester,
        pathOf(name),
        serve: (server) => server.serveScreen(name),
      );
      await useSmallPhone(tester);
      expect(find.byType(ServerPage), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  }
}
