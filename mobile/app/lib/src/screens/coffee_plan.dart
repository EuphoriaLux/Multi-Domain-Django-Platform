import 'package:material_ui/material_ui.dart';

import '../api.dart' show Json;
import '../connect_models.dart';
import '../dates.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';

/// Above the messages: when the chat closes, and where the two want to meet.
class CoffeePlanBar extends StatelessWidget {
  const CoffeePlanBar({
    super.key,
    required this.partner,
    required this.plan,
    required this.isOpen,
    required this.closesLabel,
    required this.onEdit,
    required this.onAnswer,
  });

  final ConnectMember partner;
  final CoffeePlan? plan;
  final bool isOpen;
  final String closesLabel;
  final VoidCallback onEdit;

  /// "accept", "cancel" or "met".
  final ValueChanged<String> onAnswer;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final plan = this.plan;
    if (plan == null && !isOpen) return const SizedBox.shrink();
    return Material(
      color: context.crush.bar,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 8, 8),
        child: plan == null
            ? Row(
                children: [
                  Expanded(
                    child: Text(
                      closesLabel,
                      style: TextStyle(
                        fontSize: 13,
                        color: context.crush.muted,
                      ),
                    ),
                  ),
                  TextButton.icon(
                    onPressed: onEdit,
                    icon: const Icon(Icons.local_cafe_outlined, size: 18),
                    label: Text(l10n.planCoffee),
                  ),
                ],
              )
            : _plan(context, plan),
      ),
    );
  }

  Widget _plan(BuildContext context, CoffeePlan plan) {
    final l10n = context.l10n;
    final open = plan.status == 'proposed' || plan.status == 'rescheduled';
    final state = switch (plan.status) {
      'accepted' when plan.confirmedByMe => l10n.planYouConfirmed,
      'accepted' => l10n.planAgreed,
      'confirmed_by_both' => l10n.planMet,
      _ when plan.mine => l10n.planWaiting,
      _ => l10n.planSuggested(partner.name),
    };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 4,
      children: [
        Text(
          state,
          style: TextStyle(
            fontSize: 13,
            fontWeight: FontWeight.w600,
            color: context.crush.accent,
          ),
        ),
        IconLine(
          Icons.local_cafe_outlined,
          [
            plan.place,
            if (plan.city.isNotEmpty) plan.city,
            context.shortDay(plan.date),
            if (plan.time.isNotEmpty) plan.time,
          ].join(' · '),
        ),
        if (isOpen && plan.status != 'confirmed_by_both')
          Wrap(
            spacing: 4,
            children: [
              if (open && !plan.mine) ...[
                TextButton(
                  onPressed: () => onAnswer('accept'),
                  child: Text(l10n.planAccept),
                ),
                TextButton(
                  onPressed: () => onAnswer('cancel'),
                  child: Text(l10n.planDecline),
                ),
              ] else if (open)
                TextButton(
                  onPressed: () => onAnswer('cancel'),
                  child: Text(l10n.planCancel),
                )
              else if (!plan.confirmedByMe)
                TextButton(
                  onPressed: () => onAnswer('met'),
                  child: Text(l10n.planWeMet),
                ),
              TextButton(onPressed: onEdit, child: Text(l10n.planChange)),
            ],
          ),
      ],
    );
  }
}

/// Where and when: one of the partner cafés, or somewhere else.
class CoffeePlanSheet extends StatefulWidget {
  const CoffeePlanSheet({
    super.key,
    required this.chat,
    this.plan,
    required this.onSave,
  });

  final ConnectChat chat;
  final CoffeePlan? plan;
  final Future<void> Function(Json plan) onSave;

  @override
  State<CoffeePlanSheet> createState() => _CoffeePlanSheetState();
}

class _CoffeePlanSheetState extends State<CoffeePlanSheet> {
  late final CoffeePlan? _plan = widget.plan;
  late final List<Venue> _venues = widget.chat.venues;
  late int? _venue = _venues.any((venue) => venue.id == _plan?.venueId)
      ? _plan?.venueId
      : null;
  late bool _elsewhere =
      _venues.isEmpty || (_plan != null && _plan.venueId == null);
  late final _place = TextEditingController(
    text: _plan?.venueId == null ? _plan?.place : '',
  );
  late final _address = TextEditingController(
    text: _plan?.venueId == null ? _plan?.address : '',
  );
  late DateTime? _date = _plan?.date;
  late String _time = _plan?.time ?? '';
  bool _saving = false;

