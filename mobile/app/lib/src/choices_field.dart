import 'package:material_ui/material_ui.dart';

import 'api.dart' show Json;
import 'form_models.dart';
import 'theme.dart';

/// The answers that a quiz question offers, each in several languages, and which
/// of them is right.
class ChoicesField extends StatefulWidget {
  const ChoicesField(
    this.field, {
    super.key,
    required this.value,
    required this.onChanged,
  });

  final FormQuestion field;

  /// Each is `{"isCorrect": …, "texts": {"en": …, …}}`.
  final List<Object?> value;
  final ValueChanged<Object> onChanged;

  @override
  State<ChoicesField> createState() => _ChoicesFieldState();
}

class _ChoicesFieldState extends State<ChoicesField> {
  final _choices = <_Choice>[];

  @override
  void initState() {
    super.initState();
    for (final choice in widget.value.cast<Json>()) {
      _choices.add(
        _Choice(
          isCorrect: choice['isCorrect'] as bool,
          texts: (choice['texts'] as Json).cast<String, String>(),
        ),
      );
    }
  }

  @override
  void dispose() {
    for (final choice in _choices) {
      choice.dispose();
    }
    super.dispose();
  }

  void _tell() =>
      widget.onChanged([for (final choice in _choices) choice.toJson()]);

  void _add() {
    setState(() => _choices.add(_Choice()));
    _tell();
  }

  void _remove(_Choice choice) {
    setState(() => _choices.remove(choice));
    choice.dispose();
    _tell();
  }

  void _mark(_Choice? correct) {
    setState(() {
      for (final choice in _choices) {
        choice.isCorrect = choice == correct;
      }
    });
    _tell();
  }

  @override
  Widget build(BuildContext context) => RadioGroup<_Choice>(
    groupValue: _choices.where((choice) => choice.isCorrect).firstOrNull,
    onChanged: _mark,
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 12,
      children: [
        for (final choice in _choices)
          _row(context, choice, key: ObjectKey(choice)),
        OutlinedButton.icon(
          onPressed: _add,
          icon: const Icon(Icons.add),
          label: Text(widget.field.add),
        ),
      ],
    ),
  );

  Widget _row(BuildContext context, _Choice choice, {required Key key}) =>
      DecoratedBox(
        key: key,
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(12),
          border: Border.all(
            color: choice.isCorrect
                ? context.crush.accent
                : context.crush.border,
          ),
        ),
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 12),
          child: Row(
            children: [
              Tooltip(
                message: widget.field.mark,
                child: Radio<_Choice>(value: choice),
              ),
              Expanded(
                child: Column(
                  spacing: 12,
                  children: [
                    for (final language in widget.field.options)
                      TextField(
                        controller: choice.textIn(language.value),
                        onChanged: (_) => _tell(),
                        decoration: InputDecoration(
                          labelText: language.label,
                          hintText: language.text,
                          border: const OutlineInputBorder(),
                          isDense: true,
                        ),
                      ),
                  ],
                ),
              ),
              IconButton(
                tooltip: MaterialLocalizations.of(context).deleteButtonTooltip,
                onPressed: () => _remove(choice),
                icon: const Icon(Icons.close),
              ),
            ],
          ),
        ),
      );
}

class _Choice {
  _Choice({this.isCorrect = false, Map<String, String> texts = const {}}) {
    texts.forEach((language, words) => textIn(language).text = words);
  }

  bool isCorrect;
  final _texts = <String, TextEditingController>{};

  TextEditingController textIn(String language) =>
      _texts.putIfAbsent(language, TextEditingController.new);

  Json toJson() => {
    'isCorrect': isCorrect,
    'texts': _texts.map((language, words) => MapEntry(language, words.text)),
  };

  void dispose() {
    for (final words in _texts.values) {
      words.dispose();
    }
  }
}
