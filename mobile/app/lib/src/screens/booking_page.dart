import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../booking_models.dart';
import '../dates.dart';
import '../models.dart';
import '../payment.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'events_page.dart';

/// Booking a place, joining the waitlist or applying. The server decides
/// which of them it is and what it has to ask.
class BookingPage extends StatefulWidget {
  const BookingPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<BookingPage> createState() => _BookingPageState();
}

class _BookingPageState extends State<BookingPage> {
  late final _path = '/api/app/v1/events/${widget.eventId}/booking/';

  /// What the member answered so far, by question.
  final _answers = <String, Object>{};

  /// The form as the server sent it back, with what is wrong in it.
  BookingForm? _corrected;
  BookingDone? _done;
  bool _isSending = false;

  final _formTop = GlobalKey();
  final _questions = <String, GlobalKey>{};

  Object _value(BookingField field) => _answers[field.name] ?? field.value;

  bool _isShown(BookingForm form, BookingField field) {
    final other = field.shownWith;
    return other == null ||
        form.fields.any((f) => f.name == other && _value(f) == true);
  }

  Future<void> _book(BookingForm form) async {
    FocusManager.instance.primaryFocus?.unfocus();
    setState(() => _isSending = true);
    final api = context.session.api;
    final answer = await attempt(
      context,
      () => api.post(_path, {
        for (final field in form.fields) field.name: _value(field),
      }),
    );
    if (!mounted) return;
    setState(() {
      _isSending = false;
      _done = maybe(answer?['done'], BookingDone.fromJson);
      _corrected = maybe(answer?['form'], BookingForm.fromJson);
    });
    final corrected = _corrected;
    if (corrected == null) return;
    showMessage(context, context.l10n.checkAnswers);
    final wrong = corrected.fields.where((field) => field.error != null);
    final target = wrong.isEmpty ? _formTop : _questions[wrong.first.name];
    final place = target?.currentContext;
    if (place == null || !place.mounted) return;
    await Scrollable.ensureVisible(
      place,
      duration: const Duration(milliseconds: 300),
    );
  }

  @override
  Widget build(BuildContext context) {
    final done = _done;
    return CrushScaffold(
      title: context.l10n.tabEvents,
      body: done != null
          ? _Done(widget.eventId, done)
          : DataPage<BookingForm>(
              load: () =>
                  context.session.api.fetch(_path, BookingForm.fromJson),
              builder: (context, form) => _content(context, _corrected ?? form),
            ),
    );
  }

  Widget _content(BuildContext context, BookingForm form) {
    final muted = TextStyle(color: context.crush.muted);
    final price = form.price;
    final priceNote = form.priceNote;
    final warning = form.warning;
    final error = form.error;
    return Column(
      children: [
        Expanded(
          // Not a lazy list: a question with a mistake is scrolled to, and one
          // that is far away must exist for that.
          child: SingleChildScrollView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.all(20),
            child: Column(
              key: _formTop,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 16,
              children: [
                BookingHeader(form.title, form.event),
                if (price != null)
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 2,
                    children: [
                      Text(
                        price,
                        style: const TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      if (priceNote != null) Text(priceNote, style: muted),
                    ],
                  ),
                if (form.intro.isNotEmpty) Text(form.intro, style: muted),
                if (warning != null)
                  StatusCard(
                    title: warning.title,
                    text: warning.text,
                    tone: warning.tone,
                  ),
                if (error != null) _ErrorText(error),
                for (final section in form.sections)
                  _SectionCard(section, [
                    for (final field in section.fields)
                      if (_isShown(form, field))
                        KeyedSubtree(
                          key: _questions[field.name] ??= GlobalKey(),
                          child: _Question(
                            field,
                            value: _value(field),
                            onChanged: (value) =>
                                setState(() => _answers[field.name] = value),
                          ),
                        ),
                  ]),
              ],
            ),
          ),
        ),
        ActionBar(
          children: [
            FilledButton(
              onPressed: _isSending ? null : () => _book(form),
              child: Text(form.submit),
            ),
          ],
        ),
      ],
    );
  }
}

/// What the page is about: its headline and the event.
class BookingHeader extends StatelessWidget {
  const BookingHeader(this.title, this.event, {super.key});

