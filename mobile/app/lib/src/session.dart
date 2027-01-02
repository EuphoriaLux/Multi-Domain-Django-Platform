import 'package:flutter/foundation.dart';

import 'api.dart';
import 'app_settings.dart';
import 'config.dart';
import 'facebook_app.dart';
import 'models.dart';
import 'pkce.dart';
import 'push.dart';

enum SessionPhase { starting, signedOut, signedIn, updateRequired }

/// Opens the sign-in page in the phone's browser and returns the callback
/// address. [fresh] asks for a browser window without earlier sign-ins.
typedef OpenSignIn = Future<String> Function(
  Uri url,
  String callbackScheme, {
  bool fresh,
});

/// Who is signed in, and the way in and out.
class Session extends ChangeNotifier {
  Session({
    required this.api,
    required this.environment,
    required this.appVersion,
    required this.settings,
    required this._openSignIn,
    this.push,
    this._facebook,
  }) {
    api.onSignedOut = _sessionEnded;
  }

  final CrushApi api;
  final CrushEnvironment environment;
  final String appVersion;
  final AppSettings settings;
  final OpenSignIn _openSignIn;

  /// Null where there are no notifications, as in most tests.
  final Push? push;

  /// Null where the app can't ask the Facebook app.
  final FacebookApp? _facebook;

  /// What crush.lu is called at Facebook. Null unless this phone can sign in
  /// through the Facebook app.
  Json? _ourFacebookApp;
  bool get canAskFacebookApp => _ourFacebookApp != null;

  /// The website's sign-in buttons, in its order: 'luxid', 'google'. Empty where
  /// the server does not say.
  List<String> get signInWith => _signInWith;
  List<String> _signInWith = const [];

  SessionPhase _phase = SessionPhase.starting;
  SessionPhase get phase => _phase;

  /// How often another account took over. What was open belongs to the old one.
  int get takeovers => _takeovers;
  int _takeovers = 0;

  /// Where this phone gets a newer version. Null where nobody told us.
  Uri? storeUrl;

  /// Goes to the first tab. Set while the tabs are there.
  VoidCallback? showHome;

  /// The link that a visitor opened. It waits until they are signed in.
  String? wantedPath;

  /// Events whose payment page is open in the phone's browser.
  final openPayments = <int>{};

  /// After signing out, the next sign-in must not silently pick the same
  /// account from the browser again.
  bool _signedOutHere = false;

  Future<void> start() async {
    await settings.restore();
    await api.restore();
    final configured = _configure();
    if (!api.hasSession) {
      // The first page shows the sign-in buttons that it learns about here.
      await configured.timeout(const Duration(seconds: 3), onTimeout: () {});
    }
    if (_phase == SessionPhase.starting) {
      _set(api.hasSession ? SessionPhase.signedIn : SessionPhase.signedOut);
    }
    await configured;
  }

  Future<void> _configure() async {
    try {
      final config = await api.get('/api/app/v1/config/');
      if (config['storeUrl'] case final String url when url.isNotEmpty) {
        storeUrl = Uri.parse(url);
      }
      final minimum = config['minSupportedVersion'];
      if (minimum is String && isOlderVersion(appVersion, minimum)) {
        _set(SessionPhase.updateRequired);
      }
      if (config['signInWith'] case final List<dynamic> names) {
        _signInWith = names.whereType<String>().toList();
      }
      if (config['facebook'] case final Json ourApp
          when await _facebook?.isInstalled() ?? false) {
        _ourFacebookApp = ourApp;
      }
      notifyListeners();
    } on Exception {
      // Offline, or an older server: neither may lock a member out.
    }
  }

