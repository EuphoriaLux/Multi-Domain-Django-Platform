import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/models.dart';
import 'package:crush_app/src/pkce.dart';
import 'package:crush_app/src/session.dart';
import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fakes.dart';

const exchange = '/api/app/v1/auth/exchange/';

void main() {
  test('the challenge is the S256 hash of a long random verifier', () {
    final pkce = Pkce.generate();
    expect(pkce.verifier, matches(RegExp(r'^[A-Za-z0-9_-]{64}$')));
    expect(pkce.challenge, matches(RegExp(r'^[A-Za-z0-9_-]{43}$')));
    expect(
      base64Url.decode('${pkce.challenge}='),
      sha256.convert(ascii.encode(pkce.verifier)).bytes,
    );
    expect(Pkce.generate().verifier, isNot(pkce.verifier));
  });

  test('signing in swaps the code and its proof for a session', () async {
    late Uri opened;
    final fake = fakeSession(
      openSignIn: (url, scheme, {fresh = false}) async {
        opened = url;
        expect(scheme, 'crushlustaging');
        return 'crushlustaging://auth?code=one-time';
      },
    );
    fake.server.serve(exchange, {'member': {}}, cookies: signedInCookies);
    await fake.session.start();
    expect(fake.session.phase, SessionPhase.signedOut);

    await fake.session.signIn();

    expect(fake.session.phase, SessionPhase.signedIn);
    expect(opened.path, '/api/mobile/android/auth/handoff/');
    expect(opened.queryParameters['redirect_uri'], 'crushlustaging://auth');
    final sent = jsonDecode(fake.server.last(exchange).body) as Json;
    expect(sent['code'], 'one-time');
    expect(
      opened.queryParameters['code_challenge'],
      base64UrlEncode(
        sha256.convert(ascii.encode(sent['codeVerifier'] as String)).bytes,
      ).replaceAll('=', ''),
    );

    // The next start is signed in without asking.
    final again = fakeSession()..store.values.addAll(fake.store.values);
    await again.session.start();
    expect(again.session.phase, SessionPhase.signedIn);
  });

  test('a refused code leaves the member signed out', () async {
    final fake = fakeSession(
      openSignIn: (_, _, {fresh = false}) async =>
          'crushlustaging://auth?code=spent',
    );
    fake.server.serve(exchange, {'error': 'refused'}, status: 400);
    await fake.session.start();
    await expectLater(fake.session.signIn(), throwsA(isA<ApiException>()));
    expect(fake.session.phase, SessionPhase.signedOut);
  });

  test(
    'requests carry the session, the app token and the csrf token',
    () async {
      final fake = fakeSession(signedIn: true);
      fake.server.serve('/api/app/v1/auth/web-session/', {
        'url': 'https://test.crush.lu/x/',
      });
      await fake.session.start();
      fake.session.api.language = 'fr';
      await fake.session.signedInPage('/fr/id/');

      final headers = fake.server.last('/api/app/v1/auth/web-session/').headers;
      expect(headers['Cookie'], contains('sessionid=session-1'));
      expect(headers['X-CSRFToken'], 'csrf-1');
      expect(headers['Referer'], 'https://test.crush.lu/');
      expect(headers['Accept-Language'], 'fr');
      expect(headers['User-Agent'], 'CrushLUAndroid/2.0.0');
      expect(headers['X-Crush-Client'], 'android-app');
    },
  );

  test('signing out works offline and removes tickets and cookies', () async {
    var cleared = false;
    final fake = fakeSession(
      signedIn: true,
      clearPages: () async => cleared = true,
    );
    await fake.session.start();
    fake.store.values['saved:x'] = '{}';
    fake.server.offline = true;

    await fake.session.signOut();

    expect(fake.session.phase, SessionPhase.signedOut);
    expect(fake.store.values, isEmpty);
    expect(cleared, isTrue);
  });

  test('after signing out the browser starts fresh once', () async {
    final asked = <bool>[];
    final fake = fakeSession(
      signedIn: true,
      openSignIn: (_, _, {fresh = false}) async {
        asked.add(fresh);
        return 'crushlustaging://auth?code=c';
      },
    );
    fake.server.serve(exchange, {'member': {}}, cookies: signedInCookies);
    await fake.session.start();
    await fake.session.signOut();
    await fake.session.signIn();
    await fake.session.signIn();
    expect(asked, [true, false]);
  });

  test('an ended session leads back to the sign-in screen', () async {
    final fake = fakeSession(signedIn: true);
    fake.server.serve('/api/app/v1/home/', {'code': 'signed_out'}, status: 401);
    await fake.session.start();
    await expectLater(
      fake.session.api.load('/api/app/v1/home/', Home.fromJson),
      throwsA(isA<ApiException>()),
    );
    await pumpEventQueue();
    expect(fake.session.phase, SessionPhase.signedOut);
  });

  test('a kept ticket opens without a network', () async {
    final fake = fakeSession(signedIn: true);
    final bookings = Bookings.fromJson(fixture('bookings'));
    final path = ticketPath(bookings.upcoming.single.event.id);
    fake.server.serve(path, fixture('ticket'));
    await fake.session.start();
    await fake.session.keepTickets(bookings.upcoming);

    fake.server.offline = true;
    final ticket = await fake.session.api.load(path, Ticket.fromJson);
    expect(ticket.saved, isTrue);
    expect(ticket.value.checkinUrl, contains('/api/events/checkin/'));
  });

  test('an outage counts as offline, a wrong page as an error', () async {
    final fake = fakeSession(signedIn: true);
    fake.server.serve('/down/', {}, status: 503);
    await fake.session.start();
    expect(fake.session.api.get('/down/'), throwsA(isA<OfflineException>()));
    expect(fake.session.api.get('/none/'), throwsA(isA<ApiException>()));
  });

  test('an old version asks for the update', () async {
    final fake = fakeSession(signedIn: true);
    fake.server.serve('/api/app/v1/config/', {'minSupportedVersion': '2.0.1'});
    await fake.session.start();
    expect(fake.session.phase, SessionPhase.updateRequired);
  });

  test('versions compare by number', () {
    expect(isOlderVersion('2.0.0', '2.0.1'), isTrue);
    expect(isOlderVersion('2.9.0', '2.10'), isTrue);
    expect(isOlderVersion('2.0.0-staging', '2.0.0'), isFalse);
    expect(isOlderVersion('3', '2.9.9'), isFalse);
    expect(isOlderVersion('2.0.0', 'soon'), isFalse);
  });
}