  final String title;
  final CrushEvent event;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 10,
    children: [
      Text(title, style: context.headline(28)),
      Text(
        event.title,
        style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600),
      ),
      IconLine(
        Icons.calendar_today_outlined,
        '${context.dayAndClock(event.startsAt)} – '
        '${context.clock(event.endsAt)}',
        strong: true,
      ),
      IconLine(Icons.place_outlined, event.placeName),
    ],
  );
}

class _SectionCard extends StatelessWidget {
  const _SectionCard(this.section, this.questions);

  final BookingSection section;
  final List<Widget> questions;

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 16,
        children: [
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            spacing: 8,
            children: [
              Text(section.title, style: context.headline(22)),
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

class _ErrorText extends StatelessWidget {
  const _ErrorText(this.text);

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

  final BookingField field;
  final Object value;
  final ValueChanged<Object> onChanged;

  @override
  Widget build(BuildContext context) {
    final error = field.error;
    // These two carry their label themselves.
    final hasLabel =
        field.label.isNotEmpty && field.kind != 'check' && field.kind != 'text';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 8,
      children: [
        if (hasLabel)
          Text(
            field.label,
            style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
          ),
        _answer(context),
        if (field.help.isNotEmpty)
          Text(
            field.help,
            style: TextStyle(fontSize: 13, color: context.crush.muted),
          ),
        if (error != null) _ErrorText(error),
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
    'choices' => _chips(),
    'check' => CheckboxListTile(
      contentPadding: EdgeInsets.zero,
      controlAffinity: ListTileControlAffinity.leading,
      title: Text(field.label),
      value: value == true,
      onChanged: (isOn) => onChanged(isOn ?? false),
    ),
    'range' => _AgeRange(field, value as List, onChanged),
    _ => TextFormField(
      initialValue: value as String,
      onChanged: onChanged,
      keyboardType: TextInputType.text,
      minLines: 1,
      maxLines: 4,
      decoration: InputDecoration(
        labelText: field.label.isEmpty ? null : field.label,
        hintText: field.hint,
        hintMaxLines: 3,
        border: const OutlineInputBorder(),
      ),
    ),
  };

  Widget _chips() {
    final chosen = (value as List).cast<String>();
    return Wrap(
      spacing: 8,
      runSpacing: 4,
      children: [
        for (final option in field.options)
          FilterChip(
            label: Text(option.label),
            selected: chosen.contains(option.value),
            onSelected: (isOn) => onChanged([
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

  final BookingOption option;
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

class _AgeRange extends StatelessWidget {
  const _AgeRange(this.field, this.value, this.onChanged);

  final BookingField field;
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

class _Done extends StatelessWidget {
  const _Done(this.eventId, this.done);

  final int eventId;
  final BookingDone done;

  @override
  Widget build(BuildContext context) {
    final position = done.position;
    final menu = done.menu;
    final payment = done.payment;
    void backToEvent() => Navigator.pop(context);
    return ListView(
      padding: const EdgeInsets.fromLTRB(20, 32, 20, 20),
      children: [
        Icon(
          position == null ? Icons.check_circle : Icons.schedule,
          size: 64,
          color: position == null
              ? context.crush.success
              : context.crush.warning,
        ),
        const SizedBox(height: 12),
        Text(
          done.title,
          textAlign: TextAlign.center,
          style: context.headline(28),
        ),
        if (position != null) ...[
          const SizedBox(height: 8),
          Text(
            '#$position',
            textAlign: TextAlign.center,
            style: context.headline(34, color: context.crush.warning),
          ),
        ],
        const SizedBox(height: 10),
        Text(
          done.text,
          textAlign: TextAlign.center,
          style: TextStyle(color: context.crush.muted, height: 1.45),
        ),
        const SizedBox(height: 24),
        if (menu != null) ...[
          StatusCard(title: menu.title, text: '${menu.choice}\n\n${menu.text}'),
          const SizedBox(height: 16),
        ],
        if (payment != null) ...[
          PaymentOptions(eventId, payment, onChanged: backToEvent),
          const SizedBox(height: 10),
        ],
        if (done.isConfirmed) ...[
          TicketButton(eventId),
          const SizedBox(height: 10),
        ],
        OutlinedButton(
          onPressed: backToEvent,
          child: Text(context.l10n.viewDetails),
        ),
      ],
    );
  }
}
