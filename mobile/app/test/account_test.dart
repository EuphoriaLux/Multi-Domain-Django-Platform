import 'dart:convert';

import 'package:crush_app/src/api.dart';
import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/account_page.dart';
import 'package:crush_app/src/screens/server_page.dart';
import 'package:crush_app/src/screens/sign_in_page.dart';
import 'package:crush_app/src/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:permission_handler_platform_interface/permission_handler_platform_interface.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

import 'fakes.dart';
import 'push_test.dart' show FakePermissions, FakePhone;
import 'server_screens.dart';

const account = '/en/id/account/';
const languagePath = '/api/app/v1/language/';

Finder switchOf(String title) =>
    find.ancestor(of: find.text(title), matching: find.byType(SwitchListTile));

bool isOn(WidgetTester tester, String title) =>
    tester.widget<SwitchListTile>(switchOf(title).first).value;

void main() {
  setUp(() => WebViewPlatform.instance = FakePages());

  test('the account is a screen of the app, its parts are the server\'s', () {
    for (final path in [
      account,
      '/de/id/profile/?section=account',
      '/fr/profile/edit/?section=account',
      '$account?sub=unknown',
    ]) {
      expect(screenFor(path, signedIn: true), isA<AccountPage>());
      expect(screenFor(path, signedIn: false), isNull);
    }
    for (final part in ['settings', 'notifications', 'danger']) {
      for (final path in ['$account?sub=$part', '/en/id/data/?sub=$part']) {
        expect(pageFor(path, signedIn: true), isA<ServerPage>());
      }
    }
  });

  group('this phone', () {
    testWidgets('speaks the language that the member picks', (tester) async {
      final fake = await open(
        tester,
        account,
        serve: (server) => server.serve(languagePath, {'ok': true}),
      );
      expect(find.text('Account and login'), findsOneWidget);
      await tap(tester, find.text('Deutsch'));
      expect(find.text('Kontoeinstellungen'), findsOneWidget);
      expect(fake.server.lastSentTo(languagePath), {'language': 'de'});

      // The pages below come in it too, and the next start remembers it.
      await tester.binding.handlePopRoute();
      await tester.pumpAndSettle();
      final home = fake.server.last('/api/app/v1/home/');
      expect(home.headers['Accept-Language'], 'de');
      final later = fakeSession(store: fake.store, signedIn: true);
      serveEverything(later.server);
      await tester.pumpWidget(const SizedBox());
      await openApp(tester, later);
      expect(find.text('Events ansehen'), findsOneWidget);
    });

    testWidgets('keeps the language after signing out', (tester) async {
      final fake = await open(
        tester,
        account,
        serve: (server) => server
          ..serve(languagePath, {'ok': true})
          ..serve('/api/app/v1/auth/sign-out/', {'ok': true}),
      );
      await tap(tester, find.text('Français'));
      await tap(tester, find.text('Sombre'));
      expect(
        Theme.of(tester.element(find.text('Sombre'))).brightness,
        Brightness.dark,
      );
      await tap(tester, find.text('Se déconnecter'));
      await tester.tap(find.text('Se déconnecter').last);
      await tester.pumpAndSettle();
      expect(find.byType(SignInPage), findsOneWidget);
      expect(find.text('Se connecter ou s\'inscrire'), findsOneWidget);
      expect(fake.store.values, {
        'setting:language': 'fr',
        'setting:theme': 'dark',
      });
    });

    testWidgets('works without a network', (tester) async {
      final fake = await open(tester, account, serve: (_) {});
      fake.server.offline = true;
      await tap(tester, find.text('Deutsch'));
      expect(find.text('Kontoeinstellungen'), findsOneWidget);
      expect(find.byType(SnackBar), findsOneWidget);
    });

    testWidgets('fits when it is small', (tester) async {
      await open(tester, account, serve: (_) {});
      await useSmallPhone(tester);
    });
  });

  group('settings', () {
    testWidgets('disconnect an account after a question', (tester) async {
      final fake = await open(
        tester,
        pathOf('settings'),
        serve: (server) => server.serveScreen(
          'settings',
          answers: [
            {'message': 'Google account has been disconnected.'},
          ],
        ),
      );
      final shown = fake.server.timesShown(addressOf('settings'));
      await tap(tester, find.text('Disconnect').last);
      expect(find.byType(AlertDialog), findsOneWidget);
      expect(fake.server.sentTo(addressOf('settings')), isEmpty);
      await tester.tap(find.widgetWithText(TextButton, 'Disconnect').last);
      await tester.pumpAndSettle();
      expect(fake.server.lastSentTo(addressOf('settings')), {
        'disconnect': isA<int>(),
      });
      expect(fake.server.timesShown(addressOf('settings')), greaterThan(shown));
    });

    testWidgets('link an account in the browser', (tester) async {
      final browser = fakeBrowser(tester);
      final fake = await open(
        tester,
        pathOf('settings'),
        serve: (server) => server
          ..serve('/api/app/v1/auth/web-session/', {
            'url': 'https://test.crush.lu/one-time',
          })
          ..serve(
            addressOf('settings'),
            screenWith([
              {
                'kind': 'buttons',
                'actions': [
                  {
                    'button': 'Facebook',
                    'path': '/accounts/facebook/login/?process=connect',
                  },
                ],
              },
            ]),
          ),
      );
      await tap(tester, find.text('Facebook'));
      expect(browser, ['https://test.crush.lu/one-time']);
      expect(fake.server.lastSentTo('/api/app/v1/auth/web-session/'), {
        'next': '/accounts/facebook/login/?process=connect',
      });
    });
  });

  group('emails and alerts', () {
    const marketing = 'Marketing & Promotions';

    testWidgets('a switch is saved at once', (tester) async {
      final fake = await open(
        tester,
        pathOf('notifications'),
        serve: (server) => server.serveScreen('notifications'),
      );
      final address = addressOf('notifications');
      final before = isOn(tester, marketing);
      final after = jsonDecode(jsonEncode(screenOf('notifications'))) as Json;
      fake.server.answers[address] = (request) {
        if (request.method == 'GET') return FakeServer.json(after);
        return FakeServer.json({'message': null});
      };
      for (final block in after['blocks'] as List) {
        for (final part in (block as Json)['blocks'] as List? ?? const []) {
          for (final item in (part as Json)['items'] as List? ?? const []) {
            if (item is Json && item['title'] == marketing) {
              item['isOn'] = !before;
            }
          }
        }
      }
      await tap(tester, find.text(marketing));
      expect(fake.server.lastSentTo(address), {
        'preference': 'email_marketing',
        'value': !before,
      });
      expect(isOn(tester, marketing), !before);
    });

    testWidgets('a switch that is refused goes back', (tester) async {
      final fake = await open(
        tester,
        pathOf('notifications'),
        serve: (server) => server.serveScreen(
          'notifications',
          answers: [
            {'code': 'not_saved', 'message': 'No verified number.'},
          ],
        ),
      );
      final before = isOn(tester, marketing);
      await tap(tester, find.text(marketing));
      expect(find.text('No verified number.'), findsOneWidget);
      expect(isOn(tester, marketing), before);
      expect(fake.server.sentTo(addressOf('notifications')), hasLength(1));
    });

    Future<void> openWith(
      WidgetTester tester,
      PermissionStatus status, {
      String platform = 'android',
    }) async {
      FakePhone(permission: 'off');
      final before = PermissionHandlerPlatform.instance;
      PermissionHandlerPlatform.instance = FakePermissions(status);
      addTearDown(() => PermissionHandlerPlatform.instance = before);
      final fake = fakeSession(
        signedIn: true,
        withPush: true,
        platform: platform,
      );
      serveEverything(fake.server);
      fake.server
        ..serve('/api/mobile/android/devices/register/', {'success': true})
        ..serveScreen('notifications');
      await openApp(tester, fake);
      openCrushPath(
        tester.state<NavigatorState>(find.byType(Navigator)),
        pathOf('notifications'),
      );
      await tester.pumpAndSettle();
    }

    testWidgets('the phone asks when it may', (tester) async {
      await openWith(tester, PermissionStatus.denied);
      expect(find.text('Alerts are off for this phone.'), findsOneWidget);
      await tap(tester, find.text('Turn on notifications').last);
      expect(find.text('Alerts are on for this phone.'), findsOneWidget);
    });

    testWidgets('otherwise its settings do', (tester) async {
      await openWith(tester, PermissionStatus.permanentlyDenied);
      expect(find.text('Alerts are off for this phone.'), findsOneWidget);
      await tap(tester, find.text("Open the phone's settings"));
      final phone = PermissionHandlerPlatform.instance as FakePermissions;
      expect(phone.settingsOpened, 1);
      // The member turned them on there and comes back.
      phone.status = PermissionStatus.granted;
      await leaveAndReturn(tester);
      expect(find.text('Alerts are on for this phone.'), findsOneWidget);
    });

    testWidgets('the settings of an iPhone', (tester) async {
      final opened = fakeBrowser(tester);
      await openWith(tester, PermissionStatus.granted, platform: 'ios');
      await tap(tester, find.text("Open the phone's settings"));
      expect(opened, ['app-settings:']);
    });
  });

  group('a password', () {
    testWidgets('stays hidden, and in the form when it is wrong', (
      tester,
    ) async {
      await open(
        tester,
        pathOf('password'),
        serve: (server) =>
            server.serveScreen('password', answers: [answerOf('password', 0)]),
      );
      EditableText field() =>
          tester.widget<EditableText>(find.byType(EditableText).first);
      await tester.enterText(find.byType(EditableText).first, 'secret');
      await tester.pump();
      expect(field().obscureText, isTrue);
      await tester.tap(find.byTooltip('Show the password').first);
      await tester.pump();
      expect(field().obscureText, isFalse);
      await tap(tester, find.widgetWithText(FilledButton, 'Change Password'));
      expect(find.text('Please check the marked answers.'), findsOneWidget);
      expect(field().controller.text, 'secret');
    });
  });

  group('own data', () {
    testWidgets('is downloaded with the browser', (tester) async {
      final browser = fakeBrowser(tester);
      final fake = await open(
        tester,
        pathOf('data'),
        serve: (server) => server
          ..serveScreen('data')
          ..serve('/api/app/v1/auth/web-session/', {
            'url': 'https://test.crush.lu/one-time',
          }),
      );
      await tap(tester, find.text('Download My Data'));
      expect(browser, ['https://test.crush.lu/one-time']);
      expect(fake.server.lastSentTo('/api/app/v1/auth/web-session/'), {
        'next': '/en/id/data/gdpr/export/',
      });
    });

    testWidgets('deleting the account signs out', (tester) async {
      final fake = await open(
        tester,
        pathOf('data'),
        serve: (server) =>
            server.serveScreen('data', answers: [answerOf('data', 0)]),
      );
      await tester.enterText(find.byType(EditableText), 'lea@example.com');
      await tap(tester, find.text('Delete entire account'));
      await tester.tap(find.text('Delete account'));
      await tester.pumpAndSettle();
      expect(fake.server.lastSentTo(addressOf('data')), {
        'deletion_type': 'full_account',
        'confirm_email': 'lea@example.com',
      });
      expect(find.byType(SignInPage), findsOneWidget);
      expect(fake.store.values, isEmpty);
    });
  });

  testWidgets('an account that is shut out finds its page', (tester) async {
    final fake = await open(tester, '/en/', serve: (_) {});
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    fake.server
      ..serve('/api/app/v1/home/', {
        'error': 'banned',
        'path': pathOf('left'),
      }, status: 403)
      ..serve('/api/app/v1/auth/sign-out/', {'ok': true})
      ..serveScreen('left');
    await leaveAndReturn(tester);
    expect(find.byType(ErrorNotice), findsOneWidget);
    await tap(tester, find.text('Open the page'));
    expect(find.text('You left Crush.lu'), findsWidgets);
    await tap(tester, find.text('Log out'));
    await tester.tap(find.text('Sign out').last);
    await tester.pumpAndSettle();
    expect(find.byType(SignInPage), findsOneWidget);
  });
}
