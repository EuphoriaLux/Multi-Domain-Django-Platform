import 'package:material_ui/material_ui.dart';

import 'api.dart' show KeyValueStore;

/// What this phone keeps about how the app looks: the member's choice of the
/// language and the colours, and whether a coach is signed in.
class AppSettings extends ChangeNotifier {
  AppSettings(this._store);

  static const _languageKey = 'setting:language';
  static const _themeKey = 'setting:theme';
  static const _coachKey = 'setting:coach';

  /// Each in its own words, so that everyone finds theirs.
  static const languages = {'en': 'English', 'de': 'Deutsch', 'fr': 'Français'};

  final KeyValueStore _store;

  /// Null: the phone's.
  String? get language => _language;
  String? _language;

  ThemeMode get theme => _theme;
  ThemeMode _theme = ThemeMode.system;

  /// The app starts with the coaches' tab.
  bool get isCoach => _isCoach;
  bool _isCoach = false;

  Future<void> restore() async {
    final language = await _store.read(_languageKey);
    _language = languages.containsKey(language) ? language : null;
    _theme =
        ThemeMode.values.asNameMap()[await _store.read(_themeKey)] ??
        ThemeMode.system;
    _isCoach = await _store.read(_coachKey) != null;
    notifyListeners();
  }

  Future<void> setLanguage(String language) {
    _language = language;
    notifyListeners();
    return save();
  }

  Future<void> setTheme(ThemeMode theme) {
    _theme = theme;
    notifyListeners();
    return save();
  }

  Future<void> setCoach(bool isCoach) async {
    if (isCoach == _isCoach) return;
    _isCoach = isCoach;
    notifyListeners();
    if (isCoach) {
      await _store.write(_coachKey, 'yes');
    } else {
      await _store.delete(_coachKey);
    }
  }

  /// Also after signing out, which empties the store.
  Future<void> save() async {
    if (_language case final language?) {
      await _store.write(_languageKey, language);
    }
    if (_theme != ThemeMode.system) {
      await _store.write(_themeKey, _theme.name);
    } else {
      await _store.delete(_themeKey);
    }
  }
}
