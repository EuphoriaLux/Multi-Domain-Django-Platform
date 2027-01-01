import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/own_photos.dart';
import 'package:crush_app/src/server_view.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';
import 'profile_test.dart' show FakePicker;
import 'server_screens.dart';

/// Joining: from the welcome to being verified.
void main() {
  /// The sections of the profile, which share one address.
  void serveProfile(FakeServer server, {List<Json> answers = const []}) {
    const sections = ['basics', 'identity', 'photos', 'review'];
    var next = 0;
    server.answers[addressOf('basics')] = (request) {
      if (request.method == 'POST') return FakeServer.json(answers[next++]);
      final section = int.parse(request.url.queryParameters['section']!);
      return FakeServer.json(screenOf(sections[section - 1]));
    };
  }

  Json goTo(String path) => {
    'message': null,
    'path': path,
    'back': false,
    'screen': null,
  };

  testWidgets('the start page leads to the step that is missing', (
    tester,
  ) async {
    final home = fixture('home');
    await start(tester, (server) {
      server
        ..serve('/api/app/v1/home/', {
          ...home,
          'member': {
            ...home['member'] as Json,
            'verificationStatus': 'incomplete',
          },
        })
        ..serve('/api/app/v1/screens/onboarding/', {
          'path': pathOf('welcome'),
          'message': null,
        })
        ..serveScreen('welcome');
    });
    await tester.scrollUntilVisible(
      find.widgetWithText(FilledButton, 'Finish your profile'),
      300,
      scrollable: find.byType(Scrollable).last,
    );
    await tap(tester, find.widgetWithText(FilledButton, 'Finish your profile'));
    expect(find.text('Hi Nora,\nwelcome to Crush.lu.'), findsOneWidget);
    // Back leads to the start page, not to the address that only led on.
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.byType(ServerView), findsNothing);
  });

  testWidgets('the welcome keeps what brings the member here', (tester) async {
    final fake = await open(
      tester,
      pathOf('welcome'),
      serve: (server) =>
          server.serveScreen('welcome', answers: [answerOf('welcome', 0)]),
    );
    final shown = fake.server.timesShown(addressOf('welcome'));
    await tap(tester, find.text('I want to meet people at real events'));
    expect(fake.server.lastSentTo(addressOf('welcome')), {'intent': 'events'});
    expect(fake.server.timesShown(addressOf('welcome')), shown + 1);
  });

  group('the phone number', () {
    testWidgets('gets a code, and a wrong one can be typed again', (
      tester,
    ) async {
      final fake = await open(
        tester,
        pathOf('phone'),
        serve: (server) => server
          ..serveScreen(
            'phone',
            answers: [
              answerOf('phone', 0),
              answerOf('phone', 1),
              goTo(pathOf('coachIntro')),
            ],
          )
          ..serveScreen('coachIntro'),
      );
      await tester.enterText(find.byType(TextFormField), '+352 621 123 456');
      await tap(tester, find.text('Get my code on WhatsApp'));
      expect(fake.server.lastSentTo(addressOf('phone')), {
        'phone_number': '+352 621 123 456',
      });
      expect(find.text('Verify Your Phone'), findsOneWidget);

      await tap(tester, find.text('Verify Code'));
      expect(find.text('Code is required'), findsOneWidget);

      // Leaving to read WhatsApp must not discard the current form.
      await leaveAndReturn(tester);
      expect(find.text('Code is required'), findsOneWidget);

      await tester.enterText(find.byType(TextFormField), '123456');
      await tap(tester, find.text('Verify Code'));
      expect(fake.server.lastSentTo(addressOf('phone')), {
        'phone_number': '+352621123456',
        'code': '123456',
      });
      expect(find.text('Meet the Coaches'), findsOneWidget);
      expect(find.text('Ben'), findsOneWidget);
    });

    Future<FakeServer> changeNumberThenOpenLuxID(WidgetTester tester) async {
      final browser = fakeBrowser(tester);
      final fake = await open(
        tester,
        pathOf('phone'),
        serve: (server) => server
          ..serve('/api/app/v1/auth/web-session/', {
            'url': 'https://test.crush.lu/one-time',
          })
          ..serveScreen(
            'phone',
            answers: [
              answerOf('phone', 0),
              {'screen': screenOf('phone')},
            ],
          ),
      );
      await tester.enterText(find.byType(TextFormField), '+352 621 123 456');
      await tap(tester, find.text('Get my code on WhatsApp'));
      await tap(tester, find.text('Change phone number'));
      await tester.enterText(find.byType(TextFormField), '+352 621 654 321');
      await tap(tester, find.text('Verify with LuxID').last);
      expect(browser, ['https://test.crush.lu/one-time']);
      final sent = fake.server.lastSentTo('/api/app/v1/auth/web-session/');
      final link = Uri.parse(sent['next'] as String);
      expect(link.path, '/accounts/luxid/login/');
      expect(link.queryParameters['process'], 'connect');
      expect(link.queryParameters['next'], pathOf('phone'));
      return fake.server;
    }

    testWidgets('cancelling LuxID keeps the new number over a pending code', (
      tester,
    ) async {
      final server = await changeNumberThenOpenLuxID(tester);
      final phone = addressOf('phone');
      server.serve(phone, answerOf('phone', 0)['screen'] as Json);
      final shown = server.timesShown(phone);
      await leaveAndReturn(tester);
      expect(server.timesShown(phone), shown + 1);
      expect(find.text('+352 621 654 321'), findsOneWidget);
      expect(find.text('Get my code on WhatsApp'), findsOneWidget);
      expect(find.text('Verify Code'), findsNothing);
    });

    testWidgets('a LuxID return replaces the previous WhatsApp answer', (
      tester,
    ) async {
      final server = await changeNumberThenOpenLuxID(tester);
      server.serve(
        addressOf('phone'),
        screenWith([text('Your phone number is verified.')]),
      );
      await leaveAndReturn(tester);
      expect(find.text('Your phone number is verified.'), findsOneWidget);
      expect(find.text('Get my code on WhatsApp'), findsNothing);
    });

    testWidgets('gets an SMS in the browser', (tester) async {
      final browser = fakeBrowser(tester);
      final fake = await open(
        tester,
        pathOf('phone'),
        serve: (server) => server
          ..serve('/api/app/v1/auth/web-session/', {
            'url': 'https://test.crush.lu/one-time',
          })
          ..serveScreen('phone'),
      );
      expect(find.byIcon(Icons.open_in_new), findsOneWidget);
      await tap(tester, find.text('Get the code by SMS'));
      expect(browser, ['https://test.crush.lu/one-time']);
      expect(fake.server.lastSentTo('/api/app/v1/auth/web-session/'), {
        'next': pathOf('phone'),
      });

      // Confirmed there: the screen knows when the member is back.
      final shown = fake.server.timesShown(addressOf('phone'));
      await leaveAndReturn(tester);
      expect(fake.server.timesShown(addressOf('phone')), shown + 1);
    });
  });

  group('the profile', () {
    final before = ImagePickerPlatform.instance;
    tearDown(() => ImagePickerPlatform.instance = before);

    testWidgets('goes from section to section', (tester) async {
      final fake = await open(
        tester,
        pathOf('basics'),
        serve: (server) =>
            serveProfile(server, answers: [goTo(pathOf('identity'))]),
      );
      expect(find.text('Section 1 of 4 — Basic Info'), findsOneWidget);
      await tap(tester, find.text('🧑 Non-binary'));
      await tap(tester, find.widgetWithText(FilledButton, 'Continue'));
      expect(
        fake.server.lastSentTo(addressOf('basics')),
        allOf(
          containsPair('section', 1),
          containsPair('gender', 'NB'),
          containsPair('event_languages', ['en', 'fr']),
        ),
      );
      expect(find.text('Section 2 of 4 — Event Identity'), findsOneWidget);

      await tap(tester, find.text('Back'));
      expect(find.text('Section 1 of 4 — Basic Info'), findsOneWidget);
    });

    testWidgets('asks for a birthday with the calendar', (tester) async {
      Json question(String value) => {
        'name': 'born',
        'kind': 'date',
        'label': 'Date of Birth',
        'value': value,
        'error': null,
        'first': '1927-01-01',
        'last': '2008-12-28',
      };
      final path = addressOf('welcome');
      final fake = await open(
        tester,
        pathOf('welcome'),
        serve: (server) => server.answers[path] = (request) => FakeServer.json(
          request.method == 'POST'
              ? goTo('/en/dashboard/')
              : screenWith([
                  {
                    'kind': 'form',
                    'error': null,
                    'sections': [
                      {
                        'title': '',
                        'text': '',
                        'fields': [question('')],
                      },
                    ],
                    'submit': {
                      'button': 'Send',
                      'send': path,
                      'data': <String, Object>{},
                    },
                  },
                ]),
        ),
      );
      await tap(tester, find.text('Date of Birth'));
      // Years first: nobody wants to turn 300 pages of a calendar.
      await tap(tester, find.text('2003'));
      await tap(tester, find.text('14'));
      await tap(tester, find.text('OK'));
      expect(find.textContaining('14, 2003'), findsOneWidget);
      await tap(tester, find.text('Send'));
      expect(
        fake.server.lastSentTo(path)['born'],
        matches(RegExp(r'^2003-\d\d-14$')),
      );
    });

    testWidgets('lets only chosen interests start a conversation', (
      tester,
    ) async {
      final fake = await open(
        tester,
        pathOf('identity'),
        serve: (server) =>
            serveProfile(server, answers: [goTo(pathOf('photos'))]),
      );
      const hint = 'Select some interests above first.';
      expect(find.text(hint), findsOneWidget);

      final interests =
          (screenOf('identity')['blocks'] as List).cast<Json>().firstWhere(
                (block) => block['kind'] == 'form',
              )['sections']
              as List;
      final options = ((interests[1] as Json)['fields'] as List)
          .cast<Json>()
          .first;
      final [first as Json, second as Json, ...] = options['options'] as List;
      await tap(tester, find.text(first['group'] as String));
      Finder chip(Json option) =>
          find.widgetWithText(FilterChip, option['label'] as String);
      await tap(tester, chip(first));
      await tap(tester, chip(second));
      expect(find.text(hint), findsNothing);
      expect(chip(first), findsNWidgets(2));

      await tap(tester, chip(first).last);
      await tap(tester, chip(second).last);
      // No longer an interest, so nothing to talk about either.
      await tap(tester, chip(second).first);
      expect(chip(second), findsOneWidget);
      await tap(tester, find.widgetWithText(FilledButton, 'Continue'));
      expect(
        fake.server.lastSentTo(addressOf('identity')),
        allOf(
          containsPair('interests_new', [first['value']]),
          containsPair('ask_me_about', [first['value']]),
        ),
      );
      expect(find.byType(OwnPhotos), findsOneWidget);
    });

    testWidgets('takes a photo and keeps the other answers', (tester) async {
      ImagePickerPlatform.instance = FakePicker(
        (_) async => XFile.fromData(
          Uint8List.fromList([1, 2, 3]),
          name: 'me.jpg',
          path: 'me.jpg',
        ),
      );
      final fake = await open(
        tester,
        pathOf('photos'),
        serve: (server) {
          serveProfile(server, answers: [goTo(pathOf('review'))]);
          server.serve('$crushIdPath/photos/2/', {
            'slot': 2,
            'photo': null,
            'review': null,
          });
        },
      );
      await tap(tester, find.text('Show my full name'));
      final shown = fake.server.timesShown(addressOf('photos'));
      await tap(tester, find.text('Add a photo').first);
      await tap(tester, find.text('Take a photo'));
      expect(fake.server.sentTo('$crushIdPath/photos/2/'), hasLength(1));
      expect(fake.server.timesShown(addressOf('photos')), greaterThan(shown));

      await tap(tester, find.widgetWithText(FilledButton, 'Continue'));
      expect(
        fake.server.lastSentTo(addressOf('photos')),
        containsPair('show_full_name', true),
      );
      expect(find.text('Section 4 of 4 — Review'), findsOneWidget);
    });

    testWidgets('is sent off after a last look', (tester) async {
      final fake = await open(
        tester,
        pathOf('review'),
        serve: (server) {
          serveProfile(server, answers: [goTo(pathOf('verify'))]);
          server.serveScreen('verify');
        },
      );
      await tap(tester, find.text('Edit').first);
      expect(find.byType(OwnPhotos), findsOneWidget);
      // "Edit" changed the section in place.
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(find.byType(ServerView), findsNothing);

      openCrushPath(
        tester.state<NavigatorState>(find.byType(Navigator)),
        pathOf('review'),
      );
      await tester.pumpAndSettle();
      await tap(tester, find.text('Submit Profile'));
      expect(fake.server.lastSentTo(addressOf('review')), {'section': 4});
      expect(
        find.text('Your profile is ready. A coach will call you.'),
        findsOneWidget,
      );
    });
  });

  testWidgets('a note to the coach is folded away until it is wanted', (
    tester,
  ) async {
    await open(
      tester,
      pathOf('coach'),
      serve: (server) => server.serveScreen('coach'),
    );
    expect(find.text('Send Note'), findsNothing);
    await tap(tester, find.text('Send a note to your coach'));
    expect(find.text('Send Note'), findsOneWidget);
  });

  for (final name in joiningScreens.keys) {
    testWidgets('$name fits on a small phone', (tester) async {
      await open(
        tester,
        pathOf(name),
        serve: (server) {
          if (pathOf(name).startsWith(pathOf('basics').split('?').first)) {
            serveProfile(server);
          } else {
            server.serveScreen(name);
          }
        },
      );
      await useSmallPhone(tester);
      expect(tester.takeException(), isNull);
      expect(find.byType(ServerView), findsOneWidget);
    });
  }
}
