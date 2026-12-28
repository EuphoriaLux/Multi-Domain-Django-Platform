import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/autosave.dart';
import 'package:crush_app/src/screens/events_page.dart';
import 'package:crush_app/src/screens/photos_page.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';

typedef Fake = ({dynamic session, FakeServer server, MemoryStore store});

const profile = '$crushIdPath/profile/';

/// Opens the Crush ID tab, then taps [then] one after the other.
Future<Fake> openCrushId(
  WidgetTester tester, {
  List<String> then = const [],
  Locale locale = const Locale('en'),
  void Function(FakeServer server)? serve,
}) async {
  final fake = fakeSession(signedIn: true);
  serveEverything(fake.server);
  serve?.call(fake.server);
  await openApp(tester, fake, locale: locale);
  await tester.tap(find.text('Crush ID'));
  await tester.pumpAndSettle();
  for (final label in then) {
    await tapOn(tester, find.text(label));
  }
  return fake;
}

Future<void> tapOn(WidgetTester tester, Finder finder) async {
  if (finder.evaluate().isEmpty) {
    await tester.scrollUntilVisible(
      finder,
      300,
      scrollable: find.byType(Scrollable).last,
    );
  }
  await tester.ensureVisible(finder.first);
  await tester.pumpAndSettle();
  await tester.tap(finder.first);
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 400));
}

Future<void> waitForSaving(WidgetTester tester) async {
  await tester.pump(const Duration(seconds: 1));
  await tester.pumpAndSettle();
}

List<Json> saved(FakeServer server, String section) => [
  for (final request in server.requests)
    if (request.url.path == '$profile$section/')
      jsonDecode(request.body) as Json,
];

class FakePicker extends ImagePickerPlatform {
  FakePicker(this.pick);

  final Future<XFile?> Function(ImageSource source) pick;

  @override
  Future<XFile?> getImageFromSource({
    required ImageSource source,
    ImagePickerOptions options = const ImagePickerOptions(),
  }) => pick(source);
}

