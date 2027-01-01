import 'dart:io' show Platform;

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_web_auth_2/flutter_web_auth_2.dart';
import 'package:material_ui/material_ui.dart';
import 'package:package_info_plus/package_info_plus.dart';

import 'src/api.dart';
import 'src/app.dart';
import 'src/app_settings.dart';
import 'src/config.dart';
import 'src/crash_reports.dart';
import 'src/facebook_app.dart';
import 'src/push.dart';
import 'src/secure_store.dart';
import 'src/session.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);

  final environment = CrushEnvironment.current;
  final package = await PackageInfo.fromPlatform();
  final version = package.version;
  final store = SecureStore();
  final api = CrushApi(
    origin: environment.origin,
    platform: crushPlatform,
    userAgent: crushUserAgent(version),
    store: store,
  );
  if (kReleaseMode) {
    CrashReports(
      api,
      version: '$version+${package.buildNumber}',
      system: Platform.operatingSystemVersion,
    ).listen();
  }
  final session = Session(
    environment: environment,
    appVersion: version,
    settings: AppSettings(store),
    api: api,
    openSignIn: (url, scheme, {fresh = false}) => FlutterWebAuth2.authenticate(
      url: '$url',
      callbackUrlScheme: scheme,
      options: FlutterWebAuth2Options(preferEphemeral: fresh),
    ),
    push: Push(api, store, package),
    facebook: Platform.isAndroid ? const FacebookApp() : null,
  );
  runApp(CrushApp(session: session));
}
