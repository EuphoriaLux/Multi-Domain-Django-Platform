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

import 'fakes.dart';

void main() {
  test('pages of crush.lu open in the app', () {
    for (final path in [
      '/en/events/',
      '/fr/id/account/',
      '/de/events/7/cache/coach/',
      '/accounts/password/change/',
    ]) {
      expect(classifyLink(path), LinkAction.open, reason: path);
    }
  });

  test('who opens a link is signed in already', () {
    for (final path in [
      '/en/login/',
      '/de/login/?next=/x/',
      '/accounts/login/',
    ]) {
      expect(classifyLink(path), LinkAction.signIn, reason: path);
    }
  });

  test('logging out on the website means the app', () {
    for (final path in ['/fr/logout/', '/accounts/logout/']) {
      expect(classifyLink(path), LinkAction.signOut, reason: path);
    }
  });

  test('downloads, calls and other accounts open in the browser', () {
    for (final path in [
      '/wallet/apple/event-ticket/7/pass/',
      '/de/events/7/calendar/',
      '/en/id/data/gdpr/export/',
      '/en/crush-connect/real-person-call/3/',
      '/accounts/luxid/login/?process=connect',
      '/accounts/oidc/linkedin/login/?process=connect',
    ]) {
      expect(classifyLink(path), LinkAction.browser, reason: path);
    }
  });

  test('other addresses belong to other apps', () {
    for (final url in [
      'https://www.mollie.com/checkout/x',
      'https://test.crush.lu/media/photo.jpg',
      '//evil.example/en/',
      'javascript:alert(1)',
      'file:///etc/hosts',
      'tel:+352123',
      'mailto:love@crush.lu',
    ]) {
      expect(classifyLink(url), LinkAction.outside, reason: url);
    }
  });

  test('a hunt has its screens', () {
    for (final path in ['/en/events/7/cache/', '/de/events/7/cache/play/']) {
      expect(screenFor(path, signedIn: true), isA<HuntPage>());
      expect(screenFor(path, signedIn: false), isA<EventPage>());
    }
    // The server describes what its coaches do.
    expect(screenFor('/en/events/7/cache/coach/', signedIn: true), isNull);

    const code = '/cache/qr/0b0e6f0c-5a0e-4a57-9d4c-0c2f3c1b9a11/';
    expect(screenFor('/fr$code', signedIn: true), isA<HuntCodePage>());
    expect(screenFor(code, signedIn: false), isNull);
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

  test('every notification opens in the app', () {
    // The server's own test wrote the file. It has screens for the others.
    final links = (fixture('notification_links')['app'] as List).cast<String>();
    expect(links, contains('/connections/'));
    for (final path in links) {
      expect(classifyLink(path), LinkAction.open, reason: path);
      expect(
        isHome(path) || screenFor(path, signedIn: true) != null,
        isTrue,
        reason: path,
      );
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
