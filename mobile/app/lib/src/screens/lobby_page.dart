import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../connect_widgets.dart';
import '../links.dart';
import '../lobby.dart';
import '../safety.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';

/// Who is at the event: during the evening a member can quietly show interest,
/// and for 48 hours afterwards say whom they met. Dark in any case while the
/// event runs, like the website's page.
class LobbyPage extends StatefulWidget {
  const LobbyPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<LobbyPage> createState() => _LobbyPageState();
}

class _LobbyPageState extends State<LobbyPage> {
  static final _lobbyTheme = crushTheme(
    Brightness.dark,
    palette: CrushColors.lobby,
  );

  late final _live = LiveLobby(context.session.api, widget.eventId)
    ..onArrival = _onArrival;
  late final _lifecycle = AppLifecycleListener(
    onHide: _live.pause,
    onShow: _live.open,
  );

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

  void _onArrival(({bool wasThere}) guest) => showMessage(
    context,
    guest.wasThere ? context.l10n.lobbyJoined : context.l10n.lobbyArrived,
  );

  Future<void> _choose(BuildContext context, LobbyPerson person) async {
    final l10n = context.l10n;
    final lobby = _live.lobby!;
    final isRecap = lobby.kind == LobbyKind.recap;
    if (person.isMet) return showMessage(context, l10n.lobbyAlreadyMet);
    if (person.isChosen) {
      return showMessage(
        context,
        isRecap ? l10n.recapDuplicate : l10n.lobbyDuplicate,
      );
    }
    if (!isRecap && lobby.signalsLeft == 0) {
      return showMessage(context, l10n.lobbyNoSignals);
    }
    final answer = await showModalBottomSheet<_Answer>(
      context: context,
      isScrollControlled: true,
      backgroundColor: context.crush.card,
      builder: (_) => _ChooseSheet(_live, person),
    );
    if (answer == null || !context.mounted) return;
    if (answer == _Answer.report) {
      return reportMember(
        context,
        path: '${_live.path}report/',
        fields: {'handle': person.handle},
      );
    }
    final result = await attempt(context, () => _live.choose(person));
    if (!context.mounted) return;
    final text = switch (result) {
      'sent' => l10n.lobbySignalSent,
      'duplicate' => isRecap ? l10n.recapDuplicate : l10n.lobbyDuplicate,
      'quota_exhausted' => l10n.lobbyNoSignals,
      'already_met' => l10n.lobbyAlreadyMet,
      'confirmed' => l10n.recapSent,
      _ => null,
    };
    if (text != null) showMessage(context, text);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _live,
    builder: (context, _) {
      final isLive =
          _live.lobby?.kind == LobbyKind.live ||
          _live.hasJustEnded ||
          (_live.lobby == null && _live.error == null);
      return Theme(
        data: isLive ? _lobbyTheme : Theme.of(context),
        // Below the theme, for the sheets and dialogs too.
        child: Builder(
          builder: (context) => CrushScaffold(
            title: _live.lobby?.kind == LobbyKind.recap && !_live.hasJustEnded
                ? context.l10n.recap
                : context.l10n.lobby,
            body: Column(
              children: [
                if (_live.isOffline) const ReconnectingBar(),
                Expanded(child: _content(context)),
              ],
            ),
          ),
        ),
      );
    },
  );

  Widget _content(BuildContext context) {
    final l10n = context.l10n;
    final lobby = _live.lobby;
    final error = _live.error;
    if (error is ApiException && error.status == 404) return _closed(context);
    if (error != null) return ErrorNotice(error, onRetry: _live.load);
    if (lobby == null) return const Center(child: CircularProgressIndicator());
    if (_live.hasJustEnded) {
      return Notice(
        title: l10n.lobbyEnded,
        text: l10n.lobbyEndedText,
        actions: [
          FilledButton(
            onPressed: _live.openRecap,
            child: Text(l10n.lobbyOpenRecap),
          ),
        ],
      );
    }
    void choose(LobbyPerson person) => _choose(context, person);
    return switch (lobby.kind) {
      LobbyKind.live => _LiveView(_live, onChoose: choose),
      LobbyKind.recap => _RecapView(_live, onChoose: choose),
      LobbyKind.locked => Notice(
        icon: Icons.lock_outline,
        title: lobby.cardTitle!,
        text: lobby.card!.text,
        actions: [
          FilledButton(
            onPressed: () async {
              await openPath(context, lobby.card!.path!);
              await _live.load();
            },
            child: Text(lobby.card!.button!),
          ),
        ],
      ),
      LobbyKind.closed => _closed(context),
    };
  }

