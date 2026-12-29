import 'package:material_ui/material_ui.dart';

import '../dates.dart';
import '../links.dart';
import '../scope.dart';
import '../theme.dart';
import '../voting.dart';
import '../widgets.dart';

/// The guests decide how the evening goes on: how everyone presents themselves
/// and what the speed dating is like. Before, during and after the vote.
class VotingPage extends StatefulWidget {
  const VotingPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<VotingPage> createState() => _VotingPageState();
}

class _VotingPageState extends State<VotingPage> {
  late final _live = LiveVote(context.session.api, widget.eventId);
  late final _lifecycle = AppLifecycleListener(
    onHide: _live.pause,
    onShow: _live.open,
  );

  /// What the member has picked and not sent yet, by category.
  final _picked = <String, int>{};
  bool _isChanging = false;
  bool _isSending = false;

  @override
  void initState() {
    super.initState();
    _lifecycle;
    _live.open();
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _live.dispose();
    super.dispose();
  }

  int? _choice(VoteCategory category) =>
      _picked[category.kind] ?? category.choice;

  bool _isVoting(Vote vote) =>
      vote.kind == VoteKind.open &&
      vote.isCheckedIn &&
      (_isChanging || !vote.hasVoted);

  Future<void> _send(Vote vote) async {
    setState(() => _isSending = true);
    await attempt(context, () async {
      await _live.vote([
        for (final category in vote.categories) _choice(category)!,
      ]);
      _picked.clear();
      _isChanging = false;
    });
    if (mounted) setState(() => _isSending = false);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _live,
    builder: (context, _) {
      final vote = _live.answer;
      return CrushScaffold(
        title: context.l10n.voteTitle,
        body: Column(
          children: [
            if (_live.isOffline) const ReconnectingBar(),
            Expanded(
              child: switch ((vote, _live.error)) {
                (final vote?, _) => _content(context, vote),
                (_, final error?) => ErrorNotice(error, onRetry: _live.load),
                _ => const Center(child: CircularProgressIndicator()),
              },
            ),
            if (vote != null && _isVoting(vote)) _submitBar(context, vote),
          ],
        ),
      );
    },
  );

  Widget _submitBar(BuildContext context, Vote vote) {
    final l10n = context.l10n;
    final isComplete = vote.categories.every((c) => _choice(c) != null);
    return ActionBar(
      children: [
        FilledButton(
          onPressed: isComplete && !_isSending ? () => _send(vote) : null,
          child: Text(
            !isComplete
                ? l10n.voteChooseBoth
                : vote.hasVoted
                ? l10n.voteUpdate
                : l10n.voteSubmit,
            textAlign: TextAlign.center,
          ),
        ),
      ],
    );
  }

