import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:permission_handler_platform_interface/permission_handler_platform_interface.dart';
import 'package:url_launcher/url_launcher.dart';

import 'api.dart';

enum PushPermission {
  on,

  /// The member has not decided yet: the phone would ask.
  canAsk,

  /// Turned off. Only the phone's settings can change that.
  off,
}

/// Notifications: asking for them, telling crush.lu where to send them, and
/// opening what a tapped one points to.
///
/// The native half is in `MainActivity.kt` and `AppDelegate.swift`. Android
/// gets its messages through Firebase, the iPhone straight from Apple.
class Push {
  Push(this._api, this._store, this._package) {
    _phone.setMethodCallHandler((call) async {
      if (call.method == 'opened') onOpened?.call(call.arguments as String);
    });
  }

  static const _phone = MethodChannel('lu.crush.app/push');
  static const _laterKey = 'push:asked';
  static const _askAgainAfter = Duration(days: 30);

  final CrushApi _api;
  final KeyValueStore _store;
  final PackageInfo _package;

  /// Called with the crush.lu address behind a tapped notification.
  void Function(String link)? onOpened;

  bool get _isIPhone => _api.platform == 'ios';

  Future<PushPermission> permission() async => _isIPhone
      ? _fromIPhone(await _phone.invokeMethod<String>('permission'))
      : _fromAndroid(
          await PermissionHandlerPlatform.instance.checkPermissionStatus(
            Permission.notification,
          ),
        );

  static PushPermission _fromIPhone(String? answer) =>
      PushPermission.values.asNameMap()[answer] ?? PushPermission.off;

  static PushPermission _fromAndroid(PermissionStatus? status) =>
      switch (status) {
        PermissionStatus.granted => PushPermission.on,
        PermissionStatus.denied => PushPermission.canAsk,
        _ => PushPermission.off,
      };

  /// Whether the home screen should offer notifications now.
  Future<bool> shouldOffer() async {
    final asked = DateTime.tryParse(await _store.read(_laterKey) ?? '');
    if (asked != null && DateTime.now().difference(asked) < _askAgainAfter) {
      return false;
    }
    return await permission() == PushPermission.canAsk;
  }

  /// "Not now": leave the member in peace for a while.
  Future<void> later() =>
      _store.write(_laterKey, DateTime.now().toIso8601String());

  /// Lets the phone ask the member.
  Future<void> ask() async {
    await later();
    if (_isIPhone) {
      await _phone.invokeMethod<String>('ask');
    } else {
      await PermissionHandlerPlatform.instance.requestPermissions([
        Permission.notification,
      ]);
    }
    await register();
  }

  /// Where the member can change their mind about [PushPermission.off].
  Future<void> openSettings() async {
    if (_isIPhone) {
      await launchUrl(Uri.parse('app-settings:'));
    } else {
      await PermissionHandlerPlatform.instance.openAppSettings();
    }
  }

  /// Tells crush.lu about this phone. Runs on every start, because the
  /// address of a phone can change. Signing out takes it back
  /// (`sign_out` in `crush_lu/api_member_app.py`).
  Future<void> register() async {
    try {
      if (!_api.hasSession || await permission() != PushPermission.on) return;
      final token = await _phone.invokeMethod<String>('token');
      if (token == null || !_api.hasSession) return;
      await _api.post('/api/mobile/${_api.platform}/devices/register/', {
        if (_isIPhone) ...{
          'deviceToken': token,
          'bundleId': _package.packageName,
          'environment': kDebugMode ? 'sandbox' : 'production',
        } else ...{
          'registrationToken': token,
          'packageName': _package.packageName,
        },
        'appVersion': _package.version,
        'appBuild': _package.buildNumber,
      });
    } on Exception catch (error) {
      // No network, or no Google Play services. The next start tries again.
      debugPrint('Not registered for notifications: $error');
    }
  }

  /// The address behind the notification that started the app, if one did.
  /// From then on the phone reports taps through [onOpened].
  Future<String?> openedLink() async {
    try {
      return await _phone.invokeMethod<String>('openedLink');
    } on Exception {
      return null;
    }
  }
}
