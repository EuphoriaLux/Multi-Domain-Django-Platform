import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/connect_widgets.dart';
import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/match_page.dart';
import 'package:crush_app/src/screens/server_page.dart';
import 'package:crush_app/src/server_view.dart';
import 'package:crush_app/src/web_page.dart';
import 'package:crush_app/src/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

import 'fakes.dart';

/// Real screens; `test_member_app_screens.py` keeps them honest.
final screens = fixture('screens').cast<String, Json>();

String pathOf(String name) => screens[name]!['path'] as String;
String addressOf(String name) => ServerView.addressFor(pathOf(name));
Json screenOf(String name) => screens[name]!['screen'] as Json;
Json answerOf(String name, int index) =>
    (screens[name]!['answers'] as List)[index] as Json;

/// A screen with nothing but [blocks].
Json screenWith(List<Json> blocks, {int? refresh}) => {
  'title': 'A screen',
  'blocks': blocks,
  'refresh': refresh,
};

Json text(String words) => {'kind': 'text', 'text': words};

/// The chat of the two whose match a coach arranges.
final arranged = screens['match']!['chat'] as Json;
final arrangedPath = '/api/app/v1/matches/${arranged['id']}/';

typedef Fake = ({dynamic session, FakeServer server, MemoryStore store});

extension on FakeServer {
  /// The screen [name], and what the server says to each answer in turn.
  void serveScreen(String name, {List<Json> answers = const []}) {
    var next = 0;
    this.answers[addressOf(name)] = (request) {
      if (request.method == 'GET') return FakeServer.json(screenOf(name));
      final answer = answers[next++];
      return FakeServer.json(
        answer,
        status: answer.containsKey('code') ? 409 : 200,
      );
    };
  }

  Iterable<http.Request> sentTo(String address) => requests.where(
    (request) => request.url.path == address && request.method == 'POST',
  );

  int timesShown(String address) => requests
      .where((request) => request.url.path == address)
      .where((request) => request.method == 'GET')
      .length;

  Json lastSentTo(String address) =>
      jsonDecode(sentTo(address).last.body) as Json;
}

Future<Fake> open(
  WidgetTester tester,
  String path, {
  required void Function(FakeServer server) serve,
}) async {
  final fake = fakeSession(signedIn: true);
  serveEverything(fake.server);
  fake.server.serve(arrangedPath, {
    'code': 'open_page',
    'path': pathOf('match'),
  }, status: 409);
  serve(fake.server);
  await openApp(tester, fake);
  openCrushPath(tester.state<NavigatorState>(find.byType(Navigator)), path);
  await tester.pumpAndSettle();
  return fake;
}

Future<void> tap(WidgetTester tester, Finder finder) async {
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.tap(finder);
  await tester.pumpAndSettle();
}

