import 'dart:math';

import 'package:material_ui/material_ui.dart';

import 'connect_widgets.dart';
import 'scope.dart';
import 'screen_models.dart';
import 'swipe_deck.dart';
import 'theme.dart';

/// Cards that a guest swipes on the coach's phone. The answers stay here.
class ShowcaseView extends StatefulWidget {
  const ShowcaseView(
    this.deck, {
    super.key,
    required this.blocks,
    required this.buttons,
  });

  final DeckBlock deck;

  /// Draws the blocks of a card.
  final Widget Function(List<Block> blocks) blocks;

  /// What there is to do after the last card.
  final List<Widget> buttons;

  @override
  State<ShowcaseView> createState() => _ShowcaseViewState();
}

class _ShowcaseViewState extends State<ShowcaseView> {
  final _answers = <bool>[];

  String _fill(String words, Map<String, int> numbers) => numbers.entries.fold(
    words,
    (words, number) => words.replaceAll('{${number.key}}', '${number.value}'),
  );

  @override
  Widget build(BuildContext context) {
    final deck = widget.deck;
    final total = deck.cards.length;
    final index = _answers.length;
    if (index == total) return _end(context);
    // Card and buttons fit on the screen, and the texts on the card.
    final height = max(
      MediaQuery.sizeOf(context).height * 0.58,
      MediaQuery.textScalerOf(context).scale(320),
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 12,
      children: [
        Text(
          _fill(deck.progress, {'current': index + 1, 'total': total}),
          textAlign: TextAlign.center,
          style: const TextStyle(fontWeight: FontWeight.w600),
        ),
        SwipeStack(
          height: height,
          front: (lean) => _card(context, index, height, lean),
          next: index + 1 < total ? _card(context, index + 1, height) : null,
          onAnswer: (isYes) => setState(() => _answers.add(isYes)),
          layout: (cards, answer) => Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            spacing: 12,
            children: [
              cards,
              Row(
                spacing: 12,
                children: [
                  Expanded(
                    child: OutlinedButton(
                      onPressed: () => answer(false),
                      child: Text(deck.no, textAlign: TextAlign.center),
                    ),
                  ),
                  Expanded(
                    child: FilledButton(
                      onPressed: () => answer(true),
                      child: Text(deck.yes, textAlign: TextAlign.center),
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
        _undo(),
      ],
    );
  }

  Widget _undo() => TextButton(
    onPressed: _answers.isEmpty ? null : () => setState(_answers.removeLast),
    child: Text(widget.deck.undo),
  );

  Widget _card(
    BuildContext context,
    int index,
    double height, [
    double lean = 0,
  ]) {
    final (:member, :blocks) = widget.deck.cards[index];
    final label = context.l10n.photoOf(member.name);
    return Card(
      // A new card starts at its top again.
      key: ValueKey(index),
      margin: EdgeInsets.zero,
      clipBehavior: Clip.antiAlias,
      child: SizedBox(
        height: height,
        child: Stack(
          fit: StackFit.expand,
          children: [
            SingleChildScrollView(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  SizedBox(
                    height: height * 0.62,
                    child: MemberPhotoView(
                      member.photos.firstOrNull,
                      label: label,
                    ),
                  ),
                  if (member.photos.length > 1)
                    Padding(
                      padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
                      child: Row(
                        spacing: 8,
                        children: [
                          for (final photo in member.photos.skip(1))
                            Expanded(
                              child: AspectRatio(
                                aspectRatio: 1,
                                child: ClipRRect(
                                  borderRadius: BorderRadius.circular(12),
                                  child: MemberPhotoView(photo, label: label),
                                ),
                              ),
                            ),
                        ],
                      ),
                    ),
                  Padding(
                    padding: const EdgeInsets.all(16),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      spacing: 12,
                      children: [MemberFacts(member), widget.blocks(blocks)],
                    ),
                  ),
                ],
              ),
            ),
            if (lean != 0)
              SwipeStamp(lean, yes: widget.deck.yes, no: widget.deck.no),
          ],
        ),
      ),
    );
  }

  Widget _end(BuildContext context) {
    final deck = widget.deck;
    final liked = [
      for (final (index, isYes) in _answers.indexed)
        if (isYes) deck.cards[index].member.name,
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 12,
      children: [
        Text(
          _fill(deck.summary, {
            'count': liked.length,
            'total': deck.cards.length,
          }),
          textAlign: TextAlign.center,
          style: context.headline(24),
        ),
        if (liked.isNotEmpty)
          Text(liked.join(', '), textAlign: TextAlign.center),
        Text(
          deck.end,
          textAlign: TextAlign.center,
          style: TextStyle(color: context.crush.muted),
        ),
        ...widget.buttons,
        _undo(),
      ],
    );
  }
}
