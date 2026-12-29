import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/crash_reports.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

const crash = '/api/app/v1/crash/';

void main() {
  late FakeServer server;
  late CrashReports reports;

  setUp(() {
    final fake = fakeSession();
    server = fake.server..serve(crash, {'ok': true});
    reports = CrashReports(
      fake.session.api,
      version: '2.0.0+7',
      system: 'Android 16',
    );
  });

  List<Json> sent() => [
    for (final request in server.requests)
      if (request.url.path == crash) jsonDecode(request.body) as Json,
  ];

  test('a report names the mistake and the place', () async {
    await reports.report(
      StateError('No element'),
      StackTrace.fromString('#0 List.first'),
    );
    expect(sent(), [
      {
        'error': 'StateError',
        'message': 'Bad state: No element',
        'stack': '#0 List.first',
        'version': '2.0.0+7',
        'system': 'Android 16',
      },
    ]);
  });

  test('it leaves out what a member may have written', () async {
    for (final error in [
      const FormatException('No number', 'my secret'),
      ArgumentError.value('my secret', 'text'),
      PlatformException(code: 'no_camera', message: 'my secret'),
      FlutterError('Too wide\nmy secret'),
      Exception('my secret'),
    ]) {
      await reports.report(error, null);
    }
    expect(sent(), hasLength(5));
    expect('${sent()}', isNot(contains('my secret')));
    expect(sent().map((report) => report['message']), [
      null,
      null,
      'no_camera',
      'Too wide',
      null,
    ]);
  });

  test('a phone without network is no mistake', () async {
    for (final error in [
      const OfflineException(),
      const SocketException('no network'),
      TimeoutException('slow'),
    ]) {
      await reports.report(error, null);
    }
    server.offline = true;
    await reports.report(StateError('1'), null);
    expect(sent(), isEmpty);
  });

  test('the same mistake is told once, and only a few in all', () async {
    for (var i = 0; i < 3; i++) {
      await reports.report(StateError('1'), StackTrace.fromString('#0 here'));
    }
    expect(sent(), hasLength(1));
    for (var i = 0; i < 9; i++) {
      await reports.report(StateError('1'), StackTrace.fromString('#0 $i'));
    }
    expect(sent(), hasLength(5));
  });

  testWidgets('it hears of what nobody caught', (tester) async {
    final onFlutterError = FlutterError.onError;
    final dispatcher = PlatformDispatcher.instance;
    final onError = dispatcher.onError;
    final shown = <Object>[];
    FlutterError.onError = (details) => shown.add(details.exception);

    reports.listen();
    FlutterError.reportError(
      FlutterErrorDetails(exception: StateError('while drawing')),
    );
    FlutterError.reportError(
      FlutterErrorDetails(exception: StateError('a photo'), silent: true),
    );
    dispatcher.onError!(StateError('in the background'), StackTrace.empty);
    FlutterError.onError = onFlutterError;
    dispatcher.onError = onError;
    await tester.pumpAndSettle();

    expect(shown, hasLength(2));
    expect(sent().map((report) => report['message']), [
      'Bad state: while drawing',
      'Bad state: in the background',
    ]);
  });
}
