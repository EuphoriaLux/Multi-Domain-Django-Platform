import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'api.dart';

/// Keychain on iPhone, a Keystore-encrypted file on Android. Never leaves the
/// device (no iCloud sync, no Android backup).
class SecureStore implements KeyValueStore {
  static const _storage = FlutterSecureStorage(
    iOptions: IOSOptions(
      accessibility: KeychainAccessibility.first_unlock_this_device,
    ),
  );

  @override
  Future<String?> read(String key) async {
    try {
      return await _storage.read(key: key);
    } on Exception {
      // The key store can lose its key, for example after a restore to a new
      // phone. Start signed out instead of failing on every launch.
      await _storage.deleteAll();
      return null;
    }
  }

  @override
  Future<void> write(String key, String value) =>
      _storage.write(key: key, value: value);

  @override
  Future<void> delete(String key) => _storage.delete(key: key);

  @override
  Future<void> clear() => _storage.deleteAll();
}
