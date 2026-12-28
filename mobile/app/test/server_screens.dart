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
final screens = {
  ...connectScreens,
  ...accountScreens,
  ...premiumScreens,
  ...joiningScreens,
  ...extraScreens,
  ...journeyScreens,
};

String pathOf(String name) => screens[name]!['path'] as String;
String addressOf(String name) =>
    Uri.parse(ServerView.addressFor(pathOf(name))).path;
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
