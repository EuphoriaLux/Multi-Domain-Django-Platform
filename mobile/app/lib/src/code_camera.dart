import 'package:material_ui/material_ui.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import 'scope.dart';

/// The camera, looking for QR codes.
class CodeCamera extends StatefulWidget {
  const CodeCamera({super.key, required this.onCodes, required this.isBusy});

  /// What the camera sees, again and again.
  final ValueChanged<List<String>> onCodes;

  /// A code is on its way to the server.
  final bool isBusy;

  @override
  State<CodeCamera> createState() => _CodeCameraState();
}

class _CodeCameraState extends State<CodeCamera> {
  final _camera = MobileScannerController(
    formats: const [BarcodeFormat.qrCode],
  );

  @override
  void dispose() {
    _camera.dispose();
    super.dispose();
  }

  void _onDetect(BarcodeCapture capture) {
    final codes = [for (final code in capture.barcodes) ?code.rawValue];
    if (codes.isNotEmpty && !widget.isBusy) widget.onCodes(codes);
  }

  @override
  Widget build(BuildContext context) => Column(
    spacing: 12,
    children: [
      ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 360),
        child: AspectRatio(
          aspectRatio: 1,
          child: ClipRRect(
            borderRadius: BorderRadius.circular(20),
            child: Stack(
              fit: StackFit.expand,
              children: [
                MobileScanner(
                  controller: _camera,
                  onDetect: _onDetect,
                  placeholderBuilder: (_) =>
                      const ColoredBox(color: Colors.black),
                  errorBuilder: _problem,
                ),
                const _Frame(),
                if (widget.isBusy)
                  const ColoredBox(
                    color: Colors.black54,
                    child: Center(
                      child: CircularProgressIndicator(color: Colors.white),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ),
      _flash(context),
    ],
  );

  Widget _problem(BuildContext context, MobileScannerException error) {
    final l10n = context.l10n;
    return ColoredBox(
      color: Colors.black,
      child: Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Text(
            error.errorCode == MobileScannerErrorCode.permissionDenied
                ? l10n.cameraDenied
                : l10n.scanNoCamera,
            textAlign: TextAlign.center,
            style: const TextStyle(color: Colors.white, height: 1.45),
          ),
        ),
      ),
    );
  }

  Widget _flash(BuildContext context) => ValueListenableBuilder(
    valueListenable: _camera,
    builder: (context, camera, _) => switch (camera.torchState) {
      TorchState.unavailable => const SizedBox.shrink(),
      final torch => TextButton.icon(
        onPressed: _camera.toggleTorch,
        icon: Icon(torch == TorchState.on ? Icons.flash_off : Icons.flash_on),
        label: Text(
          torch == TorchState.on ? context.l10n.flashOff : context.l10n.flashOn,
        ),
      ),
    },
  );
}

class _Frame extends StatelessWidget {
  const _Frame();

  @override
  Widget build(BuildContext context) => FractionallySizedBox(
    widthFactor: 0.7,
    heightFactor: 0.7,
    child: DecoratedBox(
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Colors.white, width: 3),
      ),
    ),
  );
}
