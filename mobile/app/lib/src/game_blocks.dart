import 'dart:async';

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'code_camera.dart';
import 'links.dart';
import 'media_view.dart';
import 'scope.dart';
import 'screen_models.dart';
import 'theme.dart';

/// Blocks of a server screen to play with: a journey, the Advent calendar.

/// A picture under pieces that a tap takes away.
class PuzzleView extends StatelessWidget {
  const PuzzleView(this.puzzle, {super.key, required this.onOpen});

  static const _perRow = 4;

  final PuzzleBlock puzzle;

  /// Gets the number of a piece; null while one is on its way.
  final ValueChanged<int>? onOpen;

  @override
  Widget build(BuildContext context) => ClipRRect(
    borderRadius: BorderRadius.circular(16),
    child: AspectRatio(
      aspectRatio: 1,
      child: Stack(
        fit: StackFit.expand,
        children: [
          Image.network(
            puzzle.url,
            headers: context.session.api.photoHeaders(puzzle.url),
            fit: BoxFit.cover,
            excludeFromSemantics: true,
            errorBuilder: (_, _, _) => const MediaUnavailable(),
          ),
          GridView.count(
            crossAxisCount: _perRow,
            physics: const NeverScrollableScrollPhysics(),
            padding: EdgeInsets.zero,
            children: [
              for (final (index, isOpen) in puzzle.pieces.indexed)
                _piece(context, index, isOpen: isOpen),
            ],
          ),
        ],
      ),
    ),
  );

  Widget _piece(BuildContext context, int index, {required bool isOpen}) {
    final number = '${index + 1}';
    return Semantics(
      container: true,
      button: !isOpen,
      label: '$number. ${isOpen ? puzzle.openPiece : puzzle.piece}',
      excludeSemantics: true,
      onTap: isOpen || onOpen == null ? null : () => onOpen!(index),
      child: AnimatedOpacity(
        opacity: isOpen ? 0 : 1,
        duration: const Duration(milliseconds: 400),
        child: Padding(
          padding: const EdgeInsets.all(1),
          child: Material(
            color: Color.lerp(
              context.crush.gradient.first,
              context.crush.gradient.last,
              index / puzzle.pieces.length,
            ),
            child: InkWell(
              onTap: isOpen || onOpen == null ? null : () => onOpen!(index),
              child: Center(
                child: Text(
                  number,
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 20,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A grid of small squares.
class TilesView extends StatelessWidget {
  const TilesView(this.tiles, {super.key});

  final List<Tile> tiles;

  @override
  Widget build(BuildContext context) => GridView.extent(
    maxCrossAxisExtent: 110,
    mainAxisSpacing: 10,
    crossAxisSpacing: 10,
    shrinkWrap: true,
    physics: const NeverScrollableScrollPhysics(),
    padding: EdgeInsets.zero,
    children: [for (final tile in tiles) _TileView(tile)],
  );
}

class _TileView extends StatelessWidget {
  const _TileView(this.tile);

  final Tile tile;

  @override
  Widget build(BuildContext context) {
    final colors = context.crush;
    final path = tile.path;
    final isOpen = tile.tone == 'open';
    final foreground = isOpen
        ? Colors.white
        : (path == null ? colors.muted : null);
    return Semantics(
      label: tile.label.isEmpty ? null : tile.label,
      excludeSemantics: tile.label.isNotEmpty,
      button: path != null,
      onTap: path == null ? null : () => openPath(context, path),
      child: Material(
        color: isOpen ? colors.button : colors.card,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(14),
          side: BorderSide(
            color: tile.tone == 'done' ? colors.tone('success') : colors.border,
            width: tile.tone == 'done' ? 2 : 1,
          ),
        ),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: path == null ? null : () => openPath(context, path),
          child: Padding(
            padding: const EdgeInsets.all(8),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              spacing: 4,
              children: [
                FittedBox(
                  fit: BoxFit.scaleDown,
                  child: Text(
                    tile.title,
                    style: TextStyle(
                      fontSize: 22,
                      fontWeight: FontWeight.w700,
                      color: foreground,
                    ),
                  ),
                ),
                if (tile.text.isNotEmpty)
                  Flexible(
                    child: Text(
                      tile.text,
                      textAlign: TextAlign.center,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontSize: 11, color: foreground),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// The camera on a server screen. Each code goes to the server once.
class ScannerView extends StatefulWidget {
  const ScannerView({super.key, required this.onCode, required this.isBusy});

  final ValueChanged<String> onCode;
  final bool isBusy;

  @override
  State<ScannerView> createState() => _ScannerViewState();
}

class _ScannerViewState extends State<ScannerView> {
  /// The camera reports a code again and again while it is there.
  String? _seen;
  Timer? _forget;

  @override
  void didUpdateWidget(ScannerView oldWidget) {
    super.didUpdateWidget(oldWidget);
    // It reports nothing while the last code is on its way.
    if (oldWidget.isBusy && !widget.isBusy) _forgetSoon();
  }

  @override
  void dispose() {
    _forget?.cancel();
    super.dispose();
  }

  /// The same code counts once more after it was gone for a while.
  void _forgetSoon() {
    _forget?.cancel();
    _forget = Timer(const Duration(seconds: 3), () => _seen = null);
  }

  void _onCodes(List<String> codes) {
    _forgetSoon();
    if (codes.first == _seen) return;
    _seen = codes.first;
    HapticFeedback.mediumImpact();
    widget.onCode(codes.first);
  }

  @override
  Widget build(BuildContext context) =>
      CodeCamera(onCodes: _onCodes, isBusy: widget.isBusy);
}