  /// Signs in through the browser, which shows crush.lu's sign-in page or goes
  /// straight to the [provider]'s.
  Future<bool> signIn({String? provider}) async {
    final pkce = Pkce.generate();
    final scheme = environment.callbackScheme;
    final url =
        Uri.parse('${api.origin}/api/mobile/${api.platform}/auth/handoff/')
            .replace(
              queryParameters: {
                'redirect_uri': '$scheme://auth',
                'code_challenge': pkce.challenge,
                'provider': ?provider,
                if (provider != null && _signedOutHere) 'anew': '1',
              },
            );
    // In a fresh window nobody is signed in to Google either, so there the server
    // asks Google for another choice of the account instead.
    final callback = await _openSignIn(
      url,
      scheme,
      fresh: _signedOutHere && provider == null,
    );
    final code = Uri.parse(callback).queryParameters['code'];
    if (code == null || code.isEmpty) {
      throw const ApiException(400, 'no_code');
    }
    await _welcome(
      await api.post('/api/app/v1/auth/exchange/', {
        'platform': api.platform,
        'code': code,
        'codeVerifier': pkce.verifier,
      }),
    );
    return true;
  }

  /// Returns false when the member changed their mind in the Facebook app.
  /// The server answers `use_browser` when only the browser can go on.
  Future<bool> signInWithFacebook() async {
    final token = await _facebook!.signIn(_ourFacebookApp!);
    if (token == null) return false;
    await _welcome(
      await api.post('/api/app/v1/auth/facebook/', {'accessToken': token}),
    );
    return true;
  }

  Future<void> _welcome(Json answer) async {
    if (answer['member'] case final Json member) {
      await settings.setCoach(Member.fromJson(member).isCoach);
    }
    _signedOutHere = false;
    _set(SessionPhase.signedIn);
  }

  Future<void> signOut() async {
    try {
      await api.post('/api/app/v1/auth/sign-out/');
    } on Exception {
      // Signing out on the phone must work without the server.
    }
    _signedOutHere = true;
    await leave();
  }

  void _sessionEnded() {
    if (_phase == SessionPhase.signedIn) leave();
  }

  /// The server has ended the session already. [toSignInAgain]: the browser's
  /// earlier sign-in does not count.
  Future<void> leave({bool toSignInAgain = false}) async {
    _signedOutHere = _signedOutHere || toSignInAgain;
    wantedPath = null;
    openPayments.clear();
    await api.forget();
    await settings.setCoach(false);
    await settings.save();
    _set(SessionPhase.signedOut);
  }

  /// The server has signed another account in: a coach plays a member.
  Future<void> becomeOther() async {
    openPayments.clear();
    await api.forgetCopies();
    await settings.setCoach(false);
    await settings.save();
    _takeovers++;
    notifyListeners();
    push?.register();
  }

  /// A one-time address that opens [path] signed in in the phone's browser.
  Future<Uri> signedInPage(String path) async {
    final data = await api.post('/api/app/v1/auth/web-session/', {
      'next': path,
    });
    return Uri.parse(data['url'] as String);
  }

  /// Keeps the tickets of coming events on the phone, so they open at the
  /// door without a network even if the member never looked at them before.
  Future<void> keepTickets(Iterable<Booking> bookings) async {
    for (final booking in bookings.where((b) => b.hasTicket)) {
      try {
        await api.load(ticketPath(booking.event.id), Ticket.fromJson);
      } on Exception {
        return;
      }
    }
  }

  void _set(SessionPhase phase) {
    if (_phase == phase) return;
    _phase = phase;
    notifyListeners();
    if (phase == SessionPhase.signedIn) push?.register();
  }
}

String ticketPath(int eventId) => '/api/app/v1/events/$eventId/ticket/';

/// Compares dotted version numbers; anything unreadable counts as current.
bool isOlderVersion(String version, String minimum) {
  List<int>? parts(String text) {
    final numbers = text.split(RegExp(r'[-+]')).first.split('.');
    final parsed = numbers.map(int.tryParse).toList();
    return parsed.contains(null) ? null : parsed.cast<int>();
  }

  final a = parts(version);
  final b = parts(minimum);
  if (a == null || b == null) return false;
  for (var i = 0; i < b.length; i++) {
    final mine = i < a.length ? a[i] : 0;
    if (mine != b[i]) return mine < b[i];
  }
  return false;
}