  Widget _content(BuildContext context, Vote vote) {
    final l10n = context.l10n;
    final isVoting = _isVoting(vote);
    return ListView(
      // A change of the stage starts at the top again.
      key: ValueKey((vote.kind, isVoting)),
      padding: const EdgeInsets.fromLTRB(16, 20, 16, 32),
      children: [
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: switch (vote.kind) {
            VoteKind.waiting => Pill(
              l10n.voteSoon,
              icon: Icons.schedule,
              color: context.crush.warning,
            ),
            VoteKind.open => Pill(
              l10n.voteOpen,
              icon: Icons.how_to_vote_outlined,
              color: context.crush.success,
            ),
            VoteKind.closed => Pill(
              l10n.voteClosed,
              icon: Icons.lock_outline,
              color: context.crush.muted,
            ),
          },
        ),
        const SizedBox(height: 10),
        Text(vote.title, style: context.headline(26)),
        const SizedBox(height: 16),
        if (vote.kind != VoteKind.closed) ...[
          _Countdown(_live, vote),
          const SizedBox(height: 16),
        ],
        if (!vote.isCheckedIn)
          StatusCard(
            title: l10n.voteCheckIn,
            text: vote.kind == VoteKind.closed
                ? l10n.voteCheckInMissed
                : l10n.voteCheckInText,
            tone: 'warning',
          ),
        if (isVoting)
          for (final category in vote.categories)
            _Ballot(
              category,
              choice: _choice(category),
              onChanged: _isSending
                  ? null
                  : (option) => setState(() => _picked[category.kind] = option),
            )
        else if (vote.isCheckedIn && vote.kind != VoteKind.waiting) ...[
          if (vote.kind == VoteKind.closed)
            ..._outcome(context, vote)
          else
            StatusCard(
              title: l10n.voteThanks,
              text: l10n.voteCanChange,
              tone: 'success',
              children: [
                OutlinedButton(
                  onPressed: () => setState(() => _isChanging = true),
                  child: Text(l10n.voteChange),
                ),
              ],
            ),
          if (vote.voters > 0) ...[
            const SizedBox(height: 20),
            Text(
              vote.kind == VoteKind.closed ? l10n.voteResults : l10n.voteSoFar,
              style: context.headline(22),
            ),
            const SizedBox(height: 8),
            for (final category in vote.categories)
              _Results(category, voters: vote.voters),
          ],
        ] else if (vote.kind != VoteKind.closed) ...[
          const SizedBox(height: 8),
          Text(l10n.voteWhat, style: context.headline(22)),
          const SizedBox(height: 4),
          Text(
            l10n.voteWhatText(vote.minutes),
            style: TextStyle(color: context.crush.muted, height: 1.45),
          ),
          const SizedBox(height: 12),
          for (final category in vote.categories) _Preview(category),
        ],
      ],
    );
  }

  List<Widget> _outcome(BuildContext context, Vote vote) {
    final l10n = context.l10n;
    final [style, twist] = [
      for (final category in vote.categories) category.winner?.name,
    ];
    final path = vote.presentationsPath;
    return [
      if (style == null && twist == null)
        Text(l10n.voteOver, style: context.headline(22))
      else
        for (final category in vote.categories)
          if (category.winner case final winner?) _Winner(category, winner),
      const SizedBox(height: 8),
      if (vote.skipsPresentations)
        StatusCard(title: l10n.voteSkipped, text: l10n.voteSkippedText)
      else if (style != null && twist != null)
        Text(l10n.voteNext(style, twist), style: const TextStyle(height: 1.45)),
      if (path != null) ...[
        if (!vote.hasVoted) ...[
          const SizedBox(height: 8),
          Text(
            l10n.voteMissed,
            style: TextStyle(color: context.crush.muted, height: 1.45),
          ),
        ],
        const SizedBox(height: 16),
        FilledButton(
          onPressed: () => openPath(context, path),
          child: Text(l10n.voteToPresentations),
        ),
      ],
    ];
  }
}

({IconData icon, String name, String text}) _describe(
  BuildContext context,
  VoteCategory category,
) => switch (category.kind) {
  'presentation_style' => (
    icon: Icons.mic_none,
    name: context.l10n.voteStyle,
    text: context.l10n.voteStyleText,
  ),
  _ => (
    icon: Icons.favorite_border,
    name: context.l10n.voteTwist,
    text: context.l10n.voteTwistText,
  ),
};

class _Countdown extends StatelessWidget {
  const _Countdown(this.live, this.vote);

  final LiveVote live;
  final Vote vote;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final isOpen = vote.kind == VoteKind.open;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 18),
      decoration: BoxDecoration(
        gradient: CrushColors.dark.brandGradient,
        borderRadius: BorderRadius.circular(20),
      ),
      child: DefaultTextStyle.merge(
        textAlign: TextAlign.center,
        style: const TextStyle(color: Colors.white),
        child: ValueListenableBuilder(
          valueListenable: live.secondsLeft,
          builder: (_, left, _) => Column(
            children: !isOpen && left == 0
                ? [
                    Text(
                      l10n.voteLate,
                      style: context.headline(20, color: Colors.white),
                    ),
                  ]
                : [
                    Text(isOpen ? l10n.voteTimeLeft : l10n.voteStartsIn),
                    Text(
                      countdown(left),
                      style: const TextStyle(
                        fontSize: 40,
                        fontWeight: FontWeight.w700,
                        fontFeatures: [FontFeature.tabularFigures()],
                      ),
                    ),
                    if (!isOpen)
                      Text(
                        l10n.voteGetReady,
                        style: const TextStyle(fontSize: 13),
                      ),
                  ],
          ),
        ),
      ),
    );
  }
}

class _CategoryCard extends StatelessWidget {
  const _CategoryCard(this.category, {required this.children, this.text});