  Widget _closed(BuildContext context) {
    final l10n = context.l10n;
    final peoplePath = _live.peoplePath;
    if (peoplePath == null) {
      return Notice(title: l10n.lobbyEnded, text: l10n.lobbyClosed);
    }
    return Notice(
      title: l10n.recapClosed,
      actions: [
        FilledButton(
          onPressed: () => openPath(context, peoplePath),
          child: Text(l10n.recapPeople),
        ),
      ],
    );
  }
}

const _edge = EdgeInsets.symmetric(horizontal: 16);

/// The evening itself.
class _LiveView extends StatelessWidget {
  const _LiveView(this.live, {required this.onChoose});

  final LiveLobby live;
  final ValueChanged<LobbyPerson> onChoose;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final lobby = live.lobby!;
    return CustomScrollView(
      slivers: [
        SliverPadding(
          padding: _edge.copyWith(top: 20),
          sliver: SliverList.list(
            children: [
              Wrap(
                spacing: 12,
                runSpacing: 4,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  Pill(
                    l10n.lobbyLiveLabel,
                    icon: Icons.circle,
                    color: context.crush.accent,
                  ),
                  _Countdown(
                    live,
                    (left) => l10n.lobbyEndsIn(_clock(left)),
                    style: TextStyle(color: context.crush.muted),
                  ),
                ],
              ),
              const SizedBox(height: 10),
              Text(lobby.title, style: context.headline(28)),
              const SizedBox(height: 6),
              Text(
                l10n.lobbyIntro,
                style: TextStyle(color: context.crush.muted),
              ),
              const SizedBox(height: 16),
              if (lobby.isPreview)
                _Panel(
                  child: _TitleAndText(
                    l10n.lobbyPreview,
                    l10n.lobbyPreviewText,
                  ),
                )
              else
                _Ledger(lobby),
              if (lobby.interested > 0) ...[
                const SizedBox(height: 12),
                Align(
                  alignment: AlignmentDirectional.centerStart,
                  child: Pill(
                    l10n.lobbyInterested(lobby.interested),
                    icon: Icons.auto_awesome,
                  ),
                ),
              ],
              if (live.revealed?.name case final name?) ...[
                const SizedBox(height: 12),
                _Reveal(l10n.lobbyMutual(name), onClose: live.hideRevealed),
              ],
              if (lobby.mutuals.isNotEmpty) ...[
                const SizedBox(height: 20),
                _Heading(l10n.lobbyHello, color: context.crush.warning),
                for (final person in lobby.mutuals) ...[
                  const SizedBox(height: 8),
                  _MutualRow(live, person),
                ],
              ],
              const SizedBox(height: 20),
              _Heading(l10n.lobbyPeople),
              const SizedBox(height: 10),
            ],
          ),
        ),
        if (lobby.people.isEmpty)
          SliverToBoxAdapter(child: _Empty(l10n.lobbyEmpty))
        else
          _PeopleGrid(
            lobby,
            // The coach only watches.
            onChoose: lobby.isPreview ? null : onChoose,
          ),
        SliverToBoxAdapter(child: _Footnote(l10n.lobbyPrivacy)),
      ],
    );
  }
}

/// The 48 hours afterwards.
class _RecapView extends StatelessWidget {
  const _RecapView(this.live, {required this.onChoose});

