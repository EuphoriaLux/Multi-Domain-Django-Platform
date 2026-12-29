import 'dart:convert';
import 'dart:io';

import 'package:crush_app/src/api.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

/// With a real server: no widgets here, they would replace the network.
void main() {
  test('the connection carries the session, like a page of the site', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    final origin = 'http://127.0.0.1:${server.port}';
    final handshake = server.first.then((request) async {
      final headers = request.headers;
      final socket = await WebSocketTransformer.upgrade(request);
      return (path: request.uri.path, headers: headers, socket: socket);
    });
    final store = MemoryStore()
      ..values['session'] = jsonEncode({
        'sessionid': 'session-1',
        'csrftoken': 'csrf-1',
      });
    final api = CrushApi(
      origin: origin,
      platform: 'android',
      userAgent: 'CrushMember/2.0.0',
      store: store,
    );
    await api.restore();

    final phone = await api.connect('/ws/quiz/1/');
    final (:path, :headers, :socket) = await handshake;
    expect(path, '/ws/quiz/1/');
    expect(headers.value('cookie'), 'sessionid=session-1; csrftoken=csrf-1');
    expect(headers.value('origin'), origin);
    expect(headers['user-agent'], ['CrushMember/2.0.0']);

    socket.add('{"type":"quiz.state","data":{}}');
    phone.send({'action': 'table_answer'});
    expect(await socket.first, '{"action":"table_answer"}');
    final messages = phone.messages.toList();
    await socket.close();
    expect(await messages, [
      {'type': 'quiz.state', 'data': <String, dynamic>{}},
    ]);
  });
}
