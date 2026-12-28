import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../dates.dart';
import '../guide.dart';
import '../hunt.dart';
import '../links.dart';
import '../scope.dart';
import '../theme.dart';
import '../way_finder.dart';
import '../widgets.dart';
import 'hunt_page.dart';

/// The hunt in which two teams walk from market to market and everyone talks
/// to everyone. crush.lu has the clock and the phone shows what is on now;
/// anyone in the group may start the next round or send all to the next market.
class WalkView extends StatelessWidget {
  const WalkView(this.live, this.guide, this.hunt, {super.key});

  final LiveWalk live;
  final Guide guide;
  final Hunt hunt;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: live,
    builder: (context, _) {
      final l10n = context.l10n;
      return Column(
        children: [
          if (live.isOffline) const ReconnectingBar(),
          Expanded(
            child: switch ((live.answer, live.error)) {
              (final walk?, _) => _content(context, walk),
              (_, ApiException()) => Notice(
                title: l10n.walkDenied,
                text: l10n.walkDeniedText,
                actions: [
                  FilledButton(
                    onPressed: live.load,
                    child: Text(l10n.tryAgain),
                  ),
                ],
              ),
              (_, final error?) => ErrorNotice(error, onRetry: live.load),
              _ => Center(
                child: Semantics(
                  label: l10n.walkJoining,
                  child: const CircularProgressIndicator(),
                ),
              ),
            },
          ),
        ],
      );
    },
  );

  Widget _content(BuildContext context, Walk walk) {
    final l10n = context.l10n;
    return switch (walk.phase) {
      WalkPhase.blocked => Notice(
        icon: Icons.group_off_outlined,
        title: l10n.walkBlocked,
        text: l10n.walkBlockedText,
      ),
      WalkPhase.finished => Notice(
        title: walk.isSolved ? l10n.walkSolved : l10n.huntOver,
        text: walk.isSolved ? l10n.walkSolvedText : null,
        actions: [
          FilledButton(
            onPressed: () => openPath(context, hunt.eventPath),
            child: Text(l10n.huntBack),
          ),
        ],
      ),
      _ => ListView(
        // What comes next starts at the top again.
        key: ValueKey((walk.phase, walk.round, walk.stationId)),
        padding: const EdgeInsets.fromLTRB(16, 16, 16, 32),
        children: [
          _Header(live, walk, hunt.team!),
          const SizedBox(height: 16),
          _Trail(walk),
          const SizedBox(height: 10),
          Semantics(
            header: true,
            child: Text(walk.stationName ?? '', style: context.headline(24)),
          ),
          const SizedBox(height: 14),
          ...switch (walk.phase) {
            WalkPhase.navigate => [
              if (walk.hint case final hint?) ...[
                Text(hint, style: const TextStyle(fontSize: 16, height: 1.5)),
                const SizedBox(height: 14),
              ],
              WayFinder(guide, showsWay: true),
            ],
            WalkPhase.waiting => [
              StatusCard(
                title: l10n.walkArrived,
                text: l10n.walkArrivedText,
                tone: 'success',
                children: [
                  Align(
                    alignment: AlignmentDirectional.centerStart,
                    child: Pill(l10n.walkTeamsHere(walk.arrivedTeams)),
                  ),
                ],
              ),
            ],
            WalkPhase.change => [
              if (walk.teamsMeet) ...[
                Text(
                  l10n.walkTeamsMeet,
                  style: const TextStyle(fontWeight: FontWeight.w600),
                ),
                const SizedBox(height: 14),
              ],
              _Partner(walk),
              const SizedBox(height: 14),
              if (!walk.isSolo) ...[
                Text(l10n.walkHello, style: const TextStyle(height: 1.45)),
                const SizedBox(height: 8),
              ],
              _GoOn(
                text: l10n.walkStartText,
                label: l10n.walkStart,
                onTap: () => live.startRound(walk.round!),
              ),
            ],
            WalkPhase.leave => [
              Text(l10n.walkLeave, style: context.headline(20)),
              const SizedBox(height: 8),
              _GoOn(
                text: l10n.walkLeaveText,
                label: l10n.walkLeaveNow,
                onTap: () => live.leave(walk.stationId!),
              ),
            ],
            WalkPhase.round => [
              _Partner(walk),
              const SizedBox(height: 14),
              if (walk.task case final task?)
                _Task(task, isSolo: walk.isSolo, key: ValueKey(walk.round)),
            ],
            _ => [_Finale(live, walk)],
          },
        ],
      ),
    };
  }
}

