import 'api.dart' show Json, listOf;

/// The JSON of `crush_lu/api_member_app_form.py`: questions that the server
/// asks, for booking, Crush Connect and so on.

class FormOption {
  FormOption.fromJson(Json json)
    : value = json['value'] as String,
      label = json['label'] as String,
      group = json['group'] as String?,
      price = json['price'] as String?,
      text = json['text'] as String? ?? '',
      imageUrl = json['image'] as String?,
      badges = (json['badges'] as List? ?? const []).cast<String>();

  final String value;
  final String label;

  /// Options of a group stand together below its name.
  final String? group;
  final String? price;
  final String text;
  final String? imageUrl;
  final List<String> badges;
}

class FormQuestion {
  FormQuestion.fromJson(Json json)
    : name = json['name'] as String,
      kind = json['kind'] as String,
      label = json['label'] as String,
      value = json['value'] as Object,
      error = json['error'] as String?,
      options = listOf(json['options'] ?? const [], FormOption.fromJson),
      help = json['help'] as String? ?? '',
      hint = json['hint'] as String? ?? '',
      shownWith = json['shownWith'] as String?,
      shownFor = switch (json['shownFor']) {
        final List<Object?> answers => answers.cast(),
        final String answer => [answer],
        _ => null,
      },
      within = json['within'] as String?,
      add = json['add'] as String? ?? '',
      mark = json['mark'] as String? ?? '',
      tooLarge = json['tooLarge'] as String? ?? '',
      types = (json['types'] as List? ?? const []).cast(),
      isLarge = json['isLarge'] as bool? ?? false,
      first = _date(json['first']),
      last = _date(json['last']),
      min = json['min'] as int? ?? 0,
      max = json['max'] as int? ?? 0;

  final String name;

  /// "choice", "choices", "select", "text", "email", "password", "phone",
  /// "number", "code", "date", "datetime", "time", "check", "range", "scale",
  /// "order", "file" or "answers" (what a quiz question offers).
  final String kind;
  final String label;

  /// A text, a list of texts, a yes or no, or the two ends of a range. A number
  /// and a date are texts as well (2001-12-31, 2001-12-31T18:00, or 18:00 for a time), and
  /// so is a point on a scale. For "order" it is the options from the first to
  /// the last. The answer goes back in the same shape.
  final Object value;
  final String? error;

  /// For a "text" they are words to add with a tap, for a "datetime" times to
  /// choose from.
  final List<FormOption> options;
  final String help;
  final String hint;

  /// What the questions for a file and for "answers" say: the button for one more,
  /// how the right one is marked, and why a file was not taken.
  final String add;
  final String mark;
  final String tooLarge;

  /// The kinds of files there may be: "image", "video", "audio".
  final List<String> types;

  /// The name of the question that brings this one up.
  final String? shownWith;

  /// The answers to [shownWith] that bring it up, when that is no checkbox.
  final List<String>? shownFor;

  /// The name of the question whose answers are the options of this one.
  final String? within;

  /// The options are cards with a text and a picture.
  final bool isLarge;

  /// The days a date must lie between.
  final DateTime? first;
  final DateTime? last;

  /// The ends of a range or a scale; [max] is also how many "choices", letters,
  /// digits or bytes fit.
  final int min;
  final int max;

  static DateTime? _date(Object? json) =>
      json == null ? null : DateTime.parse(json as String);
}

class FormSection {
  FormSection.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      count = json['count'] as int?,
      pictureUrl = json['picture'] as String?,
      fields = listOf(json['fields'], FormQuestion.fromJson);

  final String title;
  final String text;

  /// How many of the questions want an answer; null when all do.
  final int? count;

  /// What the questions are about.
  final String? pictureUrl;
  final List<FormQuestion> fields;

  bool get hasHead => title.isNotEmpty || text.isNotEmpty || count != null;
}
