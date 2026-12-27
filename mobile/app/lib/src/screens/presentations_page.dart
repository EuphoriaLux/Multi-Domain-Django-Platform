import 'package:material_ui/material_ui.dart';

import '../scope.dart';
import '../theme.dart';
import '../voting.dart';
import '../widgets.dart';

/// The presentation round: who is on stage, how long still, and the member's
/// first impression of them, which nobody else ever sees.
class PresentationsPage extends StatefulWidget {
  const PresentationsPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<PresentationsPage> createState() => _PresentationsPageState();
}

class _PresentationsPageState extends State<PresentationsPage> {
  late final _live = LiveRound(context.session.api, widget.eventId);
  late final _lifecycle = AppLifecycleListener(
    onHide: _live.pause,
    onShow: _live.open,
  );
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

  Future<void> _say(Presenter presenter, {required bool liked}) async {
    setState(() => _isSending = true);
    await attempt(
      context,
      () => _live.sayFirstImpression(presenter, liked: liked),
    );
    if (mounted) setState(() => _isSending = false);
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.presentations,
    body: ListenableBuilder(
      listenable: _live,
      builder: (context, _) => Column(
        children: [
          if (_live.isOffline) const ReconnectingBar(),
          Expanded(
            child: switch ((_live.answer, _live.error)) {
              (final round?, _) => _content(context, round),
              (_, final error?) => ErrorNotice(error, onRetry: _live.load),
              _ => const Center(child: CircularProgressIndicator()),
            },
          ),
        ],
      ),
    ),
  );

  Widget _content(BuildContext context, PresentationRound round) {
    final l10n = context.l10n;
    final style = round.style;
    final presenter = round.presenter;
    return ListView(
      key: ValueKey((round.kind, presenter?.id)),
      padding: const EdgeInsets.fromLTRB(16, 20, 16, 32),
      children: [
        Text(round.title, style: context.headline(26)),
        if (round.total > 0) ...[
          const SizedBox(height: 12),
          ExcludeSemantics(
            child: LinearProgressIndicator(
              value: round.done / round.total,
              minHeight: 8,
              borderRadius: BorderRadius.circular(4),
              color: context.crush.accent,
              backgroundColor: context.crush.accent.withValues(alpha: 0.12),
            ),
          ),
          const SizedBox(height: 6),
          Text(
            l10n.presentDone(round.done, round.total),
            style: TextStyle(fontSize: 13, color: context.crush.muted),
          ),
        ],
        const SizedBox(height: 16),
        if (style != null &&
            (round.kind == RoundKind.waiting ||
                round.kind == RoundKind.presenting)) ...[
          Text(
            '${l10n.voteStyle}: ${style.name}',
            style: const TextStyle(fontWeight: FontWeight.w600),
          ),
          Text(style.text, style: TextStyle(color: context.crush.muted)),
          const SizedBox(height: 16),
        ],
        ...switch (round.kind) {
          RoundKind.waiting => [
            _Ghost(
              'waiting',
              title: round.done == 0 ? l10n.presentWaiting : l10n.presentBreak,
              text: round.done == 0 ? l10n.presentWaitingText : null,
            ),
          ],
          RoundKind.skipped => [
            _Ghost(
              'moving',
              title: l10n.voteSkipped,
              text: l10n.voteSkippedText,
            ),
          ],
          RoundKind.presenting => [
            _Stage(
              presenter!,
              live: _live,
              onSaid: _isSending
                  ? null
                  : (liked) => _say(presenter, liked: liked),
            ),
            if (round.next case final next?) ...[
              const SizedBox(height: 14),
              Text(
                l10n.presentNext(next),
                textAlign: TextAlign.center,
                style: TextStyle(color: context.crush.muted),
              ),
            ],
          ],
          RoundKind.finished => [
            _Ghost('party', title: l10n.presentAllDone),
            const SizedBox(height: 14),
            _WhatNow(),
          ],
        },
      ],
    );
  }
}

class _Ghost extends StatelessWidget {
  const _Ghost(this.ghost, {required this.title, this.text});

  final String ghost;
  final String title;
  final String? text;

  @override
  Widget build(BuildContext context) => Semantics(
    container: true,
    liveRegion: true,
    child: Column(
      spacing: 10,
      children: [
        Image.asset(
          'assets/ghost_$ghost.png',
          height: 132,
          excludeFromSemantics: true,
        ),
        Text(title, textAlign: TextAlign.center, style: context.headline(24)),
        if (text != null)
          Text(
            text!,
            textAlign: TextAlign.center,
            style: TextStyle(color: context.crush.muted, height: 1.45),
          ),
      ],
    ),
  );
}

class _Stage extends StatelessWidget {
  const _Stage(this.presenter, {required this.live, required this.onSaid});

