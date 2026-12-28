import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'dates.dart';
import 'screen_models.dart';
import 'theme.dart';

/// Counts down to the end of a round.
class ClockView extends StatefulWidget {
  const ClockView(this.clock, {super.key});

  final ClockBlock clock;

  @override
  State<ClockView> createState() => _ClockViewState();
}

class _ClockViewState extends State<ClockView> {
  /// The time that has passed since crush.lu said how much is left.
  final _passed = Stopwatch();
  late final Timer _tick;

  @override
  void initState() {
    super.initState();
    _passed.start();
    _tick = Timer.periodic(
      const Duration(milliseconds: 500),
      (_) => setState(() {}),
    );
  }

  @override
  void didUpdateWidget(ClockView oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.clock != oldWidget.clock) _passed.reset();
  }

  @override
  void dispose() {
    _tick.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final left = widget.clock.seconds - _passed.elapsed.inSeconds;
    final seconds = left < 0 ? 0 : left;
    return Text(
      '${widget.clock.text} '
              '${twoDigits(seconds ~/ 60)}:${twoDigits(seconds % 60)}'
          .trim(),
      style: context
          .headline(32)
          .copyWith(fontFeatures: const [FontFeature.tabularFigures()]),
    );
  }
}