  final LiveLobby live;
  final ValueChanged<LobbyPerson> onChoose;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final lobby = live.lobby!;
    return CustomScrollView(
      slivers: [
        SliverPadding(
          padding: _edge.copyWith(top: 16, bottom: 16),
          sliver: SliverList.list(
            children: [
              Container(
                padding: const EdgeInsets.all(20),
                decoration: BoxDecoration(
                  gradient: CrushColors.dark.brandGradient,
                  borderRadius: BorderRadius.circular(20),
                ),
                child: DefaultTextStyle.merge(
                  style: const TextStyle(color: Colors.white),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 10,
                    children: [
                      Text(
                        l10n.recapTitle,
                        style: context.headline(26, color: Colors.white),
                      ),
                      Text(lobby.title),
                      DecoratedBox(
                        decoration: ShapeDecoration(
                          shape: const StadiumBorder(),
                          color: Colors.white.withValues(alpha: 0.2),
                        ),
                        child: Padding(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 12,
                            vertical: 5,
                          ),
                          child: _Countdown(
                            live,
                            (left) => l10n.recapLeft(_hours(left)),
                            style: const TextStyle(fontWeight: FontWeight.w600),
                          ),
                        ),
                      ),
                      if (lobby.interested > 0)
                        Text(
                          l10n.recapInterested(lobby.interested),
                          style: const TextStyle(fontWeight: FontWeight.w600),
                        ),
                      Text(
                        l10n.recapText,
                        style: const TextStyle(fontSize: 13, height: 1.45),
                      ),
                    ],
                  ),
                ),
              ),
              if (live.revealed?.name case final name?) ...[
                const SizedBox(height: 12),
                _Reveal(
                  l10n.recapMutual(name),
                  onClose: live.hideRevealed,
                  button: l10n.recapPeople,
                  onPressed: () => openPath(context, lobby.peoplePath!),
                ),
              ],
            ],
          ),
        ),
        if (lobby.people.isEmpty)
          SliverToBoxAdapter(child: _Empty(l10n.recapEmpty))
        else
          _PeopleGrid(lobby, onChoose: onChoose),
        if (lobby.people.any((person) => person.isMutual))
          SliverToBoxAdapter(child: _Footnote(l10n.recapNames))
        else
          const SliverToBoxAdapter(child: SizedBox(height: 32)),
      ],
    );
  }
}

String _two(int number) => '$number'.padLeft(2, '0');

String _clock(int seconds) {
  final minutes = seconds ~/ 60;
  final rest = '${_two(minutes % 60)}:${_two(seconds % 60)}';
  return minutes < 60 ? rest : '${minutes ~/ 60}:$rest';
}

String _hours(int seconds) =>
    '${seconds ~/ 3600} h ${_two(seconds ~/ 60 % 60)} min';

class _Countdown extends StatelessWidget {
  const _Countdown(this.live, this.text, {required this.style});

  final LiveLobby live;
  final String Function(int seconds) text;
  final TextStyle style;

  @override
  Widget build(BuildContext context) => ValueListenableBuilder(
    valueListenable: live.secondsLeft,
    builder: (_, left, _) => Text(
      text(left),
      style: style.copyWith(fontFeatures: const [FontFeature.tabularFigures()]),
    ),
  );
}

class _Heading extends StatelessWidget {
  const _Heading(this.text, {this.color});

  final String text;
  final Color? color;

  @override
  Widget build(BuildContext context) => Semantics(
    header: true,
    child: Text(
      text.toUpperCase(),
      semanticsLabel: text,
      style: TextStyle(
        fontSize: 12,
        fontWeight: FontWeight.w700,
        letterSpacing: 1.4,
        color: color ?? context.crush.muted,
      ),
    ),
  );
}

class _Footnote extends StatelessWidget {
  const _Footnote(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: _edge.copyWith(top: 20, bottom: 32),
    child: Text(
      text,
      style: TextStyle(fontSize: 13, height: 1.5, color: context.crush.muted),
    ),
  );
}

class _Empty extends StatelessWidget {
  const _Empty(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(horizontal: 32, vertical: 48),
    child: Text(
      text,
      textAlign: TextAlign.center,
      style: TextStyle(color: context.crush.muted, height: 1.45),
    ),
  );
}

class _Panel extends StatelessWidget {
  const _Panel({required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
    decoration: BoxDecoration(
      color: context.crush.card,
      borderRadius: BorderRadius.circular(18),
      border: Border.all(color: context.crush.border),
    ),
    child: child,
  );
}

class _TitleAndText extends StatelessWidget {
  const _TitleAndText(this.title, this.text);

  final String title;
  final String text;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 2,
    children: [
      Text(title, style: const TextStyle(fontWeight: FontWeight.w600)),
      Text(text, style: TextStyle(fontSize: 13, color: context.crush.muted)),
    ],
  );
}

/// How many signals are left for the evening.
class _Ledger extends StatelessWidget {
  const _Ledger(this.lobby);

  final Lobby lobby;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return _Panel(
      child: Wrap(
        alignment: WrapAlignment.spaceBetween,
        crossAxisAlignment: WrapCrossAlignment.center,
        spacing: 16,
        runSpacing: 10,
        children: [
          _TitleAndText(l10n.lobbySignals, l10n.lobbySignalsText),
          _Signals(left: lobby.signalsLeft, all: lobby.signals),
        ],
      ),
    );
  }
}

class _Signals extends StatelessWidget {
  const _Signals({required this.left, required this.all});

  final int left;
  final int all;