  final Presenter presenter;
  final LiveRound live;
  final ValueChanged<bool>? onSaid;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final isMe = presenter.isMe;
    return Container(
      padding: const EdgeInsets.fromLTRB(18, 20, 18, 22),
      decoration: BoxDecoration(
        color: context.crush.card,
        borderRadius: BorderRadius.circular(22),
        border: Border.all(color: context.crush.accent, width: isMe ? 3 : 1),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 14,
        children: [
          if (isMe)
            Center(
              child: Pill(
                l10n.presentMe,
                icon: Icons.mic_none,
                color: context.crush.button,
                filled: true,
              ),
            ),
          Semantics(
            header: true,
            liveRegion: true,
            child: Text(
              presenter.name,
              textAlign: TextAlign.center,
              style: context.headline(32),
            ),
          ),
          _Identity(presenter),
          _Timer(live),
          if (isMe)
            Text(
              l10n.presentMeText,
              textAlign: TextAlign.center,
              style: const TextStyle(height: 1.45),
            )
          else
            _Impression(presenter, onSaid: onSaid),
        ],
      ),
    );
  }
}

/// What they chose to be asked about.
class _Identity extends StatelessWidget {
  const _Identity(this.presenter);

  final Presenter presenter;

  @override
  Widget build(BuildContext context) => Column(
    spacing: 10,
    children: [
      if (presenter.vibe case final vibe?)
        Pill(vibe, icon: Icons.music_note_outlined),
      if (presenter.askMeAbout.isNotEmpty) ...[
        Text(
          context.l10n.askMe,
          style: TextStyle(fontSize: 13, color: context.crush.muted),
        ),
        _pills([for (final label in presenter.askMeAbout) Pill(label)]),
      ],
      if (presenter.qualities.isNotEmpty)
        _pills([
          for (final label in presenter.qualities)
            Pill(label, color: context.crush.success),
        ]),
    ],
  );

  static Widget _pills(List<Widget> pills) => Wrap(
    alignment: WrapAlignment.center,
    spacing: 8,
    runSpacing: 6,
    children: pills,
  );
}

class _Timer extends StatelessWidget {
  const _Timer(this.live);

  final LiveRound live;

  @override
  Widget build(BuildContext context) => ValueListenableBuilder(
    valueListenable: live.secondsLeft,
    builder: (context, left, _) => Text(
      left == 0 ? context.l10n.presentTimeUp : '$left',
      semanticsLabel: left == 0 ? null : context.l10n.presentSeconds(left),
      textAlign: TextAlign.center,
      style: TextStyle(
        fontSize: left == 0 ? 32 : 56,
        height: 1.1,
        fontWeight: FontWeight.w700,
        fontFeatures: const [FontFeature.tabularFigures()],
        color: left <= 10
            ? context.crush.danger
            : left <= 30
            ? context.crush.warning
            : context.crush.accent,
      ),
    ),
  );
}

class _Impression extends StatelessWidget {
  const _Impression(this.presenter, {required this.onSaid});

  final Presenter presenter;
  final ValueChanged<bool>? onSaid;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final isLiked = presenter.isLiked;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 8,
      children: [
        Text(
          l10n.presentImpression,
          textAlign: TextAlign.center,
          style: context.headline(20),
        ),
        Row(
          spacing: 12,
          children: [
            for (final (liked, label, icon) in [
              (true, l10n.presentYes, Icons.favorite),
              (false, l10n.presentPass, Icons.close),
            ])
              Expanded(
                child: _Answer(
                  label,
                  icon: icon,
                  isChosen: isLiked == liked,
                  onPressed: onSaid == null ? null : () => onSaid!(liked),
                ),
              ),
          ],
        ),
        Semantics(
          liveRegion: true,
          child: Text(
            isLiked == null ? l10n.presentAnonymous : l10n.presentSaved,
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 13, color: context.crush.muted),
          ),
        ),
      ],
    );
  }
}

class _Answer extends StatelessWidget {
  const _Answer(
    this.label, {
    required this.icon,
    required this.isChosen,
    required this.onPressed,
  });

  final String label;
  final IconData icon;
  final bool isChosen;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) => Semantics(
    selected: isChosen,
    child: isChosen
        ? FilledButton.icon(
            onPressed: onPressed,
            icon: Icon(icon, size: 20),
            label: Text(label),
          )
        : OutlinedButton.icon(
            onPressed: onPressed,
            icon: Icon(icon, size: 20),
            label: Text(label),
          ),
  );
}

class _WhatNow extends StatelessWidget {
  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(18),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 10,
          children: [
            for (final (icon, text) in [
              (Icons.check_circle_outline, l10n.presentAfter1),
              (Icons.favorite_border, l10n.presentAfter2),
              (Icons.groups_outlined, l10n.presentAfter3),
              (Icons.lock_outline, l10n.presentPrivate),
            ])
              IconLine(icon, text),
          ],
        ),
      ),
    );
  }
}
