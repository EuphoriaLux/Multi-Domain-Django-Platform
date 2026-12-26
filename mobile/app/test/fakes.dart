import 'dart:convert';
import 'dart:io';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/app.dart';
import 'package:crush_app/src/config.dart';
import 'package:crush_app/src/push.dart';
import 'package:crush_app/src/session.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:package_info_plus/package_info_plus.dart';

class MemoryStore implements KeyValueStore {
  final values = <String, String>{};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async => values[key] = value;

  @override
  Future<void> delete(String key) async => values.remove(key);

  @override
  Future<void> clear() async => values.clear();
}

/// Real server answers; `test_member_app_api.py` keeps them honest.
Json fixture(String name) =>
    jsonDecode(File('test/fixtures/$name.json').readAsStringSync()) as Json;

/// crush.lu for tests: answers by path and remembers what was asked.
class FakeServer {
  final requests = <http.Request>[];
  final answers = <String, http.Response Function(http.Request)>{};
  bool offline = false;

  late final client = MockClient((request) async {
    if (offline) throw http.ClientException('no network');
    requests.add(request);
    final answer = answers[request.url.path];
    return answer == null
        ? json({'code': 'not_found'}, status: 404)
        : answer(request);
  });

  void serve(String path, Json body, {int status = 200, String? cookies}) =>
      answers[path] = (_) => json(body, status: status, cookies: cookies);

  static http.Response json(Json body, {int status = 200, String? cookies}) =>
      http.Response.bytes(
        utf8.encode(jsonEncode(body)),
        status,
        headers: {'content-type': 'application/json', 'set-cookie': ?cookies},
      );

  http.Request last(String path) =>
      requests.lastWhere((request) => request.url.path == path);
}

const signedInCookies =
    'csrftoken=csrf-1; expires=Sat, 25 Dec 2027 10:00:00 GMT; Max-Age=31449600; '
    'Path=/; SameSite=Lax; Secure,'
    'sessionid=session-1; expires=Fri, 26 Mar 2027 10:00:00 GMT; HttpOnly; '
    'Max-Age=7776000; Path=/; SameSite=Lax; Secure';

({Session session, FakeServer server, MemoryStore store}) fakeSession({
  bool signedIn = false,
  OpenSignIn? openSignIn,
  Future<void> Function()? clearPages,
  String platform = 'android',
  bool withPush = false,
  MemoryStore? store,
}) {
  final server = FakeServer()
    ..serve('/api/app/v1/config/', {'minSupportedVersion': '0.0.0'});
  store ??= MemoryStore();
  if (signedIn) {
    store.values['session'] = jsonEncode({
      'sessionid': 'session-1',
      'csrftoken': 'csrf-1',
    });
  }
  final api = CrushApi(
    origin: 'https://test.crush.lu',
    platform: platform,
    userAgent: 'CrushLUAndroid/2.0.0',
    store: store,
    client: server.client,
  );
  final package = PackageInfo(
    appName: 'Crush (Staging)',
    packageName: 'lu.crush.app.staging',
    version: '2.0.0',
    buildNumber: '7',
  );
  final session = Session(
    environment: CrushEnvironment.staging,
    appVersion: '2.0.0',
    api: api,
    openSignIn:
        openSignIn ??
        (_, _, {fresh = false}) async => throw StateError('no browser here'),
    clearPages: clearPages,
    push: withPush ? Push(api, store, package) : null,
  );
  return (session: session, server: server, store: store);
}

const connectPath = '/api/app/v1/connect';
const crushIdPath = '/api/app/v1/id';
final chatPath = '$connectPath/chats/${fixture('connect_chat')['id']}';

void serveEverything(FakeServer server) {
  final event = fixture('event');
  server
    ..serve('/api/app/v1/home/', fixture('home'))
    ..serve('/api/app/v1/events/', fixture('events'))
    ..serve('/api/app/v1/bookings/', fixture('bookings'))
    ..serve('/api/app/v1/events/${event['id']}/', event)
    ..serve('/api/app/v1/events/${event['id']}/ticket/', fixture('ticket'))
    ..serve('/api/app/v1/report-reasons/', fixture('report_reasons'))
    ..serve('$crushIdPath/', fixture('crush_id'))
    ..serve('$crushIdPath/profile/', fixture('profile'))
    ..serve('$connectPath/', fixture('connect'))
    ..serve('$connectPath/week/', fixture('connect_week'))
    ..serve('$connectPath/review/', fixture('connect_review'))
    ..serve('$connectPath/requests/', fixture('connect_requests'))
    ..serve('$connectPath/chats/', fixture('connect_chats'))
    ..serve('$chatPath/', fixture('connect_chat'))
    ..serve('$chatPath/messages/', {
      ...fixture('connect_messages'),
      'messages': <Json>[],
    })
    ..serve('$chatPath/read/', {'ok': true});
}

Future<void> openApp(
  WidgetTester tester,
  ({dynamic session, FakeServer server, MemoryStore store}) fake, {
  Locale locale = const Locale('en'),
}) async {
  tester.view.physicalSize = const Size(1170, 2532);
  tester.view.devicePixelRatio = 3;
  tester.platformDispatcher.localesTestValue = [locale];
  addTearDown(tester.view.reset);
  addTearDown(tester.platformDispatcher.clearLocalesTestValue);
  await tester.pumpWidget(CrushApp(session: fake.session));
  await tester.pumpAndSettle();
}
