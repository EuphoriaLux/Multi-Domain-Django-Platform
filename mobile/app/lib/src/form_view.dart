import 'package:material_ui/material_ui.dart';

import 'api.dart' show Json;
import 'form_models.dart';
import 'scope.dart';
import 'theme.dart';
import 'widgets.dart';

/// What a member has answered so far, by question.
class FormAnswers {
  final _values = <String, Object>{};
  final _places = <String, GlobalKey>{};

  bool get isEmpty => _values.isEmpty;

  void clear() => _values.clear();

  Object of(FormQuestion question) => _values[question.name] ?? question.value;

  /// As the server expects them.
  Json toJson(List<FormSection> sections) => {
    for (final question in _all(sections)) question.name: of(question),
  };

  bool _isShown(List<FormSection> sections, FormQuestion question) {
    final other = question.shownWith;
    return other == null ||
        _all(sections).any((q) => q.name == other && of(q) == true);
  }

  static Iterable<FormQuestion> _all(List<FormSection> sections) =>
      sections.expand((section) => section.fields);

  /// Scrolls to the first question with a mistake, or else to [top].
  Future<void> showMistake(List<FormSection> sections, GlobalKey top) async {
    final wrong = _all(sections).where((question) => question.error != null);
    final target = wrong.isEmpty ? top : _places[wrong.first.name];
    final place = target?.currentContext;
    if (place == null || !place.mounted) return;
    await Scrollable.ensureVisible(
      place,
      duration: const Duration(milliseconds: 300),
    );
  }
}

/// The questions of a form, a card for each section.
class FormSections extends StatelessWidget {
  const FormSections(
    this.sections,
    this.answers, {
    super.key,
    required this.onChanged,
  });

  final List<FormSection> sections;
  final FormAnswers answers;
  final VoidCallback onChanged;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    spacing: 16,
    children: [
      for (final section in sections)
        _SectionCard(section, _answered(section), [
          for (final question in section.fields)
            if (answers._isShown(sections, question))
              KeyedSubtree(
                key: answers._places[question.name] ??= GlobalKey(),
                child: _Question(
                  question,
                  value: answers.of(question),
                  onChanged: (value) {
                    answers._values[question.name] = value;
                    onChanged();
                  },
                ),
              ),
        ]),
    ],
  );

  int _answered(FormSection section) => section.fields
      .where((question) => !const ['', false].contains(answers.of(question)))
      .length;
}

class _SectionCard extends StatelessWidget {
  const _SectionCard(this.section, this.answered, this.questions);

  final FormSection section;
  final int answered;
  final List<Widget> questions;

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 16,
        children: [
          if (section.hasHead)
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 8,
              children: [
                if (section.title.isNotEmpty)
                  Text(section.title, style: context.headline(22)),
                if (section.count case final count?) _Count(answered, count),
                if (section.text.isNotEmpty)
                  Text(
                    section.text,
                    style: TextStyle(color: context.crush.muted),
                  ),
              ],
            ),
          ...questions,
        ],
      ),
    ),
  );
}

/// "2/3".
class _Count extends StatelessWidget {
  const _Count(this.count, this.of);

  final int count;
  final int of;

  @override
  Widget build(BuildContext context) => Text(
    '$count/$of',
    style: TextStyle(fontWeight: FontWeight.w700, color: context.crush.accent),
  );
}

/// What is wrong with an answer, or with the form as a whole.
class FormError extends StatelessWidget {
  const FormError(this.text, {super.key});

  final String text;

  @override
  Widget build(BuildContext context) => Text(
    text,
    style: TextStyle(color: context.crush.danger, fontWeight: FontWeight.w600),
  );
}

/// One question with its label, its help and what is wrong with the answer.
class _Question extends StatelessWidget {
  const _Question(this.field, {required this.value, required this.onChanged});

  final FormQuestion field;
  final Object value;
  final ValueChanged<Object> onChanged;