/// A step that counts for the whole group.
class _GoOn extends StatefulWidget {
  const _GoOn({required this.text, required this.label, required this.onTap});

  final String text;
  final String label;
  final Future<void> Function() onTap;

  @override
  State<_GoOn> createState() => _GoOnState();
}

class _GoOnState extends State<_GoOn> {
  bool _isSending = false;

  Future<void> _tap() async {
    setState(() => _isSending = true);
    await attempt(context, widget.onTap);
    if (mounted) setState(() => _isSending = false);
  }

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    spacing: 18,
    children: [
      Text(widget.text, style: const TextStyle(height: 1.45)),
      FilledButton(
        onPressed: _isSending ? null : _tap,
        child: Text(widget.label),
      ),
    ],
  );
}

/// A letter by which partners find each other.
class _Letter extends StatelessWidget {
  const _Letter(this.letter, {required this.color, required this.onColor});

  final String letter;
  final Color color;
  final Color onColor;

  @override
  Widget build(BuildContext context) => MediaQuery.withNoTextScaling(
    child: CircleAvatar(
      radius: 24,
      backgroundColor: color,
      child: Text(
        letter,
        style: TextStyle(
          fontSize: 24,
          fontWeight: FontWeight.w800,
          color: onColor,
        ),
      ),
    ),
  );
}

class _Header extends StatelessWidget {
  const _Header(this.live, this.walk, this.team);

