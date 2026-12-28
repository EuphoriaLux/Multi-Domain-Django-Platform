import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/session.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;

import 'fakes.dart';
import 'server_screens.dart';

/// A coach on the test server plays a member, and goes back.
void main() {
  const switching = '/api/app/v1/screens/coach/playground/switch/';
  const goingBack = '/api/app/v1/screens/playground/back-to-coach/';
  final takenOver = {
    'message': null,
    'path': null,
    'back': false,
    'otherMember': true,
  };
  final practice = {
    ...fixture('home'),
    'member': {...fixture('home')['member'] as Json, 'displayName': 'Practice'},
    'cards': [
      {
        'key': 'practice',
        'title': 'Practice member of Ana',
        'text': 'nothing here is real',
        'tone': 'warning',
        'actions': [
          {'button': 'Back to coach', 'send': goingBack},
        ],
      },
    ],
  };

  testWidgets('becomes the practice member, and the coach again', (
    tester,
  ) async {
    final fake = await open(
      tester,
      pathOf('playground'),
      serve: (server) => server.serveScreen('playground'),
    );
    fake.store.values['copy of a page'] = 'The coach saw this.';
    fake.server.answers[switching] = (_) {
      fake.server.serve('/api/app/v1/home/', practice);
      return FakeServer.json(
        takenOver,
        cookies: 'sessionid=session-2; Path=/; HttpOnly; Secure',
      );
    };
    await tap(tester, find.text('Switch to my practice member'));

    expect(find.text('Coach playground'), findsNothing);
    expect(find.text('Practice member of Ana'), findsOneWidget);
    expect(fake.store.values, isNot(contains('copy of a page')));
    expect(fake.store.values['session'], contains('session-2'));
    final asked = fake.server.last('/api/app/v1/home/');
    expect(asked.headers['Cookie'], contains('session-2'));

    fake.server.answers[goingBack] = (_) {
      fake.server.serve('/api/app/v1/home/', fixture('home'));
      return FakeServer.json(takenOver);
    };
    await tap(tester, find.text('Back to coach'));
    expect(find.text('Practice member of Ana'), findsNothing);
    expect(fake.session.takeovers, 2);
    expect(fake.session.phase, SessionPhase.signedIn);
  });

  testWidgets('ends the session when the coach must sign in again', (
    tester,
  ) async {
    final signIn = {
      'kind': 'buttons',
      'actions': [
        {
          'button': 'Sign in with crush.lu',
          'send': switching,
          'data': <String, String>{},
        },
      ],
    };
    final fake = await open(
      tester,
      pathOf('playground'),
      serve: (server) => server
        ..serve(addressOf('playground'), screenWith([signIn]))
        ..serve(switching, {
          'message': null,
          'path': null,
          'back': false,
          'signedOut': true,
        }),
    );
    await tap(tester, find.text('Sign in with crush.lu'));
    expect(fake.session.phase, SessionPhase.signedOut);
    expect(fake.store.values, isNot(contains('session')));
  });
}