  @override
  Widget build(BuildContext context) {
    final error = field.error;
    // These carry their label themselves.
    final hasLabel =
        field.label.isNotEmpty &&
        !const {'check', 'text', 'email', 'password'}.contains(field.kind);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 8,
      children: [
        if (hasLabel)
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            spacing: 12,
            children: [
              Expanded(
                child: Text(
                  field.label,
                  style: const TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
              if (field.kind == 'choices' && field.max > 0)
                _Count((value as List).length, field.max),
            ],
          ),
        _answer(context),
        if (field.help.isNotEmpty)
          Text(
            field.help,
            style: TextStyle(fontSize: 13, color: context.crush.muted),
          ),
        if (error != null) FormError(error),
      ],
    );
  }

  Widget _answer(BuildContext context) => switch (field.kind) {
    'choice' when field.options.any((option) => option.price != null) => Column(
      spacing: 10,
      children: [
        for (final option in field.options)
          _OptionCard(
            option,
            isSelected: value == option.value,
            onTap: () => onChanged(option.value),
          ),
      ],
    ),
    'choice' => Wrap(
      spacing: 8,
      runSpacing: 4,
      children: [
        for (final option in field.options)
          ChoiceChip(
            label: Text(option.label),
            selected: value == option.value,
            onSelected: (_) => onChanged(option.value),
          ),
      ],
    ),
    'choices' => _choices(context),
    'select' => DropdownButtonFormField<String>(
      isExpanded: true,
      initialValue: field.options.any((option) => option.value == value)
          ? value as String
          : null,
      hint: Text(field.hint),
      items: [
        for (final option in field.options)
          DropdownMenuItem(
            value: option.value,
            child: Text(option.label, overflow: TextOverflow.ellipsis),
          ),
      ],
      onChanged: (value) => onChanged(value!),
      decoration: const InputDecoration(border: OutlineInputBorder()),
    ),
    'check' => CheckboxListTile(
      contentPadding: EdgeInsets.zero,
      controlAffinity: ListTileControlAffinity.leading,
      title: Text(field.label),
      value: value == true,
      onChanged: (isOn) => onChanged(isOn ?? false),
    ),
    'range' => _AgeRange(field, value as List, onChanged),
    'code' => TextFormField(
      initialValue: value as String,
      onChanged: onChanged,
      keyboardType: TextInputType.number,
      autofillHints: const [AutofillHints.oneTimeCode],
      textAlign: TextAlign.center,
      maxLength: field.max,
      style: const TextStyle(fontSize: 28, letterSpacing: 8),
      decoration: const InputDecoration(border: OutlineInputBorder()),
    ),
    'password' => _PasswordField(
      field.label,
      value: value as String,
      onChanged: onChanged,
    ),
    'email' => TextFormField(
      initialValue: value as String,
      onChanged: onChanged,
      keyboardType: TextInputType.emailAddress,
      autocorrect: false,
      decoration: InputDecoration(
        labelText: field.label,
        border: const OutlineInputBorder(),
      ),
    ),
    _ => TextFormField(
      initialValue: value as String,
      onChanged: onChanged,
      keyboardType: TextInputType.text,
      minLines: 1,
      maxLines: 4,
      maxLength: field.max > 0 ? field.max : null,
      decoration: InputDecoration(
        labelText: field.label.isEmpty ? null : field.label,
        hintText: field.hint,
        hintMaxLines: 3,
        border: const OutlineInputBorder(),
      ),
    ),
  };

  Widget _choices(BuildContext context) {
    final groups = <String?, List<FormOption>>{};
    for (final option in field.options) {
      (groups[option.group] ??= []).add(option);
    }
    if (groups.length < 2) return _chips(field.options);
    final chosen = (value as List).cast<String>();
    return Column(
      children: [
        for (final MapEntry(key: name, value: options) in groups.entries)
          ExpansionTile(
            tilePadding: EdgeInsets.zero,
            childrenPadding: const EdgeInsets.only(bottom: 12),
            expandedAlignment: AlignmentDirectional.centerStart,
            shape: const Border(),
            initiallyExpanded: options.any((o) => chosen.contains(o.value)),
            title: Text(name ?? ''),
            children: [_chips(options)],
          ),
      ],
    );
  }

