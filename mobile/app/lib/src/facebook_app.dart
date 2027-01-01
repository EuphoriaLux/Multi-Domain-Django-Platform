import 'package:flutter/services.dart';

import 'api.dart';

/// Signing in through the Facebook app, which knows the member already. The
/// native half is `FacebookSignIn.kt`; there is none for the iPhone.
class FacebookApp {
  const FacebookApp();

  static const _phone = MethodChannel('lu.crush.app/facebook');

  /// Without the Facebook app there is nothing to gain over the browser.
  Future<bool> isInstalled() async =>
      await _phone.invokeMethod<bool>('isInstalled') ?? false;

  /// Facebook's token for crush.lu, or null if the member changed their mind.
  /// [ourApp] is what crush.lu is called at Facebook.
  Future<String?> signIn(Json ourApp) => _phone.invokeMethod('signIn', ourApp);
}