  final LiveWalk live;
  final Walk walk;
  final HuntTeam team;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    const small = TextStyle(color: Colors.white, fontSize: 13);
    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        gradient: CrushColors.dark.brandGradient,
        borderRadius: BorderRadius.circular(20),
      ),
      child: Wrap(
        alignment: WrapAlignment.spaceBetween,
        crossAxisAlignment: WrapCrossAlignment.center,
        spacing: 16,
        runSpacing: 12,
        children: [
          MergeSemantics(
            child: Row(
              mainAxisSize: MainAxisSize.min,
              spacing: 12,
              children: [
                _Letter(
                  walk.seat ?? '',
                  color: Colors.white,
                  onColor: CrushColors.dark.gradient.first,
                ),
                Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(l10n.walkLetter, style: small),
                    Row(
                      mainAxisSize: MainAxisSize.min,
                      spacing: 6,
                      children: [
                        if (teamSymbol(team.name) case final symbol?)
                          Icon(symbol, size: 20, color: Colors.white),
                        Text(
                          team.name,
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 17,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ],
            ),
          ),
          if (walk.phase == WalkPhase.round)
            MergeSemantics(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.end,
                children: [
                  Text(l10n.walkTimeLeft, style: small),
                  ValueListenableBuilder(
                    valueListenable: live.secondsLeft,
                    builder: (_, left, _) => Text(
                      countdown(left),
                      style: const TextStyle(
                        color: Colors.white,
                        fontSize: 34,
                        height: 1.1,
                        fontWeight: FontWeight.w700,
                        fontFeatures: [FontFeature.tabularFigures()],
                      ),
                    ),
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

/// How many markets are done, and the round at this one.
class _Trail extends StatelessWidget {
  const _Trail(this.walk);

  final Walk walk;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final color = context.crush.accent;
    final station = walk.station ?? 1;
    final style = TextStyle(color: color, fontWeight: FontWeight.w700);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 8,
      children: [
        Wrap(
          alignment: WrapAlignment.spaceBetween,
          spacing: 16,
          children: [
            Text(l10n.huntStation(station, Walk.stations), style: style),
            if (walk.round case final round?)
              Text(l10n.walkRound(round, walk.rounds ?? round), style: style),
          ],
        ),
        ExcludeSemantics(
          child: Row(
            spacing: 6,
            children: [
              for (var number = 1; number <= Walk.stations; number++)
                Expanded(
                  child: Container(
                    height: 6,
                    decoration: BoxDecoration(
                      color: color.withValues(
                        alpha: number < station
                            ? 1
                            : number == station
                            ? 0.6
                            : 0.18,
                      ),
                      borderRadius: BorderRadius.circular(3),
                    ),
                  ),
                ),
            ],
          ),
        ),
      ],
    );
  }
}

class _Partner extends StatelessWidget {
  const _Partner(this.walk);

  final Walk walk;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final partner = walk.partner;
    if (partner == null) {
      return walk.isSolo
          ? StatusCard(title: l10n.walkSolo, text: l10n.walkSoloText)
          : const SizedBox.shrink();
    }
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Semantics(
          liveRegion: true,
          container: true,
          child: Row(
            spacing: 14,
            children: [
              _Letter(
                partner.seat,
                color: context.crush.button,
                onColor: context.crush.onButton,
              ),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      walk.phase == WalkPhase.change
                          ? l10n.walkNextPartner
                          : l10n.walkPartner,
                      style: TextStyle(color: context.crush.muted),
                    ),
                    Text(partner.name, style: context.headline(22)),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _Task extends StatefulWidget {
  const _Task(this.task, {super.key, required this.isSolo});

  final WalkTask task;
  final bool isSolo;

  @override
  State<_Task> createState() => _TaskState();
}

class _TaskState extends State<_Task> {
  int _card = 0;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final cards = widget.task.cards;
    final isLast = _card == cards.length - 1;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 14,
      children: [
        Text(widget.task.title, style: context.headline(22)),
        Text(
          widget.task.text,
          style: const TextStyle(fontSize: 16, height: 1.45),
        ),
        if (cards.isNotEmpty)
          Card(
            child: Padding(
              padding: const EdgeInsets.all(20),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                spacing: 12,
                children: [
                  Semantics(
                    liveRegion: true,
                    container: true,
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      spacing: 8,
                      children: [
                        Text(
                          l10n.walkCard(_card + 1, cards.length),
                          style: TextStyle(color: context.crush.muted),
                        ),
                        Text(cards[_card], style: context.headline(20)),
                      ],
                    ),
                  ),
                  if (cards.length > 1)
                    OutlinedButton(
                      onPressed: () =>
                          setState(() => _card = isLast ? 0 : _card + 1),
                      child: Text(
                        isLast ? l10n.walkFirstCard : l10n.walkNextCard,
                      ),
                    ),
                ],
              ),
            ),
          ),
        if (!widget.isSolo)
          Text(
            l10n.walkSkip,
            style: TextStyle(fontSize: 13, color: context.crush.muted),
          ),
      ],
    );
  }
}

class _Finale extends StatefulWidget {
  const _Finale(this.live, this.walk);

  final LiveWalk live;
  final Walk walk;

  @override
  State<_Finale> createState() => _FinaleState();
}

class _FinaleState extends State<_Finale> {
  final _word = TextEditingController();
  bool _isSending = false;

  @override
  void dispose() {
    _word.dispose();
    super.dispose();
  }

  Future<void> _send(String word) async {
    if (_isSending || word.trim().isEmpty) return;
    setState(() => _isSending = true);
    await attempt(context, () => widget.live.solve(word.trim()));
    if (mounted) setState(() => _isSending = false);
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 14,
      children: [
        Text(l10n.walkFinale, style: context.headline(22)),
        Text(
          l10n.walkFinaleText,
          style: const TextStyle(fontSize: 16, height: 1.45),
        ),
        if (widget.walk.clue case final clue?)
          Card(
            child: Padding(
              padding: const EdgeInsets.all(20),
              child: Text(clue, style: context.headline(20)),
            ),
          ),
        TextField(
          controller: _word,
          maxLength: 60,
          autocorrect: false,
          textInputAction: TextInputAction.send,
          onSubmitted: _send,
          style: const TextStyle(fontSize: 18),
          decoration: InputDecoration(
            labelText: l10n.huntAnswer,
            errorText: widget.live.isWrong ? l10n.walkWrong : null,
            border: const OutlineInputBorder(),
            counterText: '',
          ),
        ),
        ValueListenableBuilder(
          valueListenable: _word,
          builder: (context, word, _) => FilledButton(
            onPressed: _isSending || word.text.trim().isEmpty
                ? null
                : () => _send(word.text),
            child: Text(l10n.walkOpen),
          ),
        ),
      ],
    );
  }
}