  Widget _chips(List<FormOption> options) {
    final chosen = (value as List).cast<String>();
    final isFull = field.max > 0 && chosen.length >= field.max;
    return Wrap(
      spacing: 8,
      runSpacing: 4,
      children: [
        for (final option in options)
          FilterChip(
            label: Text(option.label),
            selected: chosen.contains(option.value),
            onSelected: isFull && !chosen.contains(option.value)
                ? null
                : (isOn) => onChanged([
                    for (final other in field.options)
                      if (other == option ? isOn : chosen.contains(other.value))
                        other.value,
                  ]),
          ),
      ],
    );
  }
}

/// One formula of the menu with its price.
class _OptionCard extends StatelessWidget {
  const _OptionCard(
    this.option, {
    required this.isSelected,
    required this.onTap,
  });

  final FormOption option;
  final bool isSelected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final accent = context.crush.accent;
    final price = option.price;
    return Semantics(
      inMutuallyExclusiveGroup: true,
      checked: isSelected,
      child: Material(
        color: isSelected ? accent.withValues(alpha: 0.1) : Colors.transparent,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(16),
          side: BorderSide(
            color: isSelected ? accent : context.crush.border,
            width: isSelected ? 2 : 1,
          ),
        ),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 12,
              children: [
                Icon(
                  isSelected
                      ? Icons.radio_button_checked
                      : Icons.radio_button_unchecked,
                  color: isSelected ? accent : context.crush.muted,
                ),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 6,
                    children: [
                      SizedBox(
                        width: double.infinity,
                        child: Wrap(
                          alignment: WrapAlignment.spaceBetween,
                          spacing: 12,
                          children: [
                            Text(
                              option.label,
                              style: const TextStyle(
                                fontSize: 16,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                            if (price != null)
                              Text(
                                price,
                                style: TextStyle(
                                  fontSize: 16,
                                  fontWeight: FontWeight.w700,
                                  color: accent,
                                ),
                              ),
                          ],
                        ),
                      ),
                      if (option.text.isNotEmpty)
                        Text(
                          option.text,
                          style: TextStyle(color: context.crush.muted),
                        ),
                      if (option.badges.isNotEmpty)
                        Wrap(
                          spacing: 6,
                          runSpacing: 6,
                          children: [
                            for (final badge in option.badges) Pill(badge),
                          ],
                        ),
                    ],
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

class _PasswordField extends StatefulWidget {
  const _PasswordField(
    this.label, {
    required this.value,
    required this.onChanged,
  });

  final String label;
  final String value;
  final ValueChanged<Object> onChanged;

  @override
  State<_PasswordField> createState() => _PasswordFieldState();
}

class _PasswordFieldState extends State<_PasswordField> {
  bool _isHidden = true;

  @override
  Widget build(BuildContext context) => TextFormField(
    initialValue: widget.value,
    onChanged: widget.onChanged,
    obscureText: _isHidden,
    enableSuggestions: false,
    autocorrect: false,
    decoration: InputDecoration(
      labelText: widget.label,
      border: const OutlineInputBorder(),
      suffixIcon: IconButton(
        tooltip: _isHidden
            ? context.l10n.showPassword
            : context.l10n.hidePassword,
        onPressed: () => setState(() => _isHidden = !_isHidden),
        icon: Icon(
          _isHidden ? Icons.visibility_outlined : Icons.visibility_off_outlined,
        ),
      ),
    ),
  );
}

class _AgeRange extends StatelessWidget {
  const _AgeRange(this.field, this.value, this.onChanged);

  final FormQuestion field;
  final List<Object?> value;
  final ValueChanged<Object> onChanged;

  @override
  Widget build(BuildContext context) {
    // A refused answer may lie outside the slider.
    final [low, high] = [
      for (final end in value) (end! as num).clamp(field.min, field.max),
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          '$low – $high',
          style: TextStyle(
            fontSize: 18,
            fontWeight: FontWeight.w700,
            color: context.crush.accent,
          ),
        ),
        RangeSlider(
          min: field.min.toDouble(),
          max: field.max.toDouble(),
          divisions: field.max - field.min,
          labels: RangeLabels('$low', '$high'),
          values: RangeValues(low.toDouble(), high.toDouble()),
          onChanged: (range) =>
              onChanged([range.start.round(), range.end.round()]),
        ),
      ],
    );
  }
}
