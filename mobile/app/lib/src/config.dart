import 'dart:io' show Platform;

import 'package:flutter/services.dart' show appFlavor;

/// Which crush.lu this build talks to. Set by `--flavor`; without one the
/// build is a staging build (`default-flavor` in pubspec.yaml), so a forgotten
/// flag never touches real members.
enum CrushEnvironment {
  production('https://crush.lu', 'crushlu'),
  staging('https://test.crush.lu', 'crushlustaging', 'crushluiosstaging'),

  /// Android emulator against `manage.py runserver`.
  local('http://10.0.2.2:8000', 'crushlulocal');

  const CrushEnvironment(this.origin, this._scheme, [this._iosScheme]);

  final String origin;
  final String _scheme;
  final String? _iosScheme;

  /// The private scheme that brings the sign-in code back from the browser.
  /// The staging apps for Android and iPhone use different ones.
  String get callbackScheme => Platform.isIOS ? _iosScheme ?? _scheme : _scheme;

  /// Decided while compiling, so the other addresses are not even part of the
  /// finished app. `crush-app.yml` checks that.
  static const current = appFlavor == 'production'
      ? production
      : appFlavor == 'local'
      ? local
      : staging;
}

/// "ios" or "android", as the server names them.
String get crushPlatform => Platform.isIOS ? 'ios' : 'android';

/// Tokens the server reads to treat a request as coming from the app
/// (`crush_lu/ios_app_utils.py`). `CrushMember` tells it apart from the older
/// apps, which only show the website: pages leave out their own bars, and the
/// phone gets chat alerts.
String crushUserAgent(String version) {
  final shell = Platform.isIOS ? 'CrushLUApp' : 'CrushLUAndroid';
  return '$shell/$version CrushMember/$version';
}
