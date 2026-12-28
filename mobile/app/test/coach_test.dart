import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/framing.dart';
import 'package:crush_app/src/links.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';
import 'profile_test.dart' show FakePicker;
import 'server_screens.dart';

/// The tools of the coaches.
void main() {
  Json homeOf({required bool isCoach, int badge = 0}) {
    final home = fixture('home');
    return {
      ...home,
      'member': {...home['member'] as Json, 'isCoach': isCoach},
      'coachBadge': badge,
    };
  }

  const saved = {'message': 'Saved', 'path': null, 'back': false};

  /// Where the button of the form on screen [name] sends the answers.
  String targetOf(String name) =>
      ((blocksOf(screenOf(name), 'form').first['submit'] as Json)['send'])
          as String;

  group('the first tab', () {
    Future<Fake> startAsCoach(WidgetTester tester) => start(
      tester,
      (server) => server
        ..serve('/api/app/v1/home/', homeOf(isCoach: true, badge: 3))
        ..serveScreen('dashboard'),
    );

    testWidgets('of a coach is their dashboard', (tester) async {
      await startAsCoach(tester);
      final bar = find.byType(NavigationBar);
      expect(
        find.descendant(of: bar, matching: find.text('Coach')),
        findsOneWidget,
      );
      expect(find.descendant(of: bar, matching: find.text('3')), findsOne);
      expect(find.text('Coach Dashboard'), findsOneWidget);

      await tap(tester, find.byTooltip('Home'));
      expect(find.text('Coach Dashboard'), findsNothing);
      await tap(tester, find.descendant(of: bar, matching: find.text('Coach')));
      expect(find.text('Coach Dashboard'), findsOneWidget);
      await useSmallPhone(tester);
    });

    testWidgets('is there at once the next time', (tester) async {
      final fake = await startAsCoach(tester);
      expect(fake.store.values, contains('setting:coach'));
      final session = fake.session;
      await session.signOut();
      await tester.pumpAndSettle();
      expect(fake.store.values, isNot(contains('setting:coach')));
    });

    testWidgets('of everyone else is Home', (tester) async {
      await start(
        tester,
        (server) =>
            server.serve('/api/app/v1/home/', homeOf(isCoach: false, badge: 0)),
      );
      final bar = find.byType(NavigationBar);
      expect(
        find.descendant(of: bar, matching: find.text('Coach')),
        findsNothing,
      );
    });
  });

  group('verifying a member', () {
    testWidgets('has steps that take each other\'s place', (tester) async {
      await open(
        tester,
        pathOf('checkPhotos'),
        serve: (server) {
          final address = addressOf('checkPhotos');
          server.answers[address] = (request) => FakeServer.json(
            screenOf(
              request.url.queryParameters['part'] == 'schedule'
                  ? 'schedule'
                  : 'checkPhotos',
            ),
          );
        },
      );
      expect(find.text('Review photos'), findsOneWidget);
      await tap(tester, find.text('2. Schedule'));
      expect(find.text('Schedule the verification call'), findsOneWidget);
      expect(find.text('Review photos'), findsNothing);
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      expect(find.text('Schedule the verification call'), findsNothing);
      expect(find.text('Review photos'), findsNothing);
    });

    testWidgets('asks why only for a photo that is not fine', (tester) async {
      const why = 'Why does this photo need replacing?';
      final target = targetOf('checkPhotos');
      final fake = await open(
        tester,
        pathOf('checkPhotos'),
        serve: (server) => server
          ..serveScreen('checkPhotos')
          ..serve(target, saved),
      );
      expect(find.text(why), findsNothing);
      await tap(tester, find.text('Approve photo').first);
      expect(find.text(why), findsNothing);
      await tap(tester, find.text('Flag photo').last);
      expect(find.text(why), findsOneWidget);
      await tap(tester, find.byType(DropdownButton<String>));
      await tap(tester, find.text('Blurry or low-quality photo').last);
      await tap(tester, find.text('Save & suggest call times'));
      final sent = fake.server.lastSentTo(target);
      expect(sent, containsPair('photo_1_decision', 'approved'));
      expect(sent, containsPair('photo_2_decision', 'needs_revision'));
      expect(sent, containsPair('photo_2_reason', 'blurry_photo'));
      expect(sent, contains('photo_2_key'));
    });

    testWidgets('suggests times for the call', (tester) async {
      final screen = screenOf('schedule');
      final questions =
          (blocksOf(screen, 'form').first['sections'] as List).first as Json;
      final first = (questions['fields'] as List).first as Json;
      final day = DateTime.parse(first['first'] as String);
      final suggested = '${day.year + 1}-01-04T18:30';
      first['last'] = '${day.year + 1}-02-01T12:00';
      first['options'] = [
        {'value': suggested, 'label': 'Mon 18:30'},
      ];
      final target = targetOf('schedule');
      final fake = await open(
        tester,
        pathOf('schedule'),
        serve: (server) => server
          ..serve(addressOf('schedule'), screen)
          ..serve(target, saved),
      );
      await tap(tester, find.text('Mon 18:30'));
      expect(find.byTooltip('Remove'), findsOneWidget);
      await tap(tester, find.byTooltip('Remove'));
      expect(find.byTooltip('Remove'), findsNothing);
      await tap(tester, find.text('Mon 18:30'));

      await tap(tester, find.text('Option 2 · Optional'));
      await tap(tester, find.text('OK'));
      await tap(tester, find.text('OK'));
      expect(find.byTooltip('Remove'), findsNWidgets(2));
      await tap(tester, find.text('Send invitation'));
      final sent = fake.server.lastSentTo(target);
      expect(sent['start_1'], suggested);
      expect(sent['start_2'], matches(r'^\d{4}-\d\d-\d\dT18:00$'));
      expect(sent['start_3'], '');
      expect(sent['action'], 'offer');
      await useSmallPhone(tester);
    });

    testWidgets('adds ready words to the coach\'s own', (tester) async {
      final target = targetOf('changes');
      final fake = await open(
        tester,
        pathOf('changes'),
        serve: (server) => server
          ..serveScreen('changes')
          ..serve(target, saved),
      );
      await tester.enterText(
        find.widgetWithText(TextField, 'Feedback to member'),
        'Hello Mia,',
      );
      await tap(tester, find.text('+ Complete bio'));
      await tap(tester, find.text('Request changes & notify member'));
      final words = fake.server.lastSentTo(target)['feedback_to_user'];
      expect(words, startsWith('Hello Mia,\n'));
      expect(words, contains('Please add a short bio'));
      await useSmallPhone(tester);
    });

    testWidgets('keeps the note for every button', (tester) async {
      final target = targetOf('log');
      final fake = await open(
        tester,
        pathOf('log'),
        serve: (server) => server
          ..serveScreen('log')
          ..serve(target, answerOf('log', 0)),
      );
      final shown = fake.server.timesShown(addressOf('log'));
      await tester.enterText(find.byType(TextField), 'Voicemail');
      await tap(tester, find.text('No answer'));
      expect(
        fake.server.lastSentTo(target),
        allOf(
          containsPair('call_outcome', 'no_answer'),
          containsPair('call_notes', 'Voicemail'),
        ),
      );
      expect(find.textContaining('No answer from Mia logged.'), findsOneWidget);
      expect(fake.server.timesShown(addressOf('log')), greaterThan(shown));
    });
  });

  testWidgets('a call from the list is logged without leaving it', (
    tester,
  ) async {
    final address = addressOf('unverified');
    late String target;
    final fake = await open(
      tester,
      pathOf('unverified'),
      serve: (server) {
        final screen = screenOf('unverified');
        target = [
          for (final tools in blocksOf(screen, 'tools'))
            for (final action in tools['actions'] as List)
              if ((action as Json)['button'] == 'Reached')
                action['send'] as String,
        ].first;
        server
          ..serve(address, screen)
          ..serve(target, answerOf('unverified', 0));
      },
    );
    await tap(tester, find.text('Log call outcome'));
    final shown = fake.server.timesShown(address);
    await tap(tester, find.text('Reached'));
    expect(fake.server.sentTo(target), hasLength(1));
    expect(find.text('Call with Mia logged.'), findsOneWidget);
    expect(fake.server.timesShown(address), greaterThan(shown));
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('Unverified Profiles'), findsNothing);
  });

  group('photo framing', () {
    late String target;

    Future<Fake> openPhotos(WidgetTester tester) => open(
      tester,
      pathOf('framing'),
      serve: (server) {
        final photo = blocksOf(screenOf('framing'), 'framing').first;
        target = (photo['save'] as Json)['send'] as String;
        server
          ..serveScreen('framing')
          ..serve(target, saved);
      },
    );

    final photo = find.byType(FramingView).first;

    testWidgets('has points to choose from', (tester) async {
      final fake = await openPhotos(tester);
      await tap(
        tester,
        find.descendant(of: photo, matching: find.text('Center')),
      );
      expect(
        fake.server.lastSentTo(target),
        allOf(
          containsPair('focus_x', 50),
          containsPair('focus_y', 50),
          containsPair('photo_field', 'photo_1'),
        ),
      );
      await useSmallPhone(tester);
    });

    testWidgets('follows the finger', (tester) async {
      final fake = await openPhotos(tester);
      final ring = find
          .descendant(
            of: photo,
            matching: find.byWidgetPredicate(
              (widget) =>
                  widget is GestureDetector &&
                  widget.onVerticalDragEnd != null &&
                  widget.onHorizontalDragEnd != null,
            ),
          )
          .first;
      final scrolled = tester
          .state<ScrollableState>(find.byType(Scrollable).last)
          .position
          .pixels;
      await tester.drag(ring, const Offset(0, 60));
      await tester.pumpAndSettle();
      final sent = fake.server.lastSentTo(target);
      expect(sent['focus_x'], 50);
      expect(sent['focus_y'], greaterThan(25));
      expect(
        tester
            .state<ScrollableState>(find.byType(Scrollable).last)
            .position
            .pixels,
        scrolled,
      );
    });
  });

  group('the settings of a coach', () {
    testWidgets('keep the hours of each day apart', (tester) async {
      const update = '/api/app/v1/screens/coach/settings/availability';
      final fake = await open(
        tester,
        pathOf('coachSettings'),
        serve: (server) => server
          ..serveScreen('coachSettings')
          ..serve('$update/1/update/', saved),
      );
      await tap(tester, find.text('18:00–20:00 · Evenings'));
      await tester.enterText(
        find.widgetWithText(TextField, 'Evenings'),
        'After work',
      );
      await tap(tester, find.text('12:00–12:30'));
      final friday = find.ancestor(
        of: find.text('12:00–12:30'),
        matching: find.byType(ExpansionTile),
      );
      await tap(
        tester,
        find.descendant(of: friday, matching: find.text('12:30')),
      );
      expect(find.byType(DatePickerDialog), findsNothing);
      await tap(tester, find.text('OK'));
      await tap(
        tester,
        find.descendant(of: friday, matching: find.text('Save')),
      );
      expect(fake.server.lastSentTo('$update/1/update/'), {
        'start': '12:00',
        'end': '12:30',
        'label': '',
      });
    });

    testWidgets('go to the settings, whatever was opened', (tester) async {
      final target = addressOf('coachSettings');
      final fake = await open(
        tester,
        pathOf('coachSettings'),
        serve: (server) =>
            server.serveScreen('coachSettings', answers: [saved]),
      );
      await tap(tester, find.textContaining('Hybrid — I call users'));
      await tap(tester, find.text("I'm currently away"));
      await tap(tester, find.text('Save settings'));
      final sent = fake.server.lastSentTo(target);
      expect(sent['working_mode'], 'hybrid');
      expect(sent['is_away'], isTrue);
      expect(sent['coaching_offers_shown'], '1');
      expect(sent.keys, isNot(contains('start')));
    });

    testWidgets('fit a small phone', (tester) async {
      await open(
        tester,
        pathOf('coachSettings'),
        serve: (server) => server.serveScreen('coachSettings'),
      );
      await useSmallPhone(tester);
      await tap(tester, find.text('18:00–20:00 · Evenings'));
    });
  });

  testWidgets('a coach takes a new photo', (tester) async {
    final before = ImagePickerPlatform.instance;
    addTearDown(() => ImagePickerPlatform.instance = before);
    ImagePickerPlatform.instance = FakePicker(
      (_) async => XFile.fromData(
        Uint8List.fromList([1, 2, 3]),
        name: 'me.jpg',
        path: 'me.jpg',
      ),
    );
    final address = addressOf('coachProfile');
    final fake = await open(
      tester,
      pathOf('coachProfile'),
      serve: (server) => server.serveScreen('coachProfile', answers: [saved]),
    );
    await tap(tester, find.text('Upload Photo'));
    // Not one of a member's Google or Facebook account.
    expect(find.text('Choose from your photos'), findsOneWidget);
    final shown = fake.server.timesShown(address);
    await tap(tester, find.text('Take a photo'));
    final sent = fake.server.sentTo(address).single;
    expect(sent.headers['content-type'], startsWith('multipart/form-data'));
    expect(sent.body, contains('name="photo"'));
    expect(fake.server.timesShown(address), greaterThan(shown));
  });

  group('a real-person check', () {
    Future<Fake> openCheck(WidgetTester tester, {String? target}) => open(
      tester,
      pathOf('check'),
      serve: (server) {
        server.serveScreen('check');
        if (target != null) server.serve(target, saved);
      },
    );

    testWidgets('takes the ticks after a question', (tester) async {
      final target = '${addressOf('check')}decide/';
      final fake = await openCheck(tester, target: target);
      for (final tick in [
        'I spoke with them live',
        'Live camera, not a recording',
      ]) {
        await tap(tester, find.text(tick));
      }
      await tester.enterText(
        find.widgetWithText(TextField, 'Notes (only coaches see them)').first,
        'Friendly',
      );
      await tap(tester, find.text('Grant the video badge'));
      expect(fake.server.sentTo(target), isEmpty);
      await tap(tester, find.text('Yes, confirm'));
      final sent = fake.server.lastSentTo(target);
      expect(sent['action'], 'pass_video');
      expect(sent['confirm'], 'yes');
      expect(sent['tick_spoke_live'], isTrue);
      expect(sent['tick_age_matches'], isFalse);
      expect(sent['notes'], 'Friendly');
    });

    testWidgets('has its call in the phone\'s browser', (tester) async {
      final browser = fakeBrowser(tester);
      final fake = await openCheck(tester);
      const signIn = '/api/app/v1/auth/web-session/';
      fake.server.serve(signIn, {'url': 'https://test.crush.lu/one-time'});
      await tap(tester, find.widgetWithText(OutlinedButton, 'Video call'));
      expect(browser, ['https://test.crush.lu/one-time']);
      expect(
        fake.server.lastSentTo(signIn)['next'],
        startsWith('/en/coach/real-person-checks/'),
      );
    });
  });

  testWidgets('every coach screen fits a small phone', (tester) async {
    await start(
      tester,
      (server) => coachScreens.keys.forEach(server.serveScreen),
    );
    final navigator = tester.state<NavigatorState>(find.byType(Navigator));
    await useSmallPhone(tester);
    for (final name in coachScreens.keys) {
      openCrushPath(navigator, pathOf(name));
      await tester.pumpAndSettle();
      final list = find.byType(Scrollable).last;
      for (var i = 0; i < 12; i++) {
        await tester.drag(list, const Offset(0, -500), warnIfMissed: false);
        await tester.pumpAndSettle();
      }
      expect(tester.takeException(), isNull, reason: name);
      navigator.pop();
      await tester.pumpAndSettle();
    }
  });
}
