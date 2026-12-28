import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'api.dart' show Json;
import 'choices_field.dart';
import 'files.dart';
import 'form_models.dart';
import 'media_view.dart';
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

  void _answer(
    List<FormSection> sections,
    FormQuestion question,
    Object value,
  ) {
    _values[question.name] = value;
    for (final other in _all(sections)) {
      if (other.within != question.name) continue;
      final chosen = value as List;
      _values[other.name] = [
        for (final option in of(other) as List<Object?>)
          if (chosen.contains(option)) option!,
      ];
    }
  }

  /// The options there are for [question], given the other answers.
  List<FormOption> _optionsOf(
    List<FormSection> sections,
    FormQuestion question,
  ) {
    if (question.within == null) return question.options;
    final other = _all(sections).firstWhere((q) => q.name == question.within);
    final chosen = of(other) as List;
    return [
      for (final option in question.options)
        if (chosen.contains(option.value)) option,
    ];
  }

  /// As the server expects them. A file that nobody asks for any more stays here.
  Json toJson(List<FormSection> sections) => {
    for (final question in _all(sections))
      if (of(question) is! ChosenFile || _isShown(sections, question))
        question.name: of(question),
  };

  /// A question that depends on a hidden one is hidden too.
  bool _isShown(List<FormSection> sections, FormQuestion question) {
    if (question.shownWith == null) return true;
    final other = _all(sections)
        .where((other) => other.name == question.shownWith)
        .firstOrNull;
    if (other == null || !_isShown(sections, other)) return false;
    return question.shownFor?.contains(of(other)) ?? of(other) == true;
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
                  options: answers._optionsOf(sections, question),
                  value: answers.of(question),
                  onChanged: (value) {
                    answers._answer(sections, question, value);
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
          if (section.pictureUrl case final url?)
            ClipRRect(
              borderRadius: BorderRadius.circular(16),
              child: PictureView(url, label: section.title),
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
  const _Question(
    this.field, {
    required this.options,
    required this.value,
    required this.onChanged,
  });

  final FormQuestion field;
  final List<FormOption> options;
  final Object value;
  final ValueChanged<Object> onChanged;

  @override
  Widget build(BuildContext context) {
    final error = field.error;
    // These carry their label themselves.
    final hasLabel =
        field.label.isNotEmpty &&
        !const {
          'check',
          'text',
          'email',
          'password',
          'phone',
          'number',
          'date',
          'datetime',
          'time',
          'file',
        }.contains(field.kind);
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
    'choice'
        when field.isLarge ||
            field.options.any((option) => option.price != null) =>
      Column(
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
    'choices' when field.isLarge => Column(
      spacing: 10,
      children: [
        for (final option in field.options)
          _OptionCard(
            option,
            isSelected: (value as List).contains(option.value),
            isOneOfMany: true,
            onTap: () => _flip(option),
          ),
      ],
    ),
    'choices' => _choices(context),
    'scale' => _Scale(field, value as String, onChanged),
    'order' => _Order(field, value as List, onChanged),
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
    'file' => FileField(
      field,
      value: value is ChosenFile ? value as ChosenFile : null,
      onChanged: onChanged,
    ),
    'answers' => ChoicesField(
      field,
      value: value as List,
      onChanged: onChanged,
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
    'number' => TextFormField(
      initialValue: value as String,
      onChanged: onChanged,
      keyboardType: TextInputType.number,
      inputFormatters: [
        FilteringTextInputFormatter.digitsOnly,
        if (field.max > 0) LengthLimitingTextInputFormatter(field.max),
      ],
      decoration: InputDecoration(
        labelText: field.label,
        hintText: field.hint,
        border: const OutlineInputBorder(),
      ),
    ),
    'phone' => TextFormField(
      initialValue: value as String,
      onChanged: onChanged,
      keyboardType: TextInputType.phone,
      autofillHints: const [AutofillHints.telephoneNumber],
      decoration: InputDecoration(
        labelText: field.label,
        hintText: field.hint,
        border: const OutlineInputBorder(),
      ),
    ),
    'date' => _DateField(field, value as String, onChanged),
    'datetime' || 'time' => _TimeField(field, value as String, onChanged),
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
    _ => _TextAnswer(field, value: value as String, onChanged: onChanged),
  };

  /// Adds an option to the chosen ones, or takes it away.
  void _flip(FormOption option) {
    final chosen = (value as List).cast<String>();
    onChanged([
      for (final other in field.options)
        if (chosen.contains(other.value) != (other == option)) other.value,
    ]);
  }

  Widget _choices(BuildContext context) {
    if (options.isEmpty) {
      return Text(field.hint, style: TextStyle(color: context.crush.muted));
    }
    final groups = <String?, List<FormOption>>{};
    for (final option in options) {
      (groups[option.group] ??= []).add(option);
    }
    // Only a few of them are left.
    if (groups.length < 2 || field.within != null) return _chips(options);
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
                : (_) => _flip(option),
          ),
      ],
    );
  }
}

/// An option with more to say than its name, such as a formula of the menu.
class _OptionCard extends StatelessWidget {
  const _OptionCard(
    this.option, {
    required this.isSelected,
    this.isOneOfMany = false,
    required this.onTap,
  });

  final FormOption option;
  final bool isSelected;

  /// More than one can be chosen.
  final bool isOneOfMany;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final accent = context.crush.accent;
    final price = option.price;
    final icon = switch ((isOneOfMany, isSelected)) {
      (true, true) => Icons.check_box,
      (true, false) => Icons.check_box_outline_blank,
      (false, true) => Icons.radio_button_checked,
      (false, false) => Icons.radio_button_unchecked,
    };
    return Semantics(
      inMutuallyExclusiveGroup: !isOneOfMany,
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
                Icon(icon, color: isSelected ? accent : context.crush.muted),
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
                      if (option.imageUrl case final url?)
                        ClipRRect(
                          borderRadius: BorderRadius.circular(10),
                          child: Image.network(
                            url,
                            headers: context.session.api.photoHeaders(url),
                            height: 120,
                            width: double.infinity,
                            fit: BoxFit.cover,
                            excludeFromSemantics: true,
                            errorBuilder: (_, _, _) => const SizedBox.shrink(),
                          ),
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

/// A day, chosen in the phone's calendar.
class _DateField extends StatelessWidget {
  const _DateField(this.field, this.value, this.onChanged);

  final FormQuestion field;

  /// 2001-12-31, or empty.
  final String value;
  final ValueChanged<Object> onChanged;

  Future<void> _choose(BuildContext context, DateTime? day) async {
    final chosen = await showDatePicker(
      context: context,
      initialDate: day,
      firstDate: field.first!,
      lastDate: field.last!,
      initialDatePickerMode: DatePickerMode.year,
      helpText: field.label,
    );
    if (chosen != null) onChanged(chosen.toIso8601String().substring(0, 10));
  }

  @override
  Widget build(BuildContext context) {
    final day = DateTime.tryParse(value);
    return Semantics(
      button: true,
      child: InkWell(
        borderRadius: BorderRadius.circular(4),
        onTap: () => _choose(context, day),
        child: InputDecorator(
          isEmpty: day == null,
          decoration: InputDecoration(
            labelText: field.label,
            border: const OutlineInputBorder(),
            suffixIcon: const Icon(Icons.calendar_today_outlined),
          ),
          child: day == null
              ? null
              : Text(MaterialLocalizations.of(context).formatShortDate(day)),
        ),
      ),
    );
  }
}

/// A moment in Luxembourg, one of a few to choose from or any other; or only
/// the time of day.
class _TimeField extends StatelessWidget {
  const _TimeField(this.field, this.value, this.onChanged);

  final FormQuestion field;

  /// 2001-12-31T18:00, 18:00 or empty.
  final String value;
  final ValueChanged<Object> onChanged;

  bool get _hasDay => field.kind == 'datetime';

  Future<DateTime?> _chooseDay(BuildContext context, DateTime? time) {
    final first = field.first!;
    return showDatePicker(
      context: context,
      initialDate: time == null || time.isBefore(first) ? first : time,
      firstDate: first,
      lastDate: field.last!,
      helpText: field.label,
    );
  }

  Future<void> _choose(BuildContext context, DateTime? time) async {
    final day = _hasDay ? await _chooseDay(context, time) : DateTime(2000);
    if (day == null || !context.mounted) return;
    final hour = await showTimePicker(
      context: context,
      initialTime: TimeOfDay.fromDateTime(time ?? DateTime(0, 1, 1, 18)),
      helpText: field.label,
    );
    if (hour == null) return;
    final chosen = DateTime(
      day.year,
      day.month,
      day.day,
      hour.hour,
      hour.minute,
    ).toIso8601String();
    onChanged(chosen.substring(_hasDay ? 0 : 11, 16));
  }

  String _words(BuildContext context, DateTime time) {
    final format = MaterialLocalizations.of(context);
    final hour = format.formatTimeOfDay(
      TimeOfDay.fromDateTime(time),
      alwaysUse24HourFormat: true,
    );
    return _hasDay ? '${format.formatMediumDate(time)}, $hour' : hour;
  }

  @override
  Widget build(BuildContext context) {
    final time = DateTime.tryParse(_hasDay ? value : '2000-01-01T$value');
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 8,
      children: [
        Semantics(
          button: true,
          child: InkWell(
            borderRadius: BorderRadius.circular(4),
            onTap: () => _choose(context, time),
            child: InputDecorator(
              isEmpty: time == null,
              decoration: InputDecoration(
                labelText: field.label,
                border: const OutlineInputBorder(),
                suffixIcon: time == null
                    ? const Icon(Icons.schedule)
                    : IconButton(
                        tooltip: context.l10n.remove,
                        onPressed: () => onChanged(''),
                        icon: const Icon(Icons.close),
                      ),
              ),
              child: time == null ? null : Text(_words(context, time)),
            ),
          ),
        ),
        if (field.options.isNotEmpty)
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              for (final option in field.options)
                ChoiceChip(
                  label: Text(option.label),
                  selected: value == option.value,
                  onSelected: (isOn) => onChanged(isOn ? option.value : ''),
                ),
            ],
          ),
      ],
    );
  }
}

/// Words, with a few to add with a tap.
class _TextAnswer extends StatefulWidget {
  const _TextAnswer(this.field, {required this.value, required this.onChanged});

  final FormQuestion field;
  final String value;
  final ValueChanged<Object> onChanged;

  @override
  State<_TextAnswer> createState() => _TextAnswerState();
}

class _TextAnswerState extends State<_TextAnswer> {
  late final _words = TextEditingController(text: widget.value);

  @override
  void didUpdateWidget(_TextAnswer old) {
    super.didUpdateWidget(old);
    // Sent, and asked again.
    if (widget.value != _words.text) _words.text = widget.value;
  }

  @override
  void dispose() {
    _words.dispose();
    super.dispose();
  }

  void _add(FormOption option) {
    final words = _words.text.trim();
    _words.text = words.isEmpty ? option.value : '$words\n${option.value}';
    widget.onChanged(_words.text);
  }

  @override
  Widget build(BuildContext context) {
    final field = widget.field;
    // More than a few words: with paragraphs, if the coach likes.
    final isLong =
        field.isLarge || field.options.isNotEmpty || field.max >= 1000;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 8,
      children: [
        if (field.options.isNotEmpty)
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              for (final option in field.options)
                ActionChip(
                  label: Text(option.label),
                  onPressed: () => _add(option),
                ),
            ],
          ),
        TextField(
          controller: _words,
          onChanged: widget.onChanged,
          keyboardType: isLong ? TextInputType.multiline : TextInputType.text,
          minLines: 1,
          maxLines: isLong ? 8 : 4,
          maxLength: field.max > 0 ? field.max : null,
          decoration: InputDecoration(
            labelText: field.label.isEmpty ? null : field.label,
            hintText: field.hint,
            hintMaxLines: 3,
            border: const OutlineInputBorder(),
          ),
        ),
      ],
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

/// One point between two numbers.
class _Scale extends StatelessWidget {
  const _Scale(this.field, this.value, this.onChanged);

  final FormQuestion field;
  final String value;
  final ValueChanged<Object> onChanged;

  @override
  Widget build(BuildContext context) {
    final point = (int.tryParse(value) ?? field.min).clamp(
      field.min,
      field.max,
    );
    final end = TextStyle(color: context.crush.muted);
    return Column(
      children: [
        Text(
          '$point',
          style: TextStyle(
            fontSize: 24,
            fontWeight: FontWeight.w700,
            color: context.crush.accent,
          ),
        ),
        Row(
          children: [
            Text('${field.min}', style: end),
            Expanded(
              child: Slider(
                min: field.min.toDouble(),
                max: field.max.toDouble(),
                divisions: field.max - field.min,
                label: '$point',
                semanticFormatterCallback: (value) => '${value.round()}',
                value: point.toDouble(),
                onChanged: (value) => onChanged('${value.round()}'),
              ),
            ),
            Text('${field.max}', style: end),
          ],
        ),
      ],
    );
  }
}

/// Options to put in order, by dragging or with the arrows.
class _Order extends StatelessWidget {
  const _Order(this.field, this.value, this.onChanged);

  final FormQuestion field;
  final List<Object?> value;
  final ValueChanged<Object> onChanged;

  void _move(int from, int to) {
    final order = value.cast<String>().toList();
    order.insert(to, order.removeAt(from));
    onChanged(order);
  }

  @override
  Widget build(BuildContext context) {
    final options = {for (final option in field.options) option.value: option};
    return ReorderableListView(
      shrinkWrap: true,
      physics: const NeverScrollableScrollPhysics(),
      buildDefaultDragHandles: false,
      onReorderItem: _move,
      children: [
        for (final (index, item) in value.indexed)
          _row(context, options[item]!, index),
      ],
    );
  }

  Widget _row(BuildContext context, FormOption option, int index) {
    final l10n = context.l10n;
    return Padding(
      key: ValueKey(option.value),
      padding: const EdgeInsets.symmetric(vertical: 5),
      child: DecoratedBox(
        decoration: BoxDecoration(
          color: context.crush.card,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: context.crush.border),
        ),
        child: Row(
          children: [
            ReorderableDragStartListener(
              index: index,
              child: Padding(
                padding: const EdgeInsets.all(12),
                child: Icon(Icons.drag_handle, color: context.crush.muted),
              ),
            ),
            Expanded(
              // Held for a moment, so that the page can still be scrolled.
              child: ReorderableDelayedDragStartListener(
                index: index,
                child: Padding(
                  padding: const EdgeInsets.symmetric(vertical: 12),
                  child: Text('${index + 1}. ${option.label}'),
                ),
              ),
            ),
            IconButton(
              tooltip: l10n.moveUp,
              onPressed: index == 0 ? null : () => _move(index, index - 1),
              icon: const Icon(Icons.arrow_upward),
            ),
            IconButton(
              tooltip: l10n.moveDown,
              onPressed: index == value.length - 1
                  ? null
                  : () => _move(index, index + 1),
              icon: const Icon(Icons.arrow_downward),
            ),
          ],
        ),
      ),
    );
  }
}