  @override
  Widget build(BuildContext context) {
    final pink = context.crush.accent;
    return Semantics(
      container: true,
      label: context.l10n.lobbySignalsLeft(left, all),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        spacing: 8,
        children: [
          for (var index = 0; index < all; index++)
            Container(
              width: 28,
              height: 28,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: index < left ? pink.withValues(alpha: 0.15) : null,
                border: Border.all(
                  color: index < left
                      ? pink.withValues(alpha: 0.4)
                      : context.crush.border,
                ),
              ),
              child: Icon(
                Icons.auto_awesome,
                size: 15,
                color: index < left ? pink : context.crush.border,
              ),
            ),
        ],
      ),
    );
  }
}

/// Both have chosen each other. Stays until the member closes it.
class _Reveal extends StatelessWidget {
  const _Reveal(
    this.text, {
    required this.onClose,
    this.button,
    this.onPressed,
  });

  final String text;
  final VoidCallback onClose;
  final String? button;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) => Semantics(
    container: true,
    liveRegion: true,
    child: Container(
      padding: const EdgeInsets.fromLTRB(18, 14, 6, 14),
      decoration: BoxDecoration(
        color: Color.alphaBlend(
          context.crush.accent.withValues(alpha: 0.12),
          context.crush.card,
        ),
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: context.crush.accent.withValues(alpha: 0.5)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(text, style: context.headline(19)),
                if (button != null)
                  TextButton(
                    style: TextButton.styleFrom(padding: EdgeInsets.zero),
                    onPressed: onPressed,
                    child: Text(button!),
                  ),
              ],
            ),
          ),
          IconButton(
            onPressed: onClose,
            tooltip: MaterialLocalizations.of(context).closeButtonTooltip,
            icon: Icon(Icons.close, color: context.crush.muted),
          ),
        ],
      ),
    ),
  );
}

class _MutualRow extends StatelessWidget {
  const _MutualRow(this.live, this.person);

  final LiveLobby live;
  final LobbyPerson person;

  @override
  Widget build(BuildContext context) => _Panel(
    child: Row(
      spacing: 12,
      children: [
        ClipRRect(
          borderRadius: BorderRadius.circular(14),
          child: SizedBox.square(
            dimension: 52,
            child: MemberPhotoView(person.photo, small: true),
          ),
        ),
        Expanded(child: Text(person.name ?? '', style: context.headline(18))),
        if (!live.lobby!.isPreview)
          SafetyMenu.inLobby(
            lobbyPath: live.path,
            handle: person.handle,
            name: person.name ?? '',
            onBlocked: live.load,
          ),
      ],
    ),
  );
}

class _PeopleGrid extends StatelessWidget {
  const _PeopleGrid(this.lobby, {required this.onChoose});

  final Lobby lobby;
  final ValueChanged<LobbyPerson>? onChoose;

  @override
  Widget build(BuildContext context) => SliverPadding(
    padding: _edge,
    sliver: SliverGrid.builder(
      gridDelegate: const SliverGridDelegateWithMaxCrossAxisExtent(
        maxCrossAxisExtent: 125,
        mainAxisSpacing: 10,
        crossAxisSpacing: 10,
      ),
      itemCount: lobby.people.length,
      itemBuilder: (_, index) {
        final person = lobby.people[index];
        return _Tile(
          person,
          key: ValueKey(person.handle),
          isRecap: lobby.kind == LobbyKind.recap,
          onTap: onChoose == null ? null : () => onChoose!(person),
        );
      },
    ),
  );
}

/// One photo, and where the two of them stand.
class _Tile extends StatelessWidget {
  const _Tile(this.person, {super.key, required this.isRecap, this.onTap});

