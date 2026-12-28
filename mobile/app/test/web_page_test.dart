import 'dart:convert';

import 'package:crush_app/src/web_page.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:webview_flutter_platform_interface/webview_flutter_platform_interface.dart';

import 'fakes.dart';

const site = 'https://test.crush.lu';
const account = '/en/id/account/?sub=settings';
const luxid = '/accounts/luxid/login/?process=connect';
final provider = Uri.https('login.luxid.lu', '/authorize', {
  'redirect_uri': '$site/accounts/luxid/login/callback/',
}).toString();

void main() {
  late FakePages pages;

  setUp(() => WebViewPlatform.instance = pages = FakePages());

  for (final (how, address) in [
    ('from its link', '$site$luxid'),
    ('from a form', provider),
  ]) {
    testWidgets('linking LuxID $how begins in the browser', (tester) async {
      final browser = fakeBrowser(tester);
      final fake = fakeSession(signedIn: true);
      serveEverything(fake.server);
      const once = '$site/api/mobile/android/auth/complete/code/';
      fake.server.serve('/api/app/v1/auth/web-session/', {'url': once});
      await openApp(tester, fake);
      tester
          .state<NavigatorState>(find.byType(Navigator).first)
          .push(
            MaterialPageRoute<void>(builder: (_) => const WebPage(account)),
          );
      await tester.pumpAndSettle();

      expect(await pages.goTo('$site/en/id/'), isTrue);
      await leaveAndReturn(tester);
      expect(pages.reloads, 0);

      expect(await pages.goTo(address), isFalse);
      await tester.pumpAndSettle();
      expect(browser, [once]);
      final asked = fake.server.last('/api/app/v1/auth/web-session/');
      expect(jsonDecode(asked.body), {'next': luxid});

      // The page shows the new link when they are back, and only then.
      await leaveAndReturn(tester);
      await leaveAndReturn(tester);
      expect(pages.reloads, 1);
    });
  }
}
