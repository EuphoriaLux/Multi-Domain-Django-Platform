import 'package:material_ui/material_ui.dart';

import '../api.dart' show Json;
import '../profile_models.dart';
import '../scope.dart';
import '../theme.dart';
import 'profile_page.dart';

/// "Your Event Identity": what people discover about a member at events.
class IdentityPage extends StatelessWidget {
  const IdentityPage({super.key});

  @override
  Widget build(BuildContext context) => ProfileSection<EventIdentity>(
    title: context.l10n.identity,
    section: 'event_identity',
    part: (profile) => profile.identity,
    builder: (_, identity, change) => _IdentityForm(identity, change),
  );
}

class _IdentityForm extends StatefulWidget {
  const _IdentityForm(this.identity, this.change);

  final EventIdentity identity;
  final void Function(Json changes) change;

  @override
  State<_IdentityForm> createState() => _IdentityFormState();
}

class _IdentityFormState extends State<_IdentityForm> {
  late final _qualities = {...widget.identity.qualities};
  late final _defects = {...widget.identity.defects};
  late final _interests = {...widget.identity.interests};
  late final _askMeAbout = {...widget.identity.askMeAbout};
  late final _languages = {...widget.identity.languages};
  late String _vibe = widget.identity.vibe;

  void _toggle(String field, Set<Object> chosen, Object value) {
    setState(() => chosen.remove(value) || chosen.add(value));
    widget.change({field: chosen.toList()});
  }

  void _toggleInterest(Object value) {
    setState(() {
      _interests.remove(value) || _interests.add(value);
      _askMeAbout.retainAll(_interests);
    });
    widget.change({
      'interests': _interests.toList(),
      'askMeAbout': _askMeAbout.toList(),
    });
  }

  void _pickVibe(String vibe) {
    setState(() => _vibe = vibe);
    widget.change({'vibe': vibe});
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final identity = widget.identity;
    final cards = [
      _Section(
        title: l10n.vibeTitle,
        text: l10n.vibeText,
        children: [
          _Counted(l10n.qualities, _qualities.length, identity.maxTraits),
          _Groups(
            identity.qualityChoices,
            chosen: _qualities,
            max: identity.maxTraits,
            onTap: (value) => _toggle('qualities', _qualities, value),
          ),
          const SizedBox(height: 4),
          _Counted(l10n.defects, _defects.length, identity.maxTraits),
          _Groups(
            identity.defectChoices,
            chosen: _defects,
            max: identity.maxTraits,
            onTap: (value) => _toggle('defects', _defects, value),
          ),
        ],
      ),
      _Section(
        title: l10n.interests,
        text: l10n.interestsText,
        children: [
          _Counted(l10n.interests, _interests.length, identity.maxInterests),
          _Groups(
            identity.interestChoices,
            chosen: _interests,
            max: identity.maxInterests,
            onTap: _toggleInterest,
          ),
        ],
      ),
      _Section(
        title: l10n.askMe,
        text: _interests.isEmpty ? l10n.askMeEmpty : l10n.askMeText,
        children: [
          if (_interests.isNotEmpty) ...[
            _Counted(l10n.askMe, _askMeAbout.length, identity.maxAskMeAbout),
            _Chips(
              [
                for (final option in identity.interestOptions)
                  if (_interests.contains(option.value)) option,
              ],
              chosen: _askMeAbout,
              max: identity.maxAskMeAbout,
              onTap: (value) => _toggle('askMeAbout', _askMeAbout, value),
            ),
          ],
        ],
      ),
      _Section(
        title: l10n.eventVibe,
        text: l10n.eventVibeText,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              for (final option in identity.vibeChoices)
                ChoiceChip(
                  label: Text(option.label),
                  selected: _vibe == option.value,
                  onSelected: (_) => _pickVibe(option.value as String),
                ),
              ChoiceChip(
                label: Text(l10n.skipForNow),
                selected: _vibe.isEmpty,
                onSelected: (_) => _pickVibe(''),
              ),
            ],
          ),
        ],
      ),
      _Section(
        title: l10n.languages,
        text: l10n.languagesText,
        children: [
          _Chips(
            identity.languageChoices,
            chosen: _languages,
            max: identity.languageChoices.length,
            onTap: (value) => _toggle('languages', _languages, value),
          ),
        ],
      ),
    ];
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        Text(l10n.identityText, style: TextStyle(color: context.crush.muted)),
        for (final card in cards) ...[const SizedBox(height: 16), card],
      ],
    );
  }
}

class _Section extends StatelessWidget {
  const _Section({
    required this.title,
    required this.text,
    required this.children,
  });

  final String title;
  final String text;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 10,
        children: [
          Text(title, style: context.headline(22)),
          Text(text, style: TextStyle(color: context.crush.muted)),
          ...children,
        ],
      ),
    ),
  );
}

/// "My qualities 3/5"
class _Counted extends StatelessWidget {
  const _Counted(this.label, this.count, this.max);

  final String label;
  final int count;
  final int max;

  @override
  Widget build(BuildContext context) => Row(
    children: [
      Expanded(
        child: Text(
          label,
          style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
        ),
      ),
      Text(
        context.l10n.pickedOf(count, max),
        style: TextStyle(
          fontWeight: FontWeight.w600,
          color: context.crush.accent,
        ),
      ),
    ],
  );
}

class _Groups extends StatelessWidget {
  const _Groups(
    this.groups, {
    required this.chosen,
    required this.max,
    required this.onTap,
  });

  final List<OptionGroup> groups;
  final Set<Object> chosen;
  final int max;
  final ValueChanged<Object> onTap;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 8,
    children: [
      for (final group in groups) ...[
        Text(
          group.label,
          style: TextStyle(fontSize: 13, color: context.crush.muted),
        ),
        _Chips(group.options, chosen: chosen, max: max, onTap: onTap),
      ],
    ],
  );
}

/// Chips to pick from. With [max] chosen the others rest.
class _Chips extends StatelessWidget {
  const _Chips(
    this.options, {
    required this.chosen,
    required this.max,
    required this.onTap,
  });

  final List<Option> options;
  final Set<Object> chosen;
  final int max;
  final ValueChanged<Object> onTap;

  @override
  Widget build(BuildContext context) => Wrap(
    spacing: 8,
    runSpacing: 4,
    children: [
      for (final option in options)
        FilterChip(
          label: Text(option.label),
          selected: chosen.contains(option.value),
          onSelected: chosen.length >= max && !chosen.contains(option.value)
              ? null
              : (_) => onTap(option.value),
        ),
    ],
  );
}