  final LobbyPerson person;
  final bool isRecap;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final label = person.isMet
        ? l10n.lobbyMet
        : person.isMutual
        ? person.name
        : person.isChosen && !isRecap
        ? l10n.lobbySent
        : null;
    final border = person.isMet
        ? null
        : person.isMutual
        ? CrushColors.lobby.warning
        : person.isChosen
        ? CrushColors.lobby.accent
        : null;
    return Semantics(
      button: onTap != null,
      label: [
        ?person.name,
        if (label != null && label != person.name)
          label
        else if (person.isChosen && isRecap)
          l10n.recapDuplicate
        else if (person.name == null)
          isRecap ? l10n.recapTile : l10n.lobbyTile,
      ].join(', '),
      excludeSemantics: true,
      onTap: onTap,
      child: Material(
        clipBehavior: Clip.antiAlias,
        color: context.crush.card,
        borderRadius: BorderRadius.circular(18),
        child: Stack(
          fit: StackFit.expand,
          children: [
            ColorFiltered(
              colorFilter: person.isMet
                  ? const ColorFilter.mode(Color(0x73191022), BlendMode.srcATop)
                  : const ColorFilter.mode(
                      Colors.transparent,
                      BlendMode.srcATop,
                    ),
              child: MemberPhotoView(person.photo, width: 420),
            ),
            if (label != null)
              Align(
                alignment: Alignment.bottomCenter,
                child: Container(
                  width: double.infinity,
                  padding: const EdgeInsets.fromLTRB(8, 20, 8, 6),
                  decoration: const BoxDecoration(
                    gradient: LinearGradient(
                      begin: Alignment.topCenter,
                      end: Alignment.bottomCenter,
                      colors: [Color(0x00191022), Color(0xE6191022)],
                    ),
                  ),
                  child: Text(
                    label,
                    maxLines: 3,
                    overflow: TextOverflow.ellipsis,
                    style: label == person.name
                        ? context.headline(15, color: Colors.white)
                        : const TextStyle(fontSize: 11, color: Colors.white),
                  ),
                ),
              ),
            if (person.isChosen && !person.isMet)
              Positioned(
                top: 6,
                right: 6,
                child: Container(
                  width: 24,
                  height: 24,
                  decoration: const BoxDecoration(
                    shape: BoxShape.circle,
                    color: Color(0xCC191022),
                  ),
                  child: Icon(
                    isRecap ? Icons.check : Icons.auto_awesome,
                    size: 14,
                    color: CrushColors.lobby.accent,
                  ),
                ),
              ),
            if (border != null)
              DecoratedBox(
                decoration: BoxDecoration(
                  borderRadius: BorderRadius.circular(18),
                  border: Border.all(color: border, width: 2),
                ),
              ),
            Material(
              type: MaterialType.transparency,
              child: InkWell(onTap: onTap),
            ),
          ],
        ),
      ),
    );
  }
}

enum _Answer { yes, report }

/// The question before a signal or a confirmation. Goes away by itself when
/// the person is no longer there.
class _ChooseSheet extends StatefulWidget {
  const _ChooseSheet(this.live, this.person);

  final LiveLobby live;
  final LobbyPerson person;

  @override
  State<_ChooseSheet> createState() => _ChooseSheetState();
}

class _ChooseSheetState extends State<_ChooseSheet> {
  late final _lobby = widget.live.lobby!;

  @override
  void initState() {
    super.initState();
    widget.live.addListener(_check);
  }

  @override
  void dispose() {
    widget.live.removeListener(_check);
    super.dispose();
  }

  void _check() {
    final now = widget.live.lobby;
    if (now?.kind == _lobby.kind &&
        now!.people.any((person) => person.handle == widget.person.handle)) {
      return;
    }
    widget.live.removeListener(_check);
    Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final isRecap = _lobby.kind == LobbyKind.recap;
    return SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 24, 20, 20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 12,
          children: [
            Center(
              child: ClipRRect(
                borderRadius: BorderRadius.circular(20),
                child: SizedBox.square(
                  dimension: 112,
                  child: MemberPhotoView(widget.person.photo, width: 420),
                ),
              ),
            ),
            Text(
              isRecap ? l10n.recapChoose : l10n.lobbyChoose,
              textAlign: TextAlign.center,
              style: context.headline(22),
            ),
            Text(
              isRecap ? l10n.recapChooseText : l10n.lobbyChooseText,
              textAlign: TextAlign.center,
              style: TextStyle(color: context.crush.muted, height: 1.45),
            ),
            if (!isRecap)
              Wrap(
                alignment: WrapAlignment.center,
                crossAxisAlignment: WrapCrossAlignment.center,
                spacing: 10,
                runSpacing: 6,
                children: [
                  Text(
                    l10n.lobbyLeaves,
                    style: TextStyle(color: context.crush.muted),
                  ),
                  _Signals(left: _lobby.signalsLeft - 1, all: _lobby.signals),
                ],
              ),
            const SizedBox(height: 4),
            FilledButton(
              onPressed: () => Navigator.pop(context, _Answer.yes),
              child: Text(isRecap ? l10n.recapChooseYes : l10n.lobbyChooseYes),
            ),
            OutlinedButton(
              onPressed: () => Navigator.pop(context),
              child: Text(l10n.cancel),
            ),
            TextButton(
              onPressed: () => Navigator.pop(context, _Answer.report),
              child: Text(l10n.lobbyReportPhoto),
            ),
          ],
        ),
      ),
    );
  }
}
