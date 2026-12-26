import 'package:intl/intl.dart';
import 'package:material_ui/material_ui.dart';

import 'models.dart' show EventTime;

/// Event times in Luxembourg time and its 24-hour style, in every language and
/// wherever the phone is.
extension CrushDates on BuildContext {
  String get _locale => Localizations.localeOf(this).languageCode;

  /// "Fri, 22 Jan 2027"
  String day(EventTime time) =>
      DateFormat('EEE, d MMM y', _locale).format(time.clock);

  /// "19:00"
  String clock(EventTime time) => DateFormat.Hm(_locale).format(time.clock);

  String dayAndClock(EventTime time) => '${day(time)} · ${clock(time)}';
}
