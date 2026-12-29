import 'dart:convert';
import 'dart:math';

import 'package:crypto/crypto.dart';

/// Proof that the app that swaps the sign-in code is the one that asked for
/// it (RFC 7636, S256). Another app can catch the callback address, but it
/// never sees [verifier].
class Pkce {
  Pkce._(this.verifier);

  factory Pkce.generate([Random? random]) {
    final source = random ?? Random.secure();
    final bytes = List<int>.generate(48, (_) => source.nextInt(256));
    return Pkce._(base64UrlEncode(bytes).replaceAll('=', ''));
  }

  final String verifier;

  String get challenge =>
      base64UrlEncode(sha256.convert(ascii.encode(verifier)).bytes)
          .replaceAll('=', '');
}
