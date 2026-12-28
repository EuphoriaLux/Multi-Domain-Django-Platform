import 'package:material_ui/material_ui.dart';

import 'scope.dart';
import 'screens/account_page.dart';
import 'screens/booking_page.dart';
import 'screens/call_page.dart';
import 'screens/cancel_page.dart';
import 'screens/chat_page.dart';
import 'screens/coach_change_page.dart';
import 'screens/connect_page.dart';
import 'screens/crush_id_page.dart';
import 'screens/deck_page.dart';
import 'screens/event_page.dart';
import 'screens/events_page.dart';
import 'screens/hunt_page.dart';
import 'screens/lobby_page.dart';
import 'screens/match_page.dart';
import 'screens/matches_page.dart';
import 'screens/notifications_page.dart';
import 'screens/presentations_page.dart';
import 'screens/profile_page.dart';
import 'screens/quiz_page.dart';
import 'screens/review_page.dart';
import 'screens/server_page.dart';
import 'screens/ticket_page.dart';
import 'screens/voting_page.dart';
import 'web_page.dart';
import 'widgets.dart';

/// What to do with an address the member taps on a page inside the app.
enum LinkAction {
  /// Stay in the page view.
  open,

  /// The page's own session ended: open the page again through the app's.
  signIn,

  /// "Log out" on the website means the app too.
  signOut,

  /// A download, such as a pass for Apple Wallet or the member's own data: the
  /// phone's browser can keep it.
  signedInBrowser,

  /// Linking LuxID, Google, ... to the account.
  linkAccount,

  /// A hunt: play it in the app, which finds the way better than a page.
  screen,

  /// Another site, a phone number, an email address, a payment page.
  outside,
}

final _language = RegExp(r'^/(en|de|fr)(?=/|$)');
final _loginPage = RegExp(
  r'^/(login|accounts/login|accounts/([^/]+/){1,2}login)/$',
);

final _providerLogin = RegExp(r'^/accounts/([^/]+/){1,2}login/$');

final _huntPage = RegExp(r'^/events/\d+/cache/(play/)?$');

/// `/de/events/?x=1` is `/events/?x=1`.
String withoutLanguage(String path) => path.replaceFirst(_language, '');

String _withoutLanguage(String path) {
  final rest = withoutLanguage(path);
  return rest.endsWith('/') ? rest : '$rest/';
}

bool _isAt(Uri origin, Uri uri) =>
    uri.scheme == origin.scheme &&
    uri.host == origin.host &&
    uri.port == origin.port;

/// Where linking an account begins, when [uri] is that page or the provider's
/// that follows it. A page can go to the provider without asking the app:
/// Android does not report a form that is sent.
///
/// The provider sends the member back to the phone's browser, which can only
/// finish what began there.
String? linkingPath(Uri uri, Uri origin) {
  if (_isAt(origin, uri)) {
    return _providerLogin.hasMatch(uri.path) &&
            uri.queryParameters['process'] == 'connect'
        ? Uri(path: uri.path, query: uri.query).toString()
        : null;
  }
  final back = Uri.tryParse(uri.queryParameters['redirect_uri'] ?? '');
  if (back == null || !_isAt(origin, back)) return null;
  final path = back.path.replaceFirst(RegExp(r'callback/$'), '');
  return _providerLogin.hasMatch(path) ? '$path?process=connect' : null;
}

LinkAction classifyLink(Uri uri, Uri origin) {
  if (linkingPath(uri, origin) != null) return LinkAction.linkAccount;
  if (!_isAt(origin, uri)) return LinkAction.outside;
  final path = _withoutLanguage(uri.path);
  if (_loginPage.hasMatch(path)) return LinkAction.signIn;
  if (path == '/logout/' || path == '/accounts/logout/') {
    return LinkAction.signOut;
  }
  if (path.startsWith('/wallet/apple/') || path.endsWith('/gdpr/export/')) {
    return LinkAction.signedInBrowser;
  }
  if (_huntPage.hasMatch(path)) return LinkAction.screen;
  return LinkAction.open;
}

final _eventPath = RegExp(
  r'^/events/(\d+)/'
  r'(?:(ticket|register|cancel|quiz|lobby|voting|voting/lobby|presentations'
  r'|attendees|cache|cache/play|cache/scanner)/)?$',
);

/// Where the payment provider sends a member after paying.
bool isPaymentReturn(String path) =>
    RegExp(r'^/payments/([^/]+/)*return/$').hasMatch(_withoutLanguage(path));

/// Crush ID, which is also where a member without Connect finds the steps.
bool isCrushId(String path) => _withoutLanguage(Uri.parse(path).path) == '/id/';

/// The website's start pages. The app has the first tab for them.
bool isHome(String path) =>
    const {'/', '/dashboard/'}.contains(_withoutLanguage(Uri.parse(path).path));

