import 'package:material_ui/material_ui.dart';

import 'media_view.dart';
import 'scope.dart';
import 'screen_models.dart';
import 'theme.dart';

/// A photo with the point that every crop of it keeps, and those crops. A tap
/// on the photo or a drag of the ring moves the point.
class FramingView extends StatefulWidget {
  const FramingView(
    this.photo, {
    super.key,
    required this.onSave,
    required this.onReset,
  });

  final FramingBlock photo;

  /// Null while something is being sent.
  final ValueChanged<PhotoPoint>? onSave;
  final VoidCallback? onReset;

  @override
  State<FramingView> createState() => _FramingViewState();
}

class _FramingViewState extends State<FramingView> {
  static const _ring = 44.0;

  /// Where the ring is now; null: where the server has it.
  PhotoPoint? _moved;

  PhotoPoint get _point => _moved ?? widget.photo.focus;

  @override
  void didUpdateWidget(FramingView old) {
    super.didUpdateWidget(old);
    if (old.photo != widget.photo) _moved = null;
  }

  void _place(PhotoPoint point) {
    setState(() => _moved = point);
    widget.onSave?.call(point);
  }

  void _drag(Offset by, Size size) => setState(
    () => _moved = (
      x: (_point.x + by.dx / size.width * 100).clamp(0, 100),
      y: (_point.y + by.dy / size.height * 100).clamp(0, 100),
    ),
  );

  void _drop() {
    if (_moved case final point?) widget.onSave?.call(point);
  }

  @override
  Widget build(BuildContext context) {
    final photo = widget.photo;
    final reset = photo.reset;
    final quiet = TextStyle(fontSize: 13, color: context.crush.muted);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 12,
      children: [
        Center(
          child: ClipRRect(
            borderRadius: BorderRadius.circular(16),
            child: Stack(
              children: [
                PictureView(photo.url, label: photo.text),
                Positioned.fill(child: LayoutBuilder(builder: _pointer)),
              ],
            ),
          ),
        ),
        Text(photo.help, style: quiet),
        Wrap(
          spacing: 8,
          runSpacing: 4,
          children: [
            for (final (label, focus) in photo.presets)
              ActionChip(
                label: Text(label),
                onPressed: widget.onSave == null ? null : () => _place(focus),
              ),
          ],
        ),
        Wrap(
          spacing: 16,
          runSpacing: 12,
          crossAxisAlignment: WrapCrossAlignment.end,
          children: [
            for (final crop in photo.crops)
              Column(
                mainAxisSize: MainAxisSize.min,
                spacing: 4,
                children: [
                  _crop(crop),
                  Text(crop.label, style: quiet),
                ],
              ),
          ],
        ),
        if (reset != null)
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: TextButton(
              onPressed: widget.onReset,
              child: Text(reset.button),
            ),
          ),
      ],
    );
  }

  Widget _pointer(BuildContext context, BoxConstraints constraints) {
    final size = constraints.biggest;
    void drag(DragUpdateDetails details) => _drag(details.delta, size);
    void drop(DragEndDetails _) => _drop();
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTapUp: widget.onSave == null
          ? null
          : (tap) => _place((
              x: (tap.localPosition.dx / size.width * 100).clamp(0, 100),
              y: (tap.localPosition.dy / size.height * 100).clamp(0, 100),
            )),
      child: Stack(
        clipBehavior: Clip.none,
        children: [
          Positioned(
            left: size.width * _point.x / 100 - _ring / 2,
            top: size.height * _point.y / 100 - _ring / 2,
            // Both directions, so that the page does not scroll instead.
            child: GestureDetector(
              onVerticalDragUpdate: drag,
              onVerticalDragEnd: drop,
              onHorizontalDragUpdate: drag,
              onHorizontalDragEnd: drop,
              child: Container(
                width: _ring,
                height: _ring,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  color: Colors.white.withValues(alpha: 0.25),
                  border: Border.all(color: Colors.white, width: 3),
                  boxShadow: const [
                    BoxShadow(color: Colors.black54, blurRadius: 4),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _crop(PhotoCrop crop) => ClipRRect(
    borderRadius: BorderRadius.circular(crop.isRound ? crop.width : 14),
    child: Image.network(
      widget.photo.url,
      headers: context.session.api.photoHeaders(widget.photo.url),
      width: crop.width,
      height: crop.width / crop.ratio,
      fit: BoxFit.cover,
      alignment: Alignment(_point.x / 50 - 1, _point.y / 50 - 1),
      excludeFromSemantics: true,
      errorBuilder: (_, _, _) =>
          SizedBox(width: crop.width, height: crop.width / crop.ratio),
    ),
  );
}
