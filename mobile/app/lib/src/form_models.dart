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
      badges = (json['badges'] as List? ?? const []).cast<String>();

  final String value;
  final String label;

  /// Options of a group stand together below its name.
  final String? group;
  final String? price;
  final String text;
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
      min = json['min'] as int? ?? 0,
      max = json['max'] as int? ?? 0;

  final String name;

  /// "choice", "choices", "select", "text", "email", "password", "code",
  /// "check" or "range".
  final String kind;
  final String label;

  /// A text, a list of texts, a yes or no, or the two ends of a range. The
  /// answer goes back in the same shape.
  final Object value;
  final String? error;
  final List<FormOption> options;
  final String help;
  final String hint;

  /// The name of the checkbox that brings this question up.
  final String? shownWith;

  /// The ends of a range; [max] is also how many "choices" or letters fit.
  final int min;
  final int max;
}

class FormSection {
  FormSection.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      count = json['count'] as int?,
      fields = listOf(json['fields'], FormQuestion.fromJson);

  final String title;
  final String text;

  /// How many of the questions want an answer; null when all do.
  final int? count;
  final List<FormQuestion> fields;

  bool get hasHead => title.isNotEmpty || text.isNotEmpty || count != null;
}
