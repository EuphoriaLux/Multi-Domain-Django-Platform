import 'package:intl/intl.dart';
import 'package:material_ui/material_ui.dart';

import 'models.dart' show EventTime;

/// Event times in Luxembourg time and its 24-hour style, in every language and
/// wherever the phone is. Chat messages follow the phone's own clock.
extension CrushDates on BuildContext {
  String get _locale => Localizations.localeOf(this).languageCode;

  /// "Fri, 22 Jan 2027"
  String day(EventTime time) =>
      DateFormat('EEE, d MMM y', _locale).format(time.clock);

  /// "19:00"
  String clock(EventTime time) => DateFormat.Hm(_locale).format(time.clock);

  String dayAndClock(EventTime time) => '${day(time)} · ${clock(time)}';

  /// "Tue, 5 Jan" for a plain date.
  String shortDay(DateTime date) =>
      DateFormat('EEE, d MMM', _locale).format(date);

  /// When a message was sent, on this phone's clock: "19:00" today, "Mon"
  /// this week, "5 Jan" before that.
  String messageTime(DateTime sent) {
    final time = sent.toLocal();
    final age = DateTime.now().difference(time);
    if (isSameDay(time, DateTime.now())) return messageClock(sent);
    return DateFormat(age.inDays < 6 ? 'EEE' : 'd MMM', _locale).format(time);
  }

  String messageClock(DateTime sent) =>
      DateFormat.Hm(_locale).format(sent.toLocal());
}

bool isSameDay(DateTime a, DateTime b) =>
    a.year == b.year && a.month == b.month && a.day == b.day;

String twoDigits(int number) => '$number'.padLeft(2, '0');

/// A countdown: 4:05 as 04:05, with the hours only when there are any.
String countdown(int seconds) {
  final minutes = seconds ~/ 60;
  final rest = '${twoDigits(minutes % 60)}:${twoDigits(seconds % 60)}';
  return minutes < 60 ? rest : '${minutes ~/ 60}:$rest';
}
