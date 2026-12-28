import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../code_camera.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';

final _stationCode = RegExp(
  r'/cache/qr/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}/?$',
  caseSensitive: false,
);

/// Reads the QR code at a station of a hunt, or the short code below it.
class ScannerPage extends StatefulWidget {
  const ScannerPage({super.key, required this.onCode});

  /// True when crush.lu knows the code: this page closes then.
  final Future<bool> Function(String code) onCode;

  @override
  State<ScannerPage> createState() => _ScannerPageState();
}

class _ScannerPageState extends State<ScannerPage> {
  final _typed = TextEditingController();
  bool _isSending = false;

  /// What the camera saw is another QR code.
  bool _isOther = false;

  /// Seen and refused, so that it is not sent again and again.
  String? _refused;

  @override
  void dispose() {
    _typed.dispose();
    super.dispose();
  }

  void _onCodes(List<String> codes) {
    final code = codes.where(_stationCode.hasMatch).firstOrNull;
    if (_isOther != (code == null)) setState(() => _isOther = code == null);
    if (code != null && code != _refused) _send(code);
  }

  Future<void> _send(String code) async {
    if (_isSending || code.trim().isEmpty) return;
    setState(() => _isSending = true);
    HapticFeedback.mediumImpact();
    final isKnown = await widget.onCode(code.trim());
    if (!mounted) return;
    if (isKnown) {
      // The hunt may have closed this page already.
      if (ModalRoute.of(context)!.isCurrent) Navigator.of(context).pop();
    } else {
      setState(() {
        _isSending = false;
        _refused = code;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return CrushScaffold(
      title: l10n.scanTitle,
      body: ListView(
        padding: const EdgeInsets.fromLTRB(16, 20, 16, 32),
        children: [
          Text(
            l10n.scanText,
            textAlign: TextAlign.center,
            style: const TextStyle(height: 1.45),
          ),
          const SizedBox(height: 16),
          CodeCamera(onCodes: _onCodes, isBusy: _isSending),
          if (_isOther)
            Semantics(
              liveRegion: true,
              child: Text(
                l10n.scanOther,
                textAlign: TextAlign.center,
                style: TextStyle(color: context.crush.warning),
              ),
            ),
          const SizedBox(height: 20),
          Text(l10n.scanTyped, style: TextStyle(color: context.crush.muted)),
          const SizedBox(height: 10),
          CodeField(
            controller: _typed,
            label: l10n.scanExample,
            button: l10n.scanSend,
            onSubmit: _isSending ? null : _send,
          ),
        ],
      ),
    );
  }
}

/// A short code in capital letters with its button.
class CodeField extends StatelessWidget {
  const CodeField({
    super.key,
    required this.controller,
    required this.label,
    required this.button,
    required this.onSubmit,
  });

  final TextEditingController controller;
  final String label;
  final String button;
  final ValueChanged<String>? onSubmit;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    spacing: 10,
    children: [
      TextField(
        controller: controller,
        autocorrect: false,
        enableSuggestions: false,
        textCapitalization: TextCapitalization.characters,
        textInputAction: TextInputAction.done,
        onSubmitted: onSubmit,
        style: const TextStyle(fontSize: 18, letterSpacing: 3),
        decoration: InputDecoration(
          labelText: label,
          border: const OutlineInputBorder(),
        ),
      ),
      OutlinedButton(
        onPressed: onSubmit == null ? null : () => onSubmit!(controller.text),
        child: Text(button),
      ),
    ],
  );
}
