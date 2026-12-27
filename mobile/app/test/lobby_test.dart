import 'dart:convert';
import 'dart:io';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/connect_widgets.dart';
import 'package:crush_app/src/screens/lobby_page.dart';
import 'package:crush_app/src/theme.dart';
import 'package:crush_app/src/web_page.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

import 'fakes.dart';

typedef Fake = ({dynamic session, FakeServer server, MemoryStore store});

const lobbyPath = '/api/app/v1/events/1/lobby/';

/// An evening as the server's own tests recorded it on a member's phone: at
/// every step the hints, the answer to what the member did, and the lobby.
final Map<String, Json> evening = {
  for (final step in jsonDecode(
    File('test/fixtures/lobby.json').readAsStringSync(),
  ) as List)
    (step as Json)['name'] as String: step,
};

Json lobbyAt(String name) => evening[name]!['lobby'] as Json;

void main() {
  late FakePages pages;

  setUp(() => WebViewPlatform.instance = pages = FakePages());

  Future<Fake> openLobby(
    WidgetTester tester,
    Json lobby, {
    Locale locale = const Locale('en'),
  }) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    fake.server.serve(lobbyPath, lobby);
    await openApp(tester, fake, locale: locale);
    tester
        .state<NavigatorState>(find.byType(Navigator).first)
        .push(MaterialPageRoute<void>(builder: (_) => const LobbyPage(1)));
    await tester.pumpAndSettle();
    return fake;
  }

  /// Plays one step: the hints arrive, and the phone asks for the lobby.
  Future<void> play(WidgetTester tester, Fake fake, String name) async {
    fake.server.serve(lobbyPath, lobbyAt(name));
    for (final hint in (evening[name]!['messages'] as List).cast<Json>()) {
      fake.server.sockets.last.receive(hint);
    }
    await tester.pumpAndSettle();
  }

  /// Taps the photo at [index] of the grid and says yes.
  Future<void> choose(
    WidgetTester tester,
    Fake fake,
    String name,
    int index, {
    String action = 'signal',
    String yes = 'Spend a signal',
  }) async {
    final person = (lobbyAt(name)['people'] as List)[index] as Json;
    await tester.tap(find.byKey(ValueKey(person['handle'] as String)));
    await tester.pumpAndSettle();
    fake.server
      ..serve('$lobbyPath$action/', evening[name]!['answer'] as Json)
      ..serve(lobbyPath, lobbyAt(name));
    await tester.tap(find.text(yes));
    await tester.pumpAndSettle();
    expect(jsonDecode(fake.server.last('$lobbyPath$action/').body), {
      'handle': person['handle'],
    });
  }

  int indexOf(String step, bool Function(Json) isTrue) =>
      (lobbyAt(step)['people'] as List).cast<Json>().indexWhere(isTrue);

  int newlyChosen(String step, String before) {
    final open = {
      for (final person in (lobbyAt(before)['people'] as List).cast<Json>())
        if (person['chosen'] == false) person['handle'],
    };
    return indexOf(
      step,
      (person) => person['chosen'] == true && open.contains(person['handle']),
    );
  }

  testWidgets('a whole evening, from the first guest to the last', (
    tester,
  ) async {
    final fake = await openLobby(tester, lobbyAt('open'));

    expect(
      '${fake.server.sockets.single.address}',
      'wss://test.crush.lu${lobbyAt('open')['socketPath']}',
    );
    expect(find.text('Lobby Test Event'), findsOneWidget);
    expect(find.text('Ends in 1:29:59'), findsOneWidget);
    await tester.pump(const Duration(seconds: 2));
    expect(find.text('Ends in 1:29:57'), findsOneWidget);
    expect(find.bySemanticsLabel('Signals remaining: 3 / 3'), findsOneWidget);
    expect(find.byType(MemberPhotoView), findsNWidgets(3));
    expect(find.textContaining('to meet you'), findsNothing);
    // Someone the member has met before.
    expect(find.text("You've already met"), findsOneWidget);

    await play(tester, fake, 'someone arrives');
    expect(find.text('Someone new arrived.'), findsOneWidget);
    expect(find.byType(MemberPhotoView), findsNWidgets(4));

    await play(tester, fake, 'someone is interested');
    expect(find.text('1 person wants to meet you'), findsOneWidget);

    await choose(
      tester,
      fake,
      'signal',
      newlyChosen('signal', 'someone is interested'),
    );
    expect(find.textContaining('Signal sent.'), findsOneWidget);
    expect(find.bySemanticsLabel('Signals remaining: 2 / 3'), findsOneWidget);
    expect(find.text('Sent · waiting for mutual interest'), findsOneWidget);
    expect(find.text('GO SAY HELLO'), findsNothing);

    await play(tester, fake, 'both');
    expect(
      find.text('You and Paul would like to meet. Say hello now.'),
      findsOneWidget,
    );
    expect(find.text('GO SAY HELLO'), findsOneWidget);
    await tester.tap(find.byTooltip('Close'));
    await tester.pumpAndSettle();
    expect(find.textContaining('Say hello now'), findsNothing);

    await tester.scrollUntilVisible(
      find.textContaining('Only checked-in'),
      200,
      scrollable: find.byType(Scrollable).last,
    );
    await choose(
      tester,
      fake,
      'signal back',
      newlyChosen('signal back', 'both'),
    );
    await tester.drag(find.byType(CustomScrollView), const Offset(0, 2000));
    await tester.pumpAndSettle();
    expect(
      find.text('You and Marie would like to meet. Say hello now.'),
      findsOneWidget,
    );
    expect(find.textContaining('to meet you'), findsNothing);

    // The event ends while the lobby is open.
    fake.server.serve(lobbyPath, lobbyAt('recap'));
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('The live lobby has ended.'), findsOneWidget);
    expect(fake.server.sockets.single.isClosed, isTrue);
    await tester.tap(find.text('Open the recap'));
    await tester.pumpAndSettle();
    expect(find.text('Who did you meet?'), findsOneWidget);
    expect(find.text('46 h 59 min left to confirm'), findsOneWidget);
    expect(find.text('Paul'), findsOneWidget);

    await choose(
      tester,
      fake,
      'met',
      newlyChosen('met', 'recap'),
      action: 'confirm',
      yes: 'Yes, we met',
    );
    expect(find.textContaining('Confirmed. They only'), findsOneWidget);

    await tester.pump(const Duration(seconds: 15));
    fake.server.serve(lobbyPath, lobbyAt('someone says so'));
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(
      find.text('1 person from the event believes you met.'),
      findsOneWidget,
    );

    await choose(
      tester,
      fake,
      'both met',
      newlyChosen('both met', 'someone says so'),
      action: 'confirm',
      yes: 'Yes, we met',
    );
    expect(find.text("Paul was added to People I've Met."), findsOneWidget);

    fake.server.serve(lobbyPath, lobbyAt('closed'));
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('The recap window has closed.'), findsOneWidget);
    expect(find.byType(MemberPhotoView), findsNothing);
    fake.server.serve('/api/app/v1/auth/web-session/', {
      'url': 'https://test.crush.lu/one-time/',
    });
    await tester.tap(find.text("See People I've Met"));
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    expect(find.byType(WebPage), findsOneWidget);
    expect(
      jsonDecode(fake.server.last('/api/app/v1/auth/web-session/').body),
      containsPair('next', '/en/crush-connect/people-ive-met/'),
    );
    expect(pages.opened, hasLength(1));
  });

  testWidgets('taps that cost nothing', (tester) async {
    final lobby = lobbyAt('both');
    final fake = await openLobby(tester, {...lobby, 'signalsLeft': 0});
    final said = {
      indexOf('both', (p) => p['met'] == true):
          'You have already met this person.',
      indexOf('both', (p) => p['mutual'] == true):
          'You already sent this person a signal.',
      indexOf('both', (p) => p['chosen'] == false && p['met'] == false):
          'You have used all three signals for this event.',
    };
    for (final MapEntry(key: index, value: text) in said.entries) {
      final person = (lobby['people'] as List)[index] as Json;
      final tile = find.byKey(ValueKey(person['handle'] as String));
      await tester.ensureVisible(tile);
      await tester.tap(tile);
      await tester.pumpAndSettle();
      expect(find.text(text), findsOneWidget);
    }
    expect(
      fake.server.requests.where((request) => request.method == 'POST'),
      isEmpty,
    );
  });

  testWidgets('without the live connection it asks every 15 seconds', (
    tester,
  ) async {
    final fake = await openLobby(tester, lobbyAt('open'));
    fake.server.sockets.last.drop();
    fake.server.serve(lobbyPath, lobbyAt('both'));
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    // Both the signal and the answer came while nobody was listening.
    expect(find.textContaining('You and Paul would like'), findsOneWidget);

    fake.server.offline = true;
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('Reconnecting…'), findsOneWidget);
    expect(find.text('GO SAY HELLO'), findsOneWidget);
    fake.server.offline = false;
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('Reconnecting…'), findsNothing);
  });

  testWidgets('nothing stays on the screen once access is withdrawn', (
    tester,
  ) async {
    for (final status in [403, 404]) {
      final fake = await openLobby(tester, lobbyAt('both'));
      final person = (lobbyAt('both')['people'] as List).firstWhere(
        (p) => (p as Json)['chosen'] == false && p['met'] == false,
      ) as Json;
      final tile = find.byKey(ValueKey(person['handle'] as String));
      await tester.ensureVisible(tile);
      await tester.tap(tile);
      await tester.pumpAndSettle();
      expect(find.text('Spend a signal on them?'), findsOneWidget);

      fake.server.serve(lobbyPath, {'code': 'not_found'}, status: status);
      await tester.pump(const Duration(seconds: 15));
      await tester.pumpAndSettle();

      expect(find.text('Spend a signal on them?'), findsNothing);
      expect(find.byType(MemberPhotoView), findsNothing);
      expect(find.text('Paul'), findsNothing);
      expect(fake.server.sockets.last.isClosed, isTrue);
      await tester.pumpWidget(const SizedBox());
    }
  });

  testWidgets('someone who has just left', (tester) async {
    final fake = await openLobby(tester, lobbyAt('someone is interested'));
    final index = newlyChosen('signal', 'someone is interested');
    final person = (lobbyAt('signal')['people'] as List)[index] as Json;
    await tester.tap(find.byKey(ValueKey(person['handle'] as String)));
    await tester.pumpAndSettle();
    fake.server.serve('${lobbyPath}signal/', {
      'code': 'unknown_participant',
    }, status: 404);
    await tester.tap(find.text('Spend a signal'));
    await tester.pumpAndSettle();
    expect(find.byType(LobbyPage), findsOneWidget);
    expect(find.textContaining('Signal sent'), findsNothing);
    expect(find.bySemanticsLabel('Signals remaining: 3 / 3'), findsOneWidget);
    expect(find.byType(SnackBar), findsNothing);

    // Refused for another reason: the member hears of it.
    await tester.tap(find.byKey(ValueKey(person['handle'] as String)));
    await tester.pumpAndSettle();
    fake.server.serve('${lobbyPath}signal/', {'code': 'csrf'}, status: 403);
    await tester.tap(find.text('Spend a signal'));
    await tester.pumpAndSettle();
    expect(find.byType(SnackBar), findsOneWidget);
  });

  testWidgets('report a photo, report or block a name', (tester) async {
    final fake = await openLobby(tester, lobbyAt('both'));
    fake.server
      ..serve('/api/app/v1/report-reasons/', fixture('report_reasons'))
      ..serve('${lobbyPath}report/', {'result': 'reported'})
      ..serve('${lobbyPath}block/', {'result': 'blocked'});
    final reason = ((fixture('report_reasons')['items'] as List).first as Json);
    final paul = (lobbyAt('both')['mutuals'] as List).single as Json;

    Future<void> send() async {
      await tester.tap(find.text(reason['label'] as String));
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('Submit report'));
      await tester.tap(find.text('Submit report'));
      await tester.pumpAndSettle();
    }

    // Blocking would show the name: only offered once it is known.
    final person = (lobbyAt('both')['people'] as List).firstWhere(
      (p) => (p as Json)['chosen'] == false && p['met'] == false,
    ) as Json;
    final tile = find.byKey(ValueKey(person['handle'] as String));
    await tester.ensureVisible(tile);
    await tester.tap(tile);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Report this photo'));
    await tester.pumpAndSettle();
    expect(find.text('Also block them'), findsNothing);
    await send();
    expect(jsonDecode(fake.server.last('${lobbyPath}report/').body), {
      'handle': person['handle'],
      'reason': reason['value'],
      'details': '',
      'alsoBlock': false,
    });

    await tester.drag(find.byType(CustomScrollView), const Offset(0, 2000));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byTooltip('Safety options'));
    await tester.tap(find.byTooltip('Safety options'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Block this member'));
    await tester.pumpAndSettle();
    fake.server.serve(lobbyPath, lobbyAt('open'));
    await tester.tap(find.text('Yes, block'));
    await tester.pumpAndSettle();
    expect(jsonDecode(fake.server.last('${lobbyPath}block/').body), {
      'handle': paul['handle'],
    });
    expect(find.text('GO SAY HELLO'), findsNothing);
  });

  testWidgets('something has to be done first', (tester) async {
    final fake = await openLobby(tester, {
      'kind': 'locked',
      'title': 'Mixer',
      'card': {
        'title': 'Profile photo review',
        'text': 'A coach requested an updated photo.',
        'button': 'Update photo',
        'path':
            '/en/id/profile/?section=photos&next=%2Fen%2Fevents%2F1%2Flobby%2F',
      },
    });
    expect(find.text('Profile photo review'), findsOneWidget);
    expect(fake.server.sockets, isEmpty);
    await tester.tap(find.text('Update photo'));
    await tester.pumpAndSettle();
    expect(find.text('Profile photo review'), findsNothing);
    fake.server.serve(lobbyPath, lobbyAt('open'));
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('Lobby Test Event'), findsOneWidget);
  });

  testWidgets('the coach of the event only watches', (tester) async {
    final fake = await openLobby(tester, {
      ...lobbyAt('both'),
      'preview': true,
      'socketPath': null,
      'mutuals': <Json>[],
    });
    expect(find.text('Coach preview'), findsOneWidget);
    expect(find.text('Your signals for tonight'), findsNothing);
    expect(fake.server.sockets, isEmpty);
    final person = (lobbyAt('both')['people'] as List).first as Json;
    await tester.tap(find.byKey(ValueKey(person['handle'] as String)));
    await tester.pumpAndSettle();
    expect(find.text('Spend a signal on them?'), findsNothing);
  });

  testWidgets('dark during the event, then in the colours of the phone', (
    tester,
  ) async {
    CrushColors colours() =>
        Theme.of(tester.element(find.byType(CustomScrollView)))
            .extension<CrushColors>()!;
    await openLobby(tester, lobbyAt('open'));
    expect(colours(), CrushColors.lobby);
    await tester.pumpWidget(const SizedBox());
    await openLobby(tester, lobbyAt('recap'));
    expect(colours(), CrushColors.light);
  });

  testWidgets('nothing is cut off on a small phone with large text', (
    tester,
  ) async {
    tester.view
      ..physicalSize = const Size(320, 568)
      ..devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    tester.platformDispatcher.textScaleFactorTestValue = 2;
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    for (final language in ['de', 'fr']) {
      for (final name in evening.keys) {
        await openLobby(tester, lobbyAt(name), locale: Locale(language));
        await tester.dragFrom(const Offset(160, 400), const Offset(0, -3000));
        await tester.pumpAndSettle();
        await tester.pumpWidget(const SizedBox());
      }
    }
  });
}