void main() {
  for (final name in screens.keys) {
    testWidgets('$name fits on a small phone', (tester) async {
      await open(
        tester,
        pathOf(name),
        serve: (server) => server.serveScreen(name),
      );
      expect(find.byType(ServerPage), findsOneWidget);
      expect(find.byType(Notice), findsNothing);
      for (final fold in find.byType(ExpansionTile).evaluate().toList()) {
        await tap(tester, find.byWidget(fold.widget));
      }
      await useSmallPhone(tester);
    });
  }

  group('a form', () {
    testWidgets('shows what is wrong, keeps the rest, and goes on', (
      tester,
    ) async {
      final step = addressOf('step');
      final fake = await open(
        tester,
        pathOf('step'),
        serve: (server) => server
          ..serveScreen(
            'step',
            answers: [answerOf('step', 0), answerOf('step', 1)],
          )
          ..serve(
            ServerView.addressFor(answerOf('step', 1)['path'] as String),
            screenWith([text('The next step')]),
          ),
      );
      await tap(tester, find.text('⚖️ Mix of both'));
      await tap(tester, find.text('Patient'));
      await tap(tester, find.text('Continue'));
      expect(fake.server.lastSentTo(step), containsPair('qualities', ['1']));
      expect(
        fake.server.lastSentTo(step),
        containsPair('lifestyle_energy', 'mix'),
      );
      expect(find.text('Please check the marked answers.'), findsOneWidget);
      expect(find.byType(FilterChip).hitTestable(), findsWidgets);
      expect(fake.server.timesShown(step), 1, reason: 'it would lose answers');

      await tap(tester, find.text('Continue'));
      expect(find.text('The next step'), findsOneWidget);
      await tester.pageBack();
      await tester.pumpAndSettle();
      expect(find.byType(ServerPage), findsNothing);
    });

    testWidgets('asks before answers are lost', (tester) async {
      final before = screenOf('step')['blocks'] as List;
      final back = before.cast<Json>().firstWhere(
        (block) => block['kind'] == 'buttons',
      );
      final previous =
          ((back['actions'] as List).single as Json)['path'] as String;
      await open(
        tester,
        pathOf('step'),
        serve: (server) => server
          ..serveScreen('step')
          ..serve(
            ServerView.addressFor(previous),
            screenWith([text('The step before')]),
          ),
      );
      await tap(tester, find.text('⚖️ Mix of both'));
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(find.text('Leave without saving?'), findsOneWidget);
      await tester.tap(find.text('Cancel'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<ChoiceChip>(
              find.ancestor(
                of: find.text('⚖️ Mix of both'),
                matching: find.byType(ChoiceChip),
              ),
            )
            .selected,
        isTrue,
      );

      await tap(tester, find.text('Back'));
      await tester.tap(find.text('Leave'));
      await tester.pumpAndSettle();
      expect(find.text('The step before'), findsOneWidget);
      // It took the place of the step.
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(find.byType(ServerPage), findsNothing);
    });

    testWidgets('in a fold, and back to the list after it', (tester) async {
      final people = addressOf('people');
      final fake = await open(
        tester,
        pathOf('people'),
        serve: (server) => server
          ..serveScreen('people')
          ..serveScreen('person', answers: [answerOf('person', 0)]),
      );
      await tap(tester, find.text('Marc'));
      expect(find.text('Reason'), findsNothing);
      await tap(tester, find.text('Hide or remove this person'));
      await tap(tester, find.byType(DropdownButtonFormField<String>));
      await tester.tap(find.text('Privacy concern').last);
      await tester.pumpAndSettle();
      final shown = fake.server.timesShown(people);
      await tap(tester, find.text('Hide person and request review'));
      expect(fake.server.lastSentTo(addressOf('person')), {
        'reason': 'privacy',
        'details': '',
      });
      expect(find.textContaining('is now hidden'), findsOneWidget);
      expect(find.text("People I've Met"), findsOneWidget);
      expect(fake.server.timesShown(people), greaterThan(shown));
    });
  });

  group('matches shown live', () {
    testWidgets('begin with the code and follow the coach', (tester) async {
      final live = addressOf('live');
      final fake = await open(
        tester,
        pathOf('liveCode'),
        serve: (server) => server.serveScreen(
          'liveCode',
          answers: [answerOf('liveCode', 0), answerOf('liveCode', 1)],
        ),
      );
      await tester.enterText(find.byType(TextFormField), '1234');
      await tap(tester, find.text('Join'));
      expect(fake.server.lastSentTo(live), {'code': '1234'});
      expect(find.textContaining("doesn't match"), findsOneWidget);
      expect(find.text('1234'), findsOneWidget);

      fake.server.answers[live] = (request) => FakeServer.json(
        request.method == 'GET' ? screenOf('live') : answerOf('liveCode', 1),
      );
      await tap(tester, find.text('Join'));
      expect(find.byType(TextFormField), findsNothing);
      final shown = fake.server.timesShown(live);
      await tester.pump(const Duration(seconds: 3));
      await tester.pump();
      expect(fake.server.timesShown(live), shown + 1);

      // Without a network it keeps trying.
      fake.server.offline = true;
      await tester.pump(const Duration(seconds: 3));
      await tester.pump();
      fake.server.offline = false;
      fake.server.serve(live, screenWith([text('The next match')], refresh: 3));
      await tester.pump(const Duration(seconds: 3));
      await tester.pumpAndSettle();
      expect(find.text('The next match'), findsOneWidget);
    });

    testWidgets('ask for nothing while nobody looks', (tester) async {
      final live = addressOf('live');
      final fake = await open(
        tester,
        pathOf('live'),
        serve: (server) => server.serveScreen('live'),
      );
      for (final state in [
        AppLifecycleState.inactive,
        AppLifecycleState.hidden,
      ]) {
        tester.binding.handleAppLifecycleStateChanged(state);
      }
      final shown = fake.server.timesShown(live);
      await tester.pump(const Duration(seconds: 10));
      expect(fake.server.timesShown(live), shown);
      for (final state in [
        AppLifecycleState.inactive,
        AppLifecycleState.resumed,
      ]) {
        tester.binding.handleAppLifecycleStateChanged(state);
      }
      await tester.pump();
      expect(fake.server.timesShown(live), shown + 1);
      await tester.pump(const Duration(seconds: 3));
      await tester.pump();
      expect(fake.server.timesShown(live), shown + 2);

      await tester.pageBack();
      await tester.pumpAndSettle();
      await tester.pump(const Duration(seconds: 10));
      expect(fake.server.timesShown(live), shown + 2);
    });
  });

  group('a match that a coach arranges', () {
    testWidgets('waits for the consent of both', (tester) async {
      final fake = await open(
        tester,
        pathOf('match'),
        serve: (server) =>
            server.serveScreen('match', answers: [answerOf('match', 0)]),
      );
      expect(find.text('Consent Required'), findsOneWidget);
      await tap(tester, find.textContaining('Also share my email'));
      await tap(tester, find.text('Give Consent'));
      expect(fake.server.lastSentTo(addressOf('match')), {
        'consent': true,
        'agree': false,
        'share_email': true,
        'share_phone': false,
      });
      expect(find.text('Consent Required'), findsOneWidget);
    });

    testWidgets('has a chat already, without contact details', (tester) async {
      final fake = await open(
        tester,
        pathOf('match'),
        serve: (server) {
          server.serveScreen('match');
          final refuse = server.answers[arrangedPath]!;
          server.answers[arrangedPath] = (request) =>
              request.url.queryParameters['chat'] == '1'
              ? FakeServer.json(arranged)
              : refuse(request);
        },
      );
      await tap(tester, find.widgetWithText(LinkTile, 'Messages'));
      expect(find.byType(MatchPage), findsOneWidget);
      expect(find.text('Tim'), findsOneWidget);
      expect(find.text('Contact details'), findsNothing);
      await tester.tap(find.byType(MemberAvatar).first);
      await tester.pumpAndSettle();
      expect(find.text('Tim'), findsOneWidget);
      expect(fake.server.last(arrangedPath).url.queryParameters, {'chat': '1'});
    });
  });

  group('the Connect tab', () {
    Json refusal(String path) => {'code': 'open_page', 'path': path};

    testWidgets('shows a visitor the first look until they may join', (
      tester,
    ) async {
      final fake = fakeSession(signedIn: true);
      serveEverything(fake.server);
      fake.server
        ..serve('$connectPath/', refusal(pathOf('firstLook')), status: 409)
        ..serveScreen(
          'firstLook',
          answers: [
            {'message': 'You are on the list.'},
          ],
        );
      await openApp(tester, fake);
      await tester.tap(find.text('Connect'));
      await tester.pumpAndSettle();
      expect(find.byType(ServerView), findsOneWidget);
      await tap(tester, find.text('Join the Waitlist'));
      expect(find.text('You are on the list.'), findsOneWidget);

      // Next time the server sends them on.
      fake.server
        ..serve('$connectPath/', fixture('connect'))
        ..serve(addressOf('firstLook'), {'path': '/en/crush-connect/home/'});
      await leaveAndReturn(tester);
      expect(find.byType(ServerView), findsNothing);
      expect(find.widgetWithText(Tab, 'Today'), findsOneWidget);
    });

    testWidgets('shows the page while the server has no screen for it', (
      tester,
    ) async {
      final pages = FakePages();
      WebViewPlatform.instance = pages;
      final fake = fakeSession(signedIn: true);
      serveEverything(fake.server);
      fake.server
        ..serve('$connectPath/', refusal(pathOf('firstLook')), status: 409)
        ..serve('/api/app/v1/auth/web-session/', {
          'url': 'https://test.crush.lu/one-time/',
        });
      await openApp(tester, fake);
      await tester.tap(find.text('Connect'));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      await tester.pump();
      expect(find.byType(CrushWebView), findsOneWidget);
      expect(pages.opened, hasLength(1));
    });
  });

  testWidgets('what this version does not know is left out', (tester) async {
    await open(
      tester,
      '/en/new/',
      serve: (server) => server.serve(
        '/api/app/v1/screens/new/',
        screenWith([
          text('Known'),
          {'kind': 'hologram', 'text': 'Unknown'},
        ]),
      ),
    );
    expect(find.text('Known'), findsOneWidget);
    expect(find.text('Unknown'), findsNothing);
  });

  testWidgets('a screen that is not for this member is not a page either', (
    tester,
  ) async {
    await open(
      tester,
      '/en/crush-connect/people-ive-met/9/',
      serve: (server) => server.serve(
        '/api/app/v1/screens/crush-connect/people-ive-met/9/',
        {'code': 'not_found'},
        status: 404,
      ),
    );
    expect(find.byType(WebPage), findsNothing);
    expect(find.byType(ErrorNotice), findsOneWidget);
  });
}
