import 'package:flutter/physics.dart';
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'scope.dart';
import 'theme.dart';

/// A card to swipe: right for yes, left for no. [layout] puts it on the page
/// together with buttons that do the same.
class SwipeStack extends StatefulWidget {
  const SwipeStack({
    super.key,
    required this.height,
    required this.front,
    this.next,
    required this.onAnswer,
    required this.layout,
  });

  /// The height of a card.
  final double height;

  /// The card. It leans from 0 to 1 on its way to a yes, to -1 for a no.
  final Widget Function(double lean) front;

  /// Waits behind the card.
  final Widget? next;
  final ValueChanged<bool> onAnswer;
  final Widget Function(Widget cards, ValueChanged<bool> answer) layout;

  @override
  State<SwipeStack> createState() => _SwipeStackState();
}

class _SwipeStackState extends State<SwipeStack>
    with SingleTickerProviderStateMixin {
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

  @override
  Widget build(BuildContext context) => widget.layout(
    SizedBox(
      height: widget.height + 10,
      child: AnimatedBuilder(
        animation: _offset,
        builder: (context, _) {
          final offset = _offset.value;
          final lean = (offset / 120).clamp(-1.0, 1.0);
          final strength = lean.abs();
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
                        child: next,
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
                      child: widget.front(lean),
                    ),
                  ),
                ),
              ),
            ],
          );
        },
      ),
    ),
    _answer,
  );
}

/// The answer that a card leans to, across its corner. Belongs in a [Stack].
class SwipeStamp extends StatelessWidget {
  const SwipeStamp(this.lean, {super.key, required this.yes, required this.no});

  final double lean;
  final String yes;
  final String no;

  @override
  Widget build(BuildContext context) {
    final isYes = lean > 0;
    final color = isYes ? CrushColors.dark.success : CrushColors.dark.danger;
    return Positioned(
      top: 24,
      left: isYes ? 20 : null,
      right: isYes ? null : 20,
      child: Opacity(
        opacity: lean.abs(),
        child: ExcludeSemantics(
          child: Transform.rotate(
            angle: isYes ? -0.2 : 0.2,
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
              decoration: BoxDecoration(
                color: Colors.black54,
                borderRadius: BorderRadius.circular(10),
                border: Border.all(color: color, width: 3),
              ),
              child: Text(
                (isYes ? yes : no).toUpperCase(),
                style: TextStyle(
                  fontSize: 22,
                  fontWeight: FontWeight.w800,
                  color: color,
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A yes/no question to swipe.
class SwipeCard extends StatelessWidget {
  const SwipeCard({
    super.key,
    required this.question,
    this.next,
    required this.onAnswer,
  });

  static const _height = 150.0;

  final String question;

  /// The question after this one.
  final String? next;
  final ValueChanged<bool> onAnswer;

  Widget _face(BuildContext context, String text, [double lean = 0]) {
    final tint = lean < 0 ? context.crush.danger : context.crush.success;
    final strength = lean.abs();
    return Container(
      height: _height,
      alignment: Alignment.center,
      padding: const EdgeInsets.all(20),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(20),
        color: Color.lerp(context.crush.card, tint, strength * 0.25),
        border: Border.all(
          width: 1.5,
          color: Color.lerp(context.crush.border, tint, strength)!,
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
  }

  @override
  Widget build(BuildContext context) => SwipeStack(
    height: _height,
    front: (lean) => _face(context, question, lean),
    next: next == null ? null : _face(context, next!),
    onAnswer: onAnswer,
    layout: (cards, answer) => Column(
      spacing: 14,
      children: [
        cards,
        Row(
          spacing: 12,
          children: [
            Expanded(
              child: OutlinedButton.icon(
                onPressed: () => answer(false),
                icon: const Icon(Icons.close),
                label: Text(context.l10n.no),
              ),
            ),
            Expanded(
              child: FilledButton.icon(
                onPressed: () => answer(true),
                icon: const Icon(Icons.check),
                label: Text(context.l10n.yes),
              ),
            ),
          ],
        ),
      ],
    ),
  );
}
