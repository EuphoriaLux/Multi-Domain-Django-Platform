import 'package:flutter/physics.dart';
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'scope.dart';
import 'theme.dart';

/// A yes/no question to swipe: right for yes, left for no. The buttons below
/// do the same.
class SwipeCard extends StatefulWidget {
  const SwipeCard({
    super.key,
    required this.question,
    this.next,
    required this.onAnswer,
  });

  final String question;

  /// Waits behind the card.
  final String? next;
  final ValueChanged<bool> onAnswer;

  @override
  State<SwipeCard> createState() => _SwipeCardState();
}

class _SwipeCardState extends State<SwipeCard>
    with SingleTickerProviderStateMixin {
  static const _height = 150.0;

  /// How far the card is from the middle, in pixels.
  late final _offset = AnimationController.unbounded(vsync: this);
  bool _leaving = false;

  @override
  void dispose() {
    _offset.dispose();
    super.dispose();
  }

  void _drag(DragUpdateDetails details) {
    if (!_leaving) _offset.value += details.primaryDelta!;
  }

  void _release(DragEndDetails details) {
    if (_leaving) return;
    final speed = details.velocity.pixelsPerSecond.dx;
    final far = _offset.value.abs() > context.size!.width * 0.28;
    final flung = speed.abs() > 700 && speed.sign == _offset.value.sign;
    if (far || flung) {
      _answer(_offset.value > 0);
    } else {
      _offset.animateWith(
        SpringSimulation(
          SpringDescription.withDampingRatio(mass: 1, stiffness: 400),
          _offset.value,
          0,
          speed,
          snapToEnd: true,
        ),
      );
    }
  }

  Future<void> _answer(bool yes) async {
    if (_leaving) return;
    _leaving = true;
    HapticFeedback.lightImpact();
    if (!MediaQuery.disableAnimationsOf(context)) {
      final out = MediaQuery.sizeOf(context).width * 1.3;
      await _offset.animateTo(
        yes ? out : -out,
        duration: const Duration(milliseconds: 220),
        curve: Curves.easeOut,
      );
    }
    if (!mounted) return;
    _leaving = false;
    _offset.value = 0;
    widget.onAnswer(yes);
  }

  Widget _face(String text, {Color? tint, double strength = 0}) => Container(
    height: _height,
    alignment: Alignment.center,
    padding: const EdgeInsets.all(20),
    decoration: BoxDecoration(
      borderRadius: BorderRadius.circular(20),
      color: tint == null
          ? context.crush.card
          : Color.lerp(context.crush.card, tint, strength * 0.25),
      border: Border.all(
        width: 1.5,
        color: tint == null
            ? context.crush.border
            : Color.lerp(context.crush.border, tint, strength)!,
      ),
    ),
    child: SingleChildScrollView(
      child: Text(
        text,
        textAlign: TextAlign.center,
        style: context.headline(22),
      ),
    ),
  );

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final yes = context.crush.success, no = context.crush.danger;
    return Column(
      spacing: 14,
      children: [
        SizedBox(
          height: _height + 10,
          child: AnimatedBuilder(
            animation: _offset,
            builder: (context, _) {
              final offset = _offset.value;
              final strength = (offset.abs() / 120).clamp(0.0, 1.0);
              return Stack(
                clipBehavior: Clip.none,
                children: [
                  if (widget.next case final next?)
                    Positioned.fill(
                      top: 10 - 10 * strength,
                      bottom: null,
                      child: Transform.scale(
                        scale: 0.95 + 0.05 * strength,
                        child: ExcludeSemantics(
                          // Readable only once it is in front.
                          child: Opacity(
                            opacity: 0.35 + 0.65 * strength,
                            child: _face(next),
                          ),
                        ),
                      ),
                    ),
                  Positioned.fill(
                    bottom: null,
                    child: GestureDetector(
                      onHorizontalDragUpdate: _drag,
                      onHorizontalDragEnd: _release,
                      child: Transform.translate(
                        offset: Offset(offset, 0),
                        child: Transform.rotate(
                          angle: offset / 1400,
                          child: _face(
                            widget.question,
                            tint: offset == 0
                                ? null
                                : offset > 0
                                ? yes
                                : no,
                            strength: strength,
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              );
            },
          ),
        ),
        Row(
          spacing: 12,
          children: [
            Expanded(
              child: OutlinedButton.icon(
                onPressed: () => _answer(false),
                icon: const Icon(Icons.close),
                label: Text(l10n.no),
              ),
            ),
            Expanded(
              child: FilledButton.icon(
                onPressed: () => _answer(true),
                icon: const Icon(Icons.check),
                label: Text(l10n.yes),
              ),
            ),
          ],
        ),
      ],
    );
  }
}
