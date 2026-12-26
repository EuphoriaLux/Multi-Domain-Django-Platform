import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:crush_app/src/screens/ticket_page.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  final origin = Uri.parse('https://crush.lu');
  LinkAction classify(String url) => classifyLink(Uri.parse(url), origin);

  test('pages of crush.lu stay in the app', () {
    for (final path in ['/en/events/', '/fr/id/account/', '/accounts/email/']) {
      expect(classify('https://crush.lu$path'), LinkAction.open);
    }
  });

  test('sign-in pages go back through the app', () {
    for (final path in [
      '/en/login/',
      '/de/login/?next=/de/id/',
      '/accounts/login/',
      '/accounts/google/login/',
      '/accounts/oidc/linkedin/login/',
    ]) {
      expect(classify('https://crush.lu$path'), LinkAction.signIn);
    }
    expect(
      classify('https://crush.lu/accounts/google/login/callback/'),
      LinkAction.open,
    );
  });

  test('logging out on a page logs out of the app', () {
    expect(classify('https://crush.lu/fr/logout/'), LinkAction.signOut);
  });

  test('wallet passes open in the browser', () {
    expect(
      classify('https://crush.lu/wallet/apple/event-ticket/7/pass/'),
      LinkAction.signedInBrowser,
    );
  });

  test('nothing else may load inside the app', () {
    for (final url in [
      'https://www.mollie.com/checkout/x',
      'https://crush.lu.evil.example/en/',
      'https://test.crush.lu/en/',
      'http://crush.lu/en/',
      'https://crush.lu:8443/en/',
      'https://crush.lu@evil.example/',
      'javascript:alert(1)',
      'file:///etc/hosts',
      'tel:+352123',
      'mailto:love@crush.lu',
    ]) {
      expect(classify(url), LinkAction.outside, reason: url);
    }
  });

  test('event and ticket links open the app screens', () {
    expect(screenFor('/en/events/7/'), isA<EventPage>());
    expect(
      screenFor('https://crush.lu/fr/events/7/ticket/?x=1'),
      isA<TicketPage>(),
    );
    expect(screenFor('/en/events/7/register/'), isNull);
    expect(screenFor('/en/events/'), isNull);
  });
}