void main() {
  testWidgets('Crush ID says where the member stands and what comes next', (
    tester,
  ) async {
    await openCrushId(tester);
    expect(find.text('Verified and approved'), findsOneWidget);
    expect(find.text('Phone number confirmed'), findsOneWidget);
    expect(find.text('Confirm your identity'), findsOneWidget);

    await tester.tap(find.text('Browse events').first);
    await tester.pumpAndSettle();
    // The events of the app, not the page.
    expect(find.byType(EventsPage), findsOneWidget);
  });

  testWidgets('the steps to Connect have one button and open the app', (
    tester,
  ) async {
    await openCrushId(tester, then: ['View my photos']);
    await tester.pumpAndSettle();
    expect(find.byType(PhotosPage), findsOneWidget);
    expect(find.text('In review'), findsOneWidget);
  });

  testWidgets('a member without Connect sees the steps in its tab', (
    tester,
  ) async {
    final fake = fakeSession(signedIn: true);
    serveEverything(fake.server);
    fake.server.serve('$connectPath/', {
      'code': 'open_page',
      'path': '/en/id/#unlock-connect',
      'message': '',
    }, status: 409);
    await openApp(tester, fake);
    await tester.tap(find.text('Connect'));
    await tester.pumpAndSettle();
    expect(find.text('Unlock Crush Connect'), findsOneWidget);

    // The last step is done.
    fake.server.serve('$connectPath/', fixture('connect'));
    await tester.tap(find.text('Home'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Connect'));
    await tester.pumpAndSettle();
    expect(find.text('Unlock Crush Connect'), findsNothing);
    expect(find.text('Someone chose you'), findsOneWidget);
  });

  testWidgets('a member waiting to be verified goes straight to the photos', (
    tester,
  ) async {
    await openCrushId(
      tester,
      then: ['My profile'],
      serve: (server) => server
        ..serve('$crushIdPath/', {
          ...fixture('crush_id'),
          'verified': false,
          'editable': 'photos',
        })
        ..serve(profile, {
          ...fixture('profile'),
          'identity': null,
          'contact': null,
          'privacy': null,
        }),
    );
    await tester.pumpAndSettle();
    expect(find.byType(PhotosPage), findsOneWidget);
  });

  group('photos', () {
    final before = ImagePickerPlatform.instance;
    tearDown(() => ImagePickerPlatform.instance = before);

    Future<Fake> openPhotos(WidgetTester tester) => openCrushId(
      tester,
      then: ['My profile', 'Photos'],
      serve: (server) => server
        ..serve('$crushIdPath/photos/2/', {
          'slot': 2,
          'photo': null,
          'review': null,
        }),
    );

    testWidgets('a photo goes up as a file and the page shows the answer', (
      tester,
    ) async {
      final sources = <ImageSource>[];
      ImagePickerPlatform.instance = FakePicker((source) async {
        sources.add(source);
        return XFile.fromData(
          Uint8List.fromList([1, 2, 3]),
          name: 'me.jpg',
          path: 'me.jpg',
        );
      });
      final fake = await openPhotos(tester);
      await tapOn(tester, find.text('Add a photo'));
      await tapOn(tester, find.text('Take a photo'));
      await tester.pumpAndSettle();

      expect(sources, [ImageSource.camera]);
      final upload = fake.server.last('$crushIdPath/photos/2/');
      expect(upload.method, 'POST');
      expect(
        upload.headers['content-type'],
        startsWith('multipart/form-data; boundary='),
      );
      expect(upload.headers['X-CSRFToken'], 'csrf-1');
      expect(upload.headers['Referer'], 'https://test.crush.lu/');
      expect(
        latin1.decode(upload.bodyBytes),
        contains('name="photo"; filename='),
      );
      expect(fake.server.requests.last.url.path, profile);
    });

    testWidgets('a photo of a linked account', (tester) async {
      final fake = await openPhotos(tester);
      fake.server
        ..serve('$crushIdPath/photos/linked/', {
          'photos': [
            {
              'accountId': 7,
              'name': 'Microsoft',
              'url': 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==',
            },
          ],
        })
        ..serve('$crushIdPath/photos/2/import/', {
          'slot': 2,
          'photo': null,
          'review': null,
        });
      await tapOn(tester, find.text('Add a photo'));
      await tapOn(tester, find.text('Photo from Microsoft'));
      final sent = fake.server.last('$crushIdPath/photos/2/import/');
      expect(jsonDecode(sent.body), {'accountId': 7});
      expect(fake.server.requests.last.url.path, profile);
    });

    testWidgets('crush.lu says why it refuses a photo', (tester) async {
      ImagePickerPlatform.instance = FakePicker(
        (_) async => XFile.fromData(Uint8List(3), name: 'a.jpg', path: 'a.jpg'),
      );
      final fake = await openPhotos(tester);
      fake.server.serve('$crushIdPath/photos/2/', {
        'code': 'photo_refused',
        'message': 'You have changed this photo too often today.',
      }, status: 409);
      await tapOn(tester, find.text('Add a photo'));
      await tapOn(tester, find.text('Choose from your photos'));
      await tester.pump();
      expect(
        find.text('You have changed this photo too often today.'),
        findsOneWidget,
      );
    });

    testWidgets('without the camera the app says what to do', (tester) async {
      ImagePickerPlatform.instance = FakePicker(
        (_) async => throw PlatformException(code: 'camera_access_denied'),
      );
      await openPhotos(tester);
      await tapOn(tester, find.text('Add a photo'));
      await tapOn(tester, find.text('Take a photo'));
      expect(find.textContaining('may not use the camera'), findsOneWidget);
    });

    testWidgets('removing asks first', (tester) async {
      final fake = await openPhotos(tester);
      fake.server.serve('$crushIdPath/photos/1/remove/', {
        'slot': 1,
        'photo': null,
        'review': null,
      });
      bool isRemoved() => fake.server.requests.any(
        (r) => r.url.path == '$crushIdPath/photos/1/remove/',
      );
      await tapOn(tester, find.text('Remove photo'));
      await tapOn(tester, find.text('Cancel'));
      expect(isRemoved(), isFalse);
      await tapOn(tester, find.text('Remove photo'));
      await tapOn(tester, find.widgetWithText(TextButton, 'Remove photo').last);
      await tester.pumpAndSettle();
      expect(isRemoved(), isTrue);
    });
  });

  group('event identity', () {
    final choices = (fixture('profile')['identity'] as Json)['choices'] as Json;
    List<Json> options(String kind) => [
      for (final group in choices[kind] as List)
        ...((group as Json)['options'] as List).cast<Json>(),
    ];
    final identity = fixture('profile')['identity'] as Json;

    Future<Fake> openIdentity(WidgetTester tester) => openCrushId(
      tester,
      then: ['My profile', 'Your Event Identity'],
      serve: (server) =>
          server.serve('${profile}event_identity/', {'ok': true}),
    );

    testWidgets('changes are saved together, and no more than allowed', (
      tester,
    ) async {
      final fake = await openIdentity(tester);
      expect(find.text('Changes are saved automatically.'), findsOneWidget);
      final chosen = (identity['qualities'] as List).toSet();
      final others = options('qualities')
          .where((option) => !chosen.contains(option['value']))
          .take(6 - chosen.length)
          .toList();
      for (final option in others) {
        await tapOn(
          tester,
          find.widgetWithText(FilterChip, option['label'] as String),
        );
      }
      expect(find.text('5/5'), findsOneWidget);
      await waitForSaving(tester);
      expect(find.text('Saved'), findsOneWidget);
      final last = saved(fake.server, 'event_identity').last;
      expect(last.keys, ['qualities']);
      expect(last['qualities'], [
        ...chosen,
        for (final option in others.take(5 - chosen.length)) option['value'],
      ]);
    });

    testWidgets('an interest that goes takes its conversation starter along', (
      tester,
    ) async {
      final fake = await openIdentity(tester);
      final starter = (identity['askMeAbout'] as List).single;
      final label =
          options('interests')
                  .firstWhere((option) => option['value'] == starter)['label']
              as String;
      await tapOn(tester, find.widgetWithText(FilterChip, label));
      await waitForSaving(tester);
      expect(saved(fake.server, 'event_identity'), [
        {
          'interests': [...identity['interests'] as List]..remove(starter),
          'askMeAbout': <Object>[],
        },
      ]);
    });

    testWidgets('leaving the page saves the last change', (tester) async {
      final fake = await openIdentity(tester);
      final label = options('qualities').last['label'] as String;
      await tapOn(tester, find.widgetWithText(FilterChip, label));
      expect(saved(fake.server, 'event_identity'), isEmpty);
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(saved(fake.server, 'event_identity'), hasLength(1));
    });
  });

  group('saving', () {
    test('what did not arrive goes along with the next change', () async {
      final sent = <Json>[];
      Object? failure = const OfflineException();
      final autosave = Autosave((changes) async {
        sent.add({...changes});
        if (failure case final Exception error) throw error;
      });
      autosave.change({'a': 1, 'b': 1});
      await autosave.flush();
      expect(autosave.error, isA<OfflineException>());

      failure = null;
      autosave.change({'b': 2});
      await autosave.flush();
      expect(autosave.error, isNull);
      expect(sent, [
        {'a': 1, 'b': 1},
        {'a': 1, 'b': 2},
      ]);
      await autosave.flush();
      expect(sent, hasLength(2));
    });

    testWidgets('without a network the page says so and tries again', (
      tester,
    ) async {
      final fake = await openCrushId(
        tester,
        then: ['Privacy and visibility'],
        serve: (server) => server.serve('${profile}privacy/', {'ok': true}),
      );
      await tester.pumpAndSettle();
      fake.server.offline = true;
      await tester.tap(find.text('Show my full name'));
      await waitForSaving(tester);
      expect(find.text('Not saved yet: no connection.'), findsOneWidget);
      fake.server.offline = false;
      await tester.tap(find.text('Try again'));
      await tester.pumpAndSettle();
      expect(find.text('Saved'), findsOneWidget);
      final before =
          (fixture('profile')['privacy'] as Json)['fullName'] as bool;
      expect(saved(fake.server, 'privacy'), [
        {'fullName': !before},
      ]);
    });

    testWidgets('a refusal shows the reason of crush.lu', (tester) async {
      await openCrushId(
        tester,
        then: ['Privacy and visibility'],
        serve: (server) => server.serve('${profile}privacy/', {
          'code': 'invalid',
          'message': 'Not like this.',
        }, status: 409),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('Show my exact age'));
      await waitForSaving(tester);
      expect(find.text('Not like this.'), findsOneWidget);
    });
  });

  testWidgets('the region can change, the locked details cannot', (
    tester,
  ) async {
    final fake = await openCrushId(
      tester,
      then: ['My profile', 'Contact & location', 'Your region'],
      serve: (server) => server.serve('${profile}contact/', {'ok': true}),
    );
    await tapOn(tester, find.text('Mersch'));
    await waitForSaving(tester);
    expect(saved(fake.server, 'contact'), [
      {'region': 'canton-mersch'},
    ]);
    expect(find.text('Mersch'), findsOneWidget);
    expect(find.byIcon(Icons.lock_outline), findsNWidgets(3));
  });

  for (final language in ['en', 'de', 'fr']) {
    testWidgets('everything fits on a small phone with large text: $language', (
      tester,
    ) async {
      for (final section in [
        '',
        'profile/',
        'profile/?section=photos',
        'profile/?section=event_identity',
        'profile/?section=contact',
        'privacy/',
      ]) {
        final fake = fakeSession(signedIn: true);
        serveEverything(fake.server);
        await openApp(tester, fake, locale: Locale(language));
        await tester.binding.handlePushRoute(
          'https://test.crush.lu/$language/id/$section',
        );
        await tester.pumpAndSettle();
        tester.view.physicalSize = const Size(320, 568);
        tester.view.devicePixelRatio = 1;
        tester.platformDispatcher.textScaleFactorTestValue = 1.4;
        addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
        await tester.pumpAndSettle();
        final list = find.byType(Scrollable).last;
        for (var i = 0; i < 12; i++) {
          await tester.drag(list, const Offset(0, -400), warnIfMissed: false);
          await tester.pump();
        }
        expect(tester.takeException(), isNull, reason: '/id/$section');
        await tester.pumpWidget(const SizedBox());
      }
    });
  }
}
