import 'package:crush_app/src/links.dart';
import 'package:crush_app/src/screens/hunt_page.dart';
import 'package:crush_app/src/screens/booking_page.dart';
import 'package:crush_app/src/screens/cancel_page.dart';
import 'package:crush_app/src/screens/chat_page.dart';
import 'package:crush_app/src/screens/connect_page.dart';
import 'package:crush_app/src/screens/crush_id_page.dart';
import 'package:crush_app/src/screens/event_page.dart';
import 'package:crush_app/src/screens/events_page.dart';
import 'package:crush_app/src/screens/identity_page.dart';
import 'package:crush_app/src/screens/lobby_page.dart';
import 'package:crush_app/src/screens/photos_page.dart';
import 'package:crush_app/src/screens/presentations_page.dart';
import 'package:crush_app/src/screens/profile_page.dart';
import 'package:crush_app/src/screens/quiz_page.dart';
import 'package:crush_app/src/screens/review_page.dart';
import 'package:crush_app/src/screens/ticket_page.dart';
import 'package:crush_app/src/screens/voting_page.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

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

  test('a hunt on a page is played on the screen of the app', () {
    for (final path in ['/en/events/7/cache/', '/de/events/7/cache/play/']) {
      expect(classify('https://crush.lu$path'), LinkAction.screen);
      expect(screenFor(path, signedIn: true), isA<HuntPage>());
      expect(screenFor(path, signedIn: false), isA<EventPage>());
    }
    // What its coaches do comes from crush.lu as a page of its own.
    const control = '/en/events/7/cache/coach/';
    expect(classify('https://crush.lu$control'), LinkAction.open);
    expect(screenFor(control, signedIn: true), isNull);

    const code = '/cache/qr/0b0e6f0c-5a0e-4a57-9d4c-0c2f3c1b9a11/';
    expect(screenFor('/fr$code', signedIn: true), isA<HuntCodePage>());
    expect(screenFor(code, signedIn: false), isNull);
  });

  test('downloads and calls open in the browser', () {
    for (final path in [
      '/wallet/apple/event-ticket/7/pass/',
      '/de/events/7/calendar/',
      '/en/crush-connect/real-person-call/3/',
    ]) {
      expect(
        classify('https://crush.lu$path'),
        LinkAction.signedInBrowser,
        reason: path,
      );
    }
  });

  test('linking an account happens in the browser', () {
    const luxid = '/accounts/luxid/login/?process=connect';
    String? begin(String url) => linkingPath(Uri.parse(url), origin);
    String provider(String back) => Uri.https('login.luxid.lu', '/authorize', {
      'redirect_uri': back,
      'state': 'x',
    }).toString();

    for (final url in [
      'https://crush.lu$luxid',
      provider('https://crush.lu/accounts/luxid/login/callback/'),
    ]) {
      expect(classify(url), LinkAction.linkAccount);
      expect(begin(url), luxid);
    }
    expect(
      begin(provider('https://crush.lu/accounts/oidc/x/login/callback/')),
      '/accounts/oidc/x/login/?process=connect',
    );
    // Somebody else's sign-in, and a payment.
    for (final back in [
      'https://evil.example/accounts/luxid/login/callback/',
      'https://crush.lu/payments/mollie/return/',
      '::',
    ]) {
      expect(classify(provider(back)), LinkAction.outside, reason: back);
    }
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
    Widget? screen(String path) => screenFor(path, signedIn: false);
    expect(screen('/en/events/7/'), isA<EventPage>());
    expect(
      screen('https://crush.lu/fr/events/7/ticket/?x=1'),
      isA<TicketPage>(),
    );
    // A visitor signs in on the event page first.
    for (final action in [
      'register',
      'cancel',
      'quiz',
      'lobby',
      'voting/lobby',
      'presentations',
    ]) {
      expect(
        screen('/en/events/7/$action/'),
        isA<EventPage>().having((page) => page.next, 'next', isNull),
      );
    }
    expect(screen('/en/events/'), isA<EventsPage>());
  });

  test('booking and cancelling open above their event', () {
    for (final (path, next) in [
      ('/de/events/7/register/', isA<BookingPage>()),
      ('/fr/events/7/cancel/', isA<CancelPage>()),
    ]) {
      expect(
        screenFor(path, signedIn: true),
        isA<EventPage>().having((page) => page.next, 'next', next),
      );
    }
  });

  test('what goes on at an event opens by itself', () {
    for (final (page, screen) in [
      ('quiz', isA<QuizPage>()),
      ('lobby', isA<LobbyPage>()),
      ('voting', isA<VotingPage>()),
      ('voting/lobby', isA<VotingPage>()),
      ('presentations', isA<PresentationsPage>()),
      ('voting/results', isA<VotingPage>()),
      ('presentations/my-scores', isA<PresentationsPage>()),
    ]) {
      final path = '/de/events/7/$page/';
      expect(screenFor(path, signedIn: true), screen, reason: path);
    }
  });

  test('the way back from paying is known', () {
    expect(isPaymentReturn('/payments/mollie/return/'), isTrue);
    expect(isPaymentReturn('/fr/payments/mollie/return/'), isTrue);
    expect(isPaymentReturn('/en/events/7/'), isFalse);
  });

  test('links for members open the app screens', () {
    for (final (path, screen) in [
      ('/de/id/#unlock-connect', isA<CrushIdPage>()),
      ('/en/id/privacy/', isA<PrivacyPage>()),
      ('/en/id/profile/', isA<ProfilePage>()),
      ('/fr/id/profile/?section=photos&next=/fr/id/', isA<PhotosPage>()),
      ('/en/profile/edit/?section=event_identity', isA<IdentityPage>()),
      ('/en/id/profile/?section=contact', isA<ContactPage>()),
      ('/fr/crush-connect/week/chats/12/', isA<ChatPage>()),
      ('/en/crush-connect/week/chats/', isA<ConnectSectionPage>()),
      ('/de/crush-connect/week/inbox/', isA<ConnectSectionPage>()),
      ('/en/crush-connect/week/', isA<ConnectSectionPage>()),
      ('/en/crush-connect/week/review/', isA<ReviewPage>()),
      ('/en/crush-connect/home/', isA<ConnectPage>()),
    ]) {
      expect(screenFor(path, signedIn: true), screen, reason: path);
      expect(screenFor(path, signedIn: false), isNull, reason: path);
    }
    for (final path in [
      '/en/crush-connect/pause/',
      '/en/id/account/?sub=settings',
      '/en/id/verify/',
    ]) {
      expect(screenFor(path, signedIn: true), isNull, reason: path);
    }
  });
}
