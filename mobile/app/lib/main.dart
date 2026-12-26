import 'package:flutter/services.dart';
import 'package:flutter_web_auth_2/flutter_web_auth_2.dart';
import 'package:material_ui/material_ui.dart';
import 'package:package_info_plus/package_info_plus.dart';

import 'src/api.dart';
import 'src/app.dart';
import 'src/config.dart';
import 'src/secure_store.dart';
import 'src/session.dart';
import 'src/web_page.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);

  final environment = CrushEnvironment.current;
  final version = (await PackageInfo.fromPlatform()).version;
  final session = Session(
    environment: environment,
    appVersion: version,
    api: CrushApi(
      origin: environment.origin,
      platform: crushPlatform,
      userAgent: crushUserAgent(version),
      store: SecureStore(),
    ),
    openSignIn: (url, scheme, {fresh = false}) => FlutterWebAuth2.authenticate(
      url: '$url',
      callbackUrlScheme: scheme,
      options: FlutterWebAuth2Options(preferEphemeral: fresh),
    ),
    clearPages: PageSession.clear,
  );
  runApp(CrushApp(session: session));
}
