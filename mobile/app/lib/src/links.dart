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
import 'outside.dart';

/// What to do with an address that a member opens.
enum LinkAction {
  /// Show it in the app, if there is a screen for it.
  open,

  /// They are signed in already.
  signIn,

  /// "Log out" on the website means the app too.
  signOut,

  /// A page or a file for the phone's browser, signed in as this member: a pass
  /// for Apple Wallet, their own data, a call, linking LuxID or Google.
  browser,

  /// Another site, a phone number, an email address, a payment page.
  outside,
}

final _language = RegExp(r'^/(en|de|fr)(?=/|$)');
final _loginPage = RegExp(r'^/(accounts/)?login/$');
final _logoutPage = RegExp(r'^/(accounts/)?logout/$');
final _browserPage = RegExp(
  r'^/(accounts/([^/]+/){1,2}login/|wallet/apple/.*|.*/gdpr/export/|events/\d+/calendar/'
  r'|crush-connect/real-person-call/[^/]+/)$',
);

/// `/de/events/?x=1` is `/events/?x=1`.
String withoutLanguage(String path) => path.replaceFirst(_language, '');

String _withoutLanguage(String path) {
  final rest = withoutLanguage(path);
  return rest.endsWith('/') ? rest : '$rest/';
}

LinkAction classifyLink(String path) {
  final uri = Uri.parse(path);
  if (uri.hasScheme || uri.hasAuthority) return LinkAction.outside;
  final plain = _withoutLanguage(uri.path);
  if (_loginPage.hasMatch(plain)) return LinkAction.signIn;
  if (_logoutPage.hasMatch(plain)) return LinkAction.signOut;
  if (_browserPage.hasMatch(plain)) return LinkAction.browser;
  return LinkAction.open;
}

final _eventPath = RegExp(
  r'^/events/(\d+)/'
  r'(?:(ticket|register|cancel|quiz|lobby|voting|voting/lobby|voting/results'
  r'|presentations|presentations/my-scores|attendees|cache|cache/play'
  r'|cache/scanner)/)?$',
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

/// The app's own screen for a crush.lu path, or null when it has none. Most are
/// for members only.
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
      'voting' ||
      'voting/lobby' ||
      'voting/results' when signedIn => VotingPage(id),
      'presentations' ||
      'presentations/my-scores' when signedIn => PresentationsPage(id),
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

/// Opens a crush.lu path as a screen, or in the phone's browser when the app has
/// none for it.
Future<void> openPath(BuildContext context, String path) =>
    openCrushPath(Navigator.of(context), path);

/// Opens a crush.lu path from outside a page: a link into the app or a
/// notification.
Future<void> openCrushPath(NavigatorState navigator, String path) async {
  final session = navigator.context.session;
  final action = classifyLink(path);
  if (action == LinkAction.outside) {
    await openOutside(Uri.parse(path));
    return;
  }
  final signedIn = session.api.hasSession;
  final screen = screenFor(path, signedIn: signedIn);
  if (!signedIn && screen == null) {
    session.wantedPath = path;
    // The sign-in screen is the first one.
    return navigator.popUntil((route) => route.isFirst);
  }
  switch (action) {
    case LinkAction.browser:
      await openInBrowser(navigator.context, path);
    case LinkAction.signOut:
      await askToSignOut(navigator.context);
    case LinkAction.signIn:
      await goHome(navigator);
    case _ when signedIn && isHome(path):
      await goHome(navigator);
    case _:
      String? below;
      navigator.popUntil((route) {
        below = route.settings.name;
        return true;
      });
      await navigator.push(
        routeTo(path, screen ?? ServerPage(path), below: below),
      );
  }
}

/// A route that knows its [path] and the one of the page [below] it.
Route<void> routeTo(String path, Widget page, {String? below}) =>
    MaterialPageRoute<void>(
      settings: RouteSettings(name: path, arguments: below),
      builder: (_) => page,
    );

/// Goes on to [path] in the place of the page of [context]. When that is the
/// page below, this one only closes: Back would lead to the same page twice.
void replaceWithPath(BuildContext context, String path) {
  final navigator = Navigator.of(context);
  if (isHome(path)) {
    goHome(navigator);
    return;
  }
  final below = ModalRoute.settingsOf(context)?.arguments as String?;
  if (path == below) {
    navigator.pop();
  } else {
    navigator.pushReplacement(routeTo(path, _screenOf(path), below: below));
  }
}

/// The app's own screen for a member, or one that the server describes.
Widget _screenOf(String path) =>
    screenFor(path, signedIn: true) ?? ServerPage(path);
