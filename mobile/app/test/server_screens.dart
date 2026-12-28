import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/server_view.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';

/// Real screens; `test_member_app_screens*.py` keep them honest.
final connectScreens = fixture('screens').cast<String, Json>();
final accountScreens = fixture('account').cast<String, Json>();
final premiumScreens = fixture('premium').cast<String, Json>();
final joiningScreens = fixture('joining').cast<String, Json>();
final extraScreens = fixture('extras').cast<String, Json>();
final journeyScreens = fixture('journey').cast<String, Json>();
final coachScreens = _together([
  for (final name in [
    'coach',
    'coach_desk',
    'coach_checks',
    'coach_events',
    'coach_door',
    'coach_guests',
    'coach_stage',
    'coach_quiz',
    'coach_host',
    'coach_rehearsal',
    'coach_matches',
    'coach_whatsapp',
    'coach_journeys',
    'coach_picks',
    'coach_playground',
  ])
    fixture(name).cast<String, Json>(),
]);
final screens = _together([
  connectScreens,
  accountScreens,
  premiumScreens,
  joiningScreens,
  extraScreens,
  journeyScreens,
  coachScreens,
]);

Map<String, Json> _together(List<Map<String, Json>> parts) {
  final all = <String, Json>{};
  for (final MapEntry(key: name, value: screen) in parts.expand(
    (part) => part.entries,
  )) {
    if (all.containsKey(name)) throw StateError('Two screens are "$name".');
    all[name] = screen;
  }
  return all;
}

String pathOf(String name) => screens[name]!['path'] as String;
String addressOf(String name) =>
    Uri.parse(ServerView.addressFor(pathOf(name))).path;
Json screenOf(String name) => screens[name]!['screen'] as Json;
Json answerOf(String name, int index) =>
    (screens[name]!['answers'] as List)[index] as Json;

/// The blocks of one [kind] in [part] of a screen, however deep they are.
List<Json> blocksOf(Object? part, String kind) => [
  if (part case {'kind': final found} when found == kind) part as Json,
  ...switch (part) {
    final Json json => json.values.expand((value) => blocksOf(value, kind)),
    final List<Object?> list => list.expand((value) => blocksOf(value, kind)),
    _ => const <Json>[],
  },
];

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

extension ServerScreens on FakeServer {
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

/// Opens the page at [path] above the tabs.
Future<Fake> open(
  WidgetTester tester,
  String path, {
  required void Function(FakeServer server) serve,
}) async {
  final fake = await start(tester, serve);
  openCrushPath(tester.state<NavigatorState>(find.byType(Navigator)), path);
  await tester.pumpAndSettle();
  return fake;
}

/// The app as it opens, signed in.
Future<Fake> start(
  WidgetTester tester,
  void Function(FakeServer server) serve,
) async {
  final fake = fakeSession(signedIn: true);
  serveEverything(fake.server);
  fake.server.serve(arrangedPath, {
    'code': 'open_page',
    'path': pathOf('match'),
  }, status: 409);
  serve(fake.server);
  await openApp(tester, fake);
  return fake;
}

Future<void> tap(WidgetTester tester, Finder finder) async {
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.tap(finder);
  await tester.pumpAndSettle();
}
