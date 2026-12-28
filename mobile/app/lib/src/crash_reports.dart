import 'dart:async';
import 'dart:io' show IOException;

import 'package:flutter/foundation.dart';
import 'package:flutter/painting.dart' show NetworkImageLoadException;
import 'package:flutter/services.dart';
import 'package:http/http.dart' show ClientException;

import 'api.dart';

/// Tells crush.lu when something in the app fails, so that it can be mended:
/// `crash` in `crush_lu/api_member_app.py` writes it into the server's log.
///
/// A report names the mistake and the place in the app's code. It leaves out
/// words that may come from a member. What fails below Dart, in Android itself,
/// is in the Play Console.
class CrashReports {
  CrashReports(this._api, {required this.version, required this.system});

  static const _path = '/api/app/v1/crash/';

  /// A mistake in something that is drawn again and again must not flood us.
  static const _mostPerStart = 5;

  final CrushApi _api;
  final String version;

  /// The version of Android or iOS.
  final String system;

  final _reported = <String>{};

  /// From now on, whatever nobody else has caught is reported.
  void listen() {
    final show = FlutterError.onError;
    FlutterError.onError = (details) {
      show?.call(details);
      if (!details.silent) unawaited(report(details.exception, details.stack));
    };
    PlatformDispatcher.instance.onError = (error, stack) {
      unawaited(report(error, stack));
      // Leaves the rest as it would be without us.
      return false;
    };
  }

  Future<void> report(Object error, StackTrace? stack) async {
    if (_isTheNetwork(error)) return;
    final place = '${error.runtimeType}\n$stack';
    if (_reported.length >= _mostPerStart || !_reported.add(place)) return;
    try {
      await _api.post(_path, {
        'error': '${error.runtimeType}',
        'message': ?_words(error),
        'stack': '${stack ?? ''}',
        'version': version,
        'system': system,
      });
    } on Exception {
      // No network, or an older server. The app goes on without.
    }
  }

  static bool _isTheNetwork(Object error) =>
      error is OfflineException ||
      error is IOException ||
      error is ClientException ||
      error is TimeoutException ||
      error is NetworkImageLoadException;

  static String? _words(Object error) => switch (error) {
    ApiException() || RangeError() => '$error',
    PlatformException(:final code) => code,
    // Repeats the value, which may be something the member wrote.
    ArgumentError() => null,
    Error() => '$error'.split('\n').first,
    _ => null,
  };
}
