import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'scope.dart';
import 'theme.dart';

/// Saves changes shortly after they are made, one request at a time. What
/// could not be saved goes along with the next change.
class Autosave extends ChangeNotifier {
  Autosave(this._send);

  final Future<void> Function(Json changes) _send;
  static const _pause = Duration(milliseconds: 600);

  Json _waiting = {};
  Timer? _timer;
  bool _isSending = false;
  bool _isDisposed = false;
  bool _hasSaved = false;

  Object? get error => _error;
  Object? _error;

  bool get isSaving => _isSending || (_timer?.isActive ?? false);
  bool get hasSaved => _hasSaved;

  void change(Json fields) {
    _waiting.addAll(fields);
    _error = null;
    _timer?.cancel();
    _timer = Timer(_pause, flush);
    notifyListeners();
  }

  /// Saves now what is still waiting.
  Future<void> flush() async {
    _timer?.cancel();
    if (_isSending || _waiting.isEmpty) return;
    final sent = _waiting;
    _waiting = {};
    _isSending = true;
    _error = null;
    notifyListeners();
    try {
      await _send(sent);
      _hasSaved = true;
    } on Exception catch (error) {
      _error = error;
      _waiting = {...sent, ..._waiting};
    }
    _isSending = false;
    notifyListeners();
    if (_error == null && !(_timer?.isActive ?? false)) await flush();
  }

  @override
  void notifyListeners() {
    if (!_isDisposed) super.notifyListeners();
  }

  /// Leaving the screen saves the last change.
  @override
  void dispose() {
    _isDisposed = true;
    flush();
    super.dispose();
  }
}

/// Says above a form whether the changes have arrived.
class SaveStatus extends StatelessWidget {
  const SaveStatus(this.autosave, {super.key});

  final Autosave autosave;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: autosave,
    builder: (context, _) {
      final l10n = context.l10n;
      final colors = context.crush;
      final error = autosave.error;
      final (icon, text, color) = switch (error) {
        OfflineException() => (Icons.cloud_off, l10n.notSaved, colors.danger),
        ApiException(:final message) => (
          Icons.error_outline,
          message ?? l10n.somethingWrong,
          colors.danger,
        ),
        _ when autosave.isSaving => (Icons.sync, l10n.saving, colors.muted),
        _ when autosave.hasSaved => (Icons.check, l10n.saved, colors.success),
        _ => (Icons.check, l10n.savesItself, colors.muted),
      };
      return Material(
        color: colors.bar,
        child: ListTile(
          dense: true,
          leading: Icon(icon, size: 18, color: color),
          horizontalTitleGap: 8,
          minLeadingWidth: 18,
          title: Semantics(
            liveRegion: true,
            child: Text(text, style: TextStyle(fontSize: 13, color: color)),
          ),
          trailing: error is OfflineException
              ? TextButton(
                  onPressed: autosave.flush,
                  child: Text(l10n.tryAgain),
                )
              : null,
        ),
      );
    },
  );
}