/// Closes everything above the tabs and shows the first one.
Future<void> goHome(NavigatorState navigator) async {
  navigator.popUntil((route) => route.isFirst);
  navigator.context.session.showHome?.call();
}

final _chatPath = RegExp(r'^/crush-connect/week/chats/(\d+)/$');
final _matchPath = RegExp(r'^/connections/(\d+)/(messages/)?$');
final _stationCode = RegExp(r'^/cache/qr/([0-9a-f-]{36})/$');

/// The parts of the profile editor that are screens written in Dart.
const _profileSections = {
  null,
  'photos',
  'event_identity',
  'contact',
  'privacy',
};

/// The parts of the account that the server describes.
const _accountParts = {'settings', 'notifications', 'danger'};

/// The app's own screen for a crush.lu path, or null when it has none yet.
/// Connect and Crush ID are for members only: a visitor gets the page, which
/// asks them to sign in.
Widget? screenFor(String path, {required bool signedIn}) {
  final uri = Uri.parse(path);
  final plain = _withoutLanguage(uri.path);
  if (_eventPath.firstMatch(plain) case final match?) {
    final id = int.parse(match[1]!);
    return switch (match[2]) {
      'ticket' => TicketPage(id),
      'register' when signedIn => EventPage(id, next: BookingPage(id)),
      'cancel' when signedIn => EventPage(id, next: CancelPage(id)),
      'quiz' when signedIn => QuizPage(id),
      'lobby' when signedIn => LobbyPage(id),
      'voting' || 'voting/lobby' when signedIn => VotingPage(id),
      'presentations' when signedIn => PresentationsPage(id),
      'attendees' when signedIn => DeckPage(id),
      'cache' || 'cache/play' || 'cache/scanner' when signedIn => HuntPage(id),
      _ => EventPage(id),
    };
  }
  if (plain == '/events/') return const EventsPage();
  if (!signedIn) return null;
  if (_chatPath.firstMatch(plain) case final match?) {
    return ChatPage(int.parse(match[1]!));
  }
  if (_matchPath.firstMatch(plain) case final match?) {
    return MatchPage(int.parse(match[1]!), isArranged: match[2] != null);
  }
  if (_stationCode.firstMatch(plain) case final match?) {
    return HuntCodePage(match[1]!);
  }
  final section = uri.queryParameters['section'];
  final isAccount = !_accountParts.contains(uri.queryParameters['sub']);
  return switch (plain) {
    '/id/' => const CrushIdPage(),
    '/id/privacy/' => const PrivacyPage(),
    '/id/profile/' || '/profile/edit/'
        when _profileSections.contains(section) =>
      sectionPage(section),
    '/id/account/' when isAccount => const AccountPage(),
    '/id/profile/' || '/profile/edit/' when section == 'account' && isAccount =>
      const AccountPage(),
    '/notifications/' => const NotificationsPage(),
    '/my-events/' => const EventsPage(showMine: true),
    '/connections/' => const MatchesPage(),
    '/verification/call/' => const CallPage(),
    '/my-coach/change/' => const CoachChangePage(),
    '/crush-connect/home/' => const ConnectPage(),
    '/crush-connect/week/' => const ConnectSectionPage(ConnectSection.today),
    '/crush-connect/week/review/' => const ReviewPage(),
    '/crush-connect/week/inbox/' => const ConnectSectionPage(
      ConnectSection.requests,
    ),
    '/crush-connect/week/chats/' => const ConnectSectionPage(
      ConnectSection.chats,
    ),
    _ => null,
  };
}

Future<void> openScreen(BuildContext context, Widget screen) =>
    Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => screen));

/// Opens a crush.lu path as the app's own screen, or as a page.
Future<void> openPath(BuildContext context, String path) =>
    openCrushPath(Navigator.of(context), path);

/// Opens a crush.lu path from outside a page: a link into the app or a
/// notification.
Future<void> openCrushPath(NavigatorState navigator, String path) {
  final session = navigator.context.session;
  final signedIn = session.api.hasSession;
  if (signedIn) {
    final origin = Uri.parse(session.api.origin);
    switch (classifyLink(origin.resolve(path), origin)) {
      case LinkAction.linkAccount || LinkAction.signedInBrowser:
        return attempt(navigator.context, () => openSignedIn(session, path));
      case LinkAction.signOut:
        return askToSignOut(navigator.context);
      case _:
    }
  }
  if (Uri.parse(path).hasScheme) return openOutside(Uri.parse(path));
  if (signedIn && isHome(path)) return goHome(navigator);
  final page = pageFor(path, signedIn: signedIn);
  return navigator.push(MaterialPageRoute<void>(builder: (_) => page));
}

/// What shows a crush.lu path: the app's own screen, one that the server
/// describes, or a page of the website.
Widget pageFor(String path, {required bool signedIn}) =>
    screenFor(path, signedIn: signedIn) ??
    (signedIn ? ServerPage(path) : WebPage(path));
