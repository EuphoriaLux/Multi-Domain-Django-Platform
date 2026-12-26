import 'package:material_ui/material_ui.dart';

import 'screens/event_page.dart';
import 'screens/ticket_page.dart';
import 'web_page.dart';

/// What to do with an address the member taps on a page inside the app.
enum LinkAction {
  /// Stay in the page view.
  open,

  /// The page's own session ended: open the page again through the app's.
  signIn,

  /// "Log out" on the website means the app too.
  signOut,

  /// Apple Wallet passes: the page view cannot download them, Safari can.
  signedInBrowser,

  /// Another site, a phone number, an email address, a payment page.
  outside,
}

final _language = RegExp(r'^/(en|de|fr)(?=/|$)');
final _loginPage = RegExp(
  r'^/(login|accounts/login|accounts/([^/]+/){1,2}login)/$',
);

String _withoutLanguage(String path) {
  final rest = path.replaceFirst(_language, '');
  return rest.endsWith('/') ? rest : '$rest/';
}

LinkAction classifyLink(Uri uri, Uri origin) {
  if (uri.scheme != origin.scheme ||
      uri.host != origin.host ||
      uri.port != origin.port) {
    return LinkAction.outside;
  }
  final path = _withoutLanguage(uri.path);
  if (_loginPage.hasMatch(path)) return LinkAction.signIn;
  if (path == '/logout/' || path == '/accounts/logout/') {
    return LinkAction.signOut;
  }
  if (path.startsWith('/wallet/apple/')) return LinkAction.signedInBrowser;
  return LinkAction.open;
}

final _eventPath = RegExp(r'^/events/(\d+)/(ticket/)?$');

/// The app's own screen for a crush.lu path, or null when it has none yet.
Widget? screenFor(String path) {
  final match = _eventPath.firstMatch(_withoutLanguage(Uri.parse(path).path));
  if (match == null) return null;
  final id = int.parse(match[1]!);
  return match[2] == null ? EventPage(id) : TicketPage(id);
}

/// Opens a crush.lu path from outside a page: a link into the app or a
/// notification.
Future<void> openCrushPath(NavigatorState navigator, String path) {
  final screen = screenFor(path) ?? WebPage(path);
  return navigator.push(MaterialPageRoute<void>(builder: (_) => screen));
}