  @override
  void dispose() {
    _place.dispose();
    _address.dispose();
    super.dispose();
  }

  bool get _complete =>
      _date != null &&
      (_elsewhere ? _place.text.trim().isNotEmpty : _venue != null);

  Future<void> _pickDate() async {
    final today = widget.chat.today;
    final last = today.add(const Duration(days: 365));
    final date = _date ?? today;
    final picked = await showDatePicker(
      context: context,
      firstDate: today,
      lastDate: last,
      initialDate: date.isBefore(today) || date.isAfter(last) ? today : date,
    );
    if (picked != null) setState(() => _date = picked);
  }

  Future<void> _pickTime() async {
    final picked = await showTimePicker(
      context: context,
      initialTime: const TimeOfDay(hour: 18, minute: 30),
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context).copyWith(alwaysUse24HourFormat: true),
        child: child!,
      ),
    );
    if (picked == null) return;
    String two(int number) => '$number'.padLeft(2, '0');
    setState(() => _time = '${two(picked.hour)}:${two(picked.minute)}');
  }

  Future<void> _save() async {
    setState(() => _saving = true);
    await widget.onSave({
      if (_elsewhere) ...{
        'place': _place.text,
        'address': _address.text,
      } else
        'venueId': _venue,
      'date': _date!.toIso8601String().substring(0, 10),
      'time': _time,
    });
    if (mounted) setState(() => _saving = false);
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final date = _date;
    const outline = OutlineInputBorder();
    return SafeArea(
      child: SingleChildScrollView(
        padding: EdgeInsets.fromLTRB(
          20,
          24,
          20,
          20 + MediaQuery.viewInsetsOf(context).bottom,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 14,
          children: [
            Text(l10n.planTitle, style: context.headline(22)),
            if (_venues.isNotEmpty)
              SegmentedButton<bool>(
                showSelectedIcon: false,
                segments: [
                  ButtonSegment(value: false, label: Text(l10n.partnerVenue)),
                  ButtonSegment(value: true, label: Text(l10n.otherVenue)),
                ],
                selected: {_elsewhere},
                onSelectionChanged: (value) =>
                    setState(() => _elsewhere = value.single),
              ),
            if (_elsewhere) ...[
              TextField(
                controller: _place,
                onChanged: (_) => setState(() {}),
                decoration: InputDecoration(
                  labelText: l10n.venueName,
                  border: outline,
                ),
              ),
              TextField(
                controller: _address,
                decoration: InputDecoration(
                  labelText: l10n.venueAddress,
                  border: outline,
                ),
              ),
            ] else
              DropdownButtonFormField<int>(
                initialValue: _venue,
                isExpanded: true,
                decoration: InputDecoration(
                  labelText: l10n.partnerVenue,
                  border: outline,
                ),
                items: [
                  for (final venue in _venues)
                    DropdownMenuItem(
                      value: venue.id,
                      child: Text(
                        [
                          venue.name,
                          venue.city,
                        ].where((text) => text.isNotEmpty).join(' · '),
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                ],
                onChanged: (value) => setState(() => _venue = value),
              ),
            Row(
              spacing: 12,
              children: [
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed: _pickDate,
                    icon: const Icon(Icons.calendar_today_outlined, size: 18),
                    label: Text(
                      date == null ? l10n.date : context.shortDay(date),
                    ),
                  ),
                ),
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed: _pickTime,
                    icon: const Icon(Icons.schedule, size: 18),
                    label: Text(_time.isEmpty ? l10n.planTime : _time),
                  ),
                ),
              ],
            ),
            FilledButton(
              onPressed: _complete && !_saving ? _save : null,
              child: Text(l10n.planSave),
            ),
          ],
        ),
      ),
    );
  }
}