  final VoteCategory category;
  final String? text;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final about = _describe(context, category);
    return Card(
      margin: const EdgeInsets.only(bottom: 14),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              spacing: 10,
              children: [
                Icon(about.icon, color: context.crush.accent),
                Expanded(
                  child: Semantics(
                    header: true,
                    child: Text(about.name, style: context.headline(19)),
                  ),
                ),
              ],
            ),
            if (text != null) ...[
              const SizedBox(height: 4),
              Text(text!, style: TextStyle(color: context.crush.muted)),
            ],
            const SizedBox(height: 8),
            ...children,
          ],
        ),
      ),
    );
  }
}

/// The choice, before the vote is open.
class _Preview extends StatelessWidget {
  const _Preview(this.category);

  final VoteCategory category;

  @override
  Widget build(BuildContext context) => _CategoryCard(
    category,
    text: _describe(context, category).text,
    children: [
      for (final option in category.options)
        Padding(
          padding: const EdgeInsets.symmetric(vertical: 5),
          child: _OptionText(option),
        ),
    ],
  );
}

class _OptionText extends StatelessWidget {
  const _OptionText(this.option);

  final VoteOption option;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(option.name, style: const TextStyle(fontWeight: FontWeight.w600)),
      Text(
        option.text,
        style: TextStyle(fontSize: 13, height: 1.4, color: context.crush.muted),
      ),
    ],
  );
}

class _Ballot extends StatelessWidget {
  const _Ballot(this.category, {required this.choice, required this.onChanged});

  final VoteCategory category;
  final int? choice;
  final ValueChanged<int>? onChanged;

  @override
  Widget build(BuildContext context) => _CategoryCard(
    category,
    text: _describe(context, category).text,
    children: [
      RadioGroup<int>(
        groupValue: choice,
        onChanged: (option) => onChanged?.call(option!),
        child: Column(
          children: [
            for (final option in category.options) ...[
              if (option.isSkip) ...[
                const Divider(),
                Text(
                  context.l10n.voteOrSkip,
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 12, color: context.crush.muted),
                ),
              ],
              RadioListTile(
                contentPadding: EdgeInsets.zero,
                value: option.id,
                enabled: onChanged != null,
                title: _OptionText(option),
              ),
            ],
          ],
        ),
      ),
    ],
  );
}

class _Winner extends StatelessWidget {
  const _Winner(this.category, this.winner);

  final VoteCategory category;
  final VoteOption winner;

  @override
  Widget build(BuildContext context) => Container(
    margin: const EdgeInsets.only(bottom: 10),
    padding: const EdgeInsets.all(18),
    decoration: BoxDecoration(
      gradient: CrushColors.dark.brandGradient,
      borderRadius: BorderRadius.circular(20),
    ),
    child: MergeSemantics(
      child: Row(
        spacing: 14,
        children: [
          const Icon(
            Icons.emoji_events_outlined,
            color: Colors.white,
            size: 32,
          ),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 2,
              children: [
                Text(
                  _describe(context, category).name,
                  style: const TextStyle(color: Colors.white, fontSize: 13),
                ),
                Text(
                  winner.name,
                  style: context.headline(20, color: Colors.white),
                ),
              ],
            ),
          ),
        ],
      ),
    ),
  );
}

class _Results extends StatelessWidget {
  const _Results(this.category, {required this.voters});

  final VoteCategory category;
  final int voters;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return _CategoryCard(
      category,
      children: [
        for (final option in category.options)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 8),
            child: MergeSemantics(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                spacing: 6,
                children: [
                  Wrap(
                    spacing: 8,
                    runSpacing: 4,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: [
                      Text(
                        option.name,
                        style: const TextStyle(fontWeight: FontWeight.w600),
                      ),
                      if (option.isWinner)
                        Pill(
                          l10n.voteMost,
                          icon: Icons.emoji_events_outlined,
                          color: context.crush.warning,
                        ),
                      if (option.id == category.choice)
                        Pill(l10n.voteYours, icon: Icons.check),
                    ],
                  ),
                  ExcludeSemantics(
                    child: LinearProgressIndicator(
                      value: option.votes / voters,
                      minHeight: 8,
                      borderRadius: BorderRadius.circular(4),
                      color: context.crush.accent,
                      backgroundColor: context.crush.accent.withValues(
                        alpha: 0.12,
                      ),
                    ),
                  ),
                  Text(
                    '${l10n.voteCount(option.votes)} · '
                    '${(option.votes / voters * 100).round()}%',
                    style: TextStyle(fontSize: 13, color: context.crush.muted),
                  ),
                ],
              ),
            ),
          ),
      ],
    );
  }
}
