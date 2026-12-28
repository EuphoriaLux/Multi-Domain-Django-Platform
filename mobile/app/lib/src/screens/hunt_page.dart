import 'dart:async';

import 'package:flutter/services.dart';
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';

import '../guide.dart';
import '../hunt.dart';
import '../links.dart';
import '../photos.dart';
import '../scope.dart';
import '../theme.dart';
import '../way_finder.dart';
import '../widgets.dart';
import 'scanner_page.dart';
import 'walk_view.dart';

/// Crush Cache: teams form, find one station after the other on foot, answer
/// questions there and see how they did. One page for all of it, because the
/// coach and the teammates move it on as well.
class HuntPage extends StatefulWidget {
  const HuntPage(this.eventId, {super.key, this.notice});

  final int eventId;

  /// Something to say first, about a code scanned outside the app.
  final String? notice;

  @override
  State<HuntPage> createState() => _HuntPageState();
}

class _HuntPageState extends State<HuntPage> {
  late final _hunt = LiveHunt(context.session.api, widget.eventId)
    ..onNotice = _say
    ..onArrival = _onArrival
    ..onOpened = _comeBack;
  late final _walk = LiveWalk(context.session.api, widget.eventId)
    ..onPhase = _onPhase;
  late final _guide = Guide(
    context.session.api,
    widget.eventId,
    onArrived: _reload,
    onOutdated: _reload,
  );
  late final _lifecycle = AppLifecycleListener(onHide: _pause, onShow: _open);

  bool _isWalkOpen = false;

  /// The station the team has just reached, for the moment that says so.
  String? _arrivedAt;
  Timer? _arrival;

  @override
  void initState() {
    super.initState();
    _lifecycle;
    _hunt.addListener(_follow);
    _walk.addListener(_follow);
    _open();
    if (widget.notice case final notice?) {
      WidgetsBinding.instance.addPostFrameCallback((_) => _say(notice));
    }
  }

  @override
  void dispose() {
    _arrival?.cancel();
    _lifecycle.dispose();
    _guide.dispose();
    _walk.dispose();
    _hunt.dispose();
    super.dispose();
  }

  void _open() {
    _hunt.open();
    if (_isWalkOpen) _walk.open();
    _guide.resume();
  }

  void _pause() {
    _hunt.pause();
    _walk.pause();
    _guide.pause();
  }

  void _reload() => _isWalkOpen ? _walk.load() : _hunt.load();

  /// The walk has its own answers, and only on the way is there a station to
  /// be led to.
  void _follow() {
    final hunt = _hunt.answer;
    final isWalk = hunt?.kind == HuntKind.walk;
    if (isWalk != _isWalkOpen) {
      _isWalkOpen = isWalk;
      isWalk ? _walk.open() : _walk.pause();
    }
    final station = hunt?.play?.station;
    final walk = isWalk ? _walk.answer : null;
    _guide.leadTo(switch (walk?.phase) {
      WalkPhase.navigate => walk!.stationId,
      null
          when station != null &&
              station.needsLocation &&
              !_hasReachedStation(_hunt.celebration) =>
        station.id,
      _ => null,
    });
  }

  static bool _hasReachedStation(HuntCelebration? celebration) =>
      celebration != null && celebration.kind != CelebrationKind.answer;

  void _say(String text) {
    if (mounted) showMessage(context, text);
  }

  /// Closes the large map, the scanner and the like.
  void _comeBack() {
    final page = ModalRoute.of(context);
    Navigator.of(context).popUntil((route) => route == page || route.isFirst);
  }

  void _onArrival(String station) {
    playArrival();
    _comeBack();
    setState(() => _arrivedAt = station);
    _arrival?.cancel();
    _arrival = Timer(const Duration(milliseconds: 2400), () {
      setState(() => _arrivedAt = null);
    });
  }

  void _onPhase(Walk before) {
    _comeBack();
    before.phase == WalkPhase.navigate
        ? playArrival()
        : HapticFeedback.vibrate();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _hunt,
    builder: (context, _) {
      final hunt = _hunt.answer;
      final team = hunt?.team;
      return Stack(
        children: [
          CrushScaffold(
            title: hunt?.title ?? 'Crush Cache',
            actions: [
              if (team != null && hunt!.kind != HuntKind.lobby)
                IconButton(
                  onPressed: () => _showTeam(hunt, team),
                  icon: const Icon(Icons.groups_outlined),
                  tooltip: context.l10n.huntYourTeam,
                ),
            ],
            body: Column(
              children: [
                if (_hunt.isOffline) const ReconnectingBar(),
                Expanded(
                  child: switch ((hunt, _hunt.error)) {
                    (final hunt?, _) => _content(hunt),
                    (_, final error?) => ErrorNotice(
                      error,
                      onRetry: _hunt.load,
                    ),
                    _ => const Center(child: CircularProgressIndicator()),
                  },
                ),
              ],
            ),
          ),
          if (_arrivedAt case final station?) _Arrival(station),
        ],
      );
    },
  );

  Widget _content(Hunt hunt) {
    if (_hunt.celebration case final celebration?
        when celebration.kind != CelebrationKind.answer) {
      return _Celebration(
        celebration,
        total: hunt.result?.points ?? hunt.play?.points ?? 0,
        onGoOn: _hunt.goOn,
      );
    }
    return switch (hunt.kind) {
      HuntKind.lobby => _Lobby(_hunt, hunt, hunt.lobby!),
      HuntKind.play => _Play(_hunt, _guide, hunt.play!),
      HuntKind.walk => WalkView(_walk, _guide, hunt),
      HuntKind.finished => _Finish(hunt, hunt.result!),
    };
  }

  Future<void> _showTeam(Hunt hunt, HuntTeam team) =>
      showModalBottomSheet<void>(
        context: context,
        isScrollControlled: true,
        backgroundColor: context.crush.canvas,
        builder: (sheet) => SafeArea(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 12,
              children: [
                _TeamCard(
                  team,
                  onLeave: () async {
                    Navigator.pop(sheet);
                    await _leave(context, _hunt);
                  },
                ),
                _Links(hunt),
              ],
            ),
          ),
        ),
      );
}

Future<void> _leave(BuildContext context, LiveHunt live) async {
  final l10n = context.l10n;
  final isSure = await confirm(
    context,
    title: '${l10n.huntLeave}?',
    text: l10n.huntLeaveText,
    yes: l10n.huntLeave,
  );
  if (isSure && context.mounted) await attempt(context, live.leave);
}

Color teamColor(String hex) =>
    Color(int.parse('FF${hex.replaceFirst('#', '')}', radix: 16));

/// Colour and name, in lists and headings.
class _TeamName extends StatelessWidget {
  const _TeamName(this.name, this.color, {this.isStrong = false});

  final String name;
  final String color;
  final bool isStrong;

  @override
  Widget build(BuildContext context) => Row(
    spacing: 10,
    children: [
      Icon(Icons.circle, size: 14, color: teamColor(color)),
      Expanded(
        child: Text(
          name,
          style: TextStyle(
            fontWeight: isStrong ? FontWeight.w700 : FontWeight.w500,
          ),
        ),
      ),
    ],
  );
}

class _TeamCard extends StatelessWidget {
  const _TeamCard(this.team, {required this.onLeave, this.isWaiting = false});

  final HuntTeam team;
  final VoidCallback onLeave;
  final bool isWaiting;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final muted = TextStyle(color: context.crush.muted);
    final code = team.joinCode;
    return Card(
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(20),
        side: BorderSide(color: teamColor(team.color), width: 2),
      ),
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          spacing: 10,
          children: [
            Text(l10n.huntYourTeam, style: muted),
            if (teamSymbol(team.name) case final symbol?)
              Icon(symbol, size: 48, color: teamColor(team.color)),
            Text(
              team.name,
              textAlign: TextAlign.center,
              style: context.headline(24),
            ),
            if (code != null) ...[
              MergeSemantics(
                child: Column(
                  children: [
                    Text(l10n.huntJoinCode, style: muted),
                    Text(
                      code,
                      // Read out letter by letter.
                      semanticsLabel: code.split('').join(' '),
                      style: const TextStyle(
                        fontSize: 30,
                        fontWeight: FontWeight.w800,
                        letterSpacing: 6,
                      ),
                    ),
                  ],
                ),
              ),
              TextButton.icon(
                onPressed: () async {
                  await Clipboard.setData(ClipboardData(text: code));
                  if (context.mounted) showMessage(context, l10n.huntCopied);
                },
                icon: const Icon(Icons.copy),
                label: Text(l10n.huntCopyCode),
              ),
            ],
            if (team.members.isNotEmpty)
              Wrap(
                alignment: WrapAlignment.center,
                spacing: 8,
                runSpacing: 8,
                children: [for (final name in team.members) Pill(name)],
              ),
            if (isWaiting)
              Text(l10n.huntWaiting, textAlign: TextAlign.center, style: muted),
            if (team.canLeave)
              TextButton(
                style: TextButton.styleFrom(
                  foregroundColor: context.crush.danger,
                ),
                onPressed: onLeave,
                child: Text(l10n.huntLeave),
              ),
          ],
        ),
      ),
    );
  }
}

/// The two teams of the Christmas walk find each other by these.
IconData? teamSymbol(String name) => switch (name) {
  'Sapin' => Icons.park,
  'Étoile' => Icons.star,
  _ => null,
};

class _Links extends StatelessWidget {
  const _Links(this.hunt);

  final Hunt hunt;

  @override
  Widget build(BuildContext context) => Column(
    children: [
      for (final link in hunt.links)
        TextButton(
          onPressed: () => openPath(context, link.path),
          child: Text(link.label),
        ),
    ],
  );
}

class _Heading extends StatelessWidget {
  const _Heading(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 24, bottom: 8),
    child: Semantics(
      header: true,
      child: Text(text, style: context.headline(20)),
    ),
  );
}

// --------------------------------------------------------------------------
// Before the start
// --------------------------------------------------------------------------

class _Lobby extends StatefulWidget {
  const _Lobby(this.live, this.hunt, this.lobby);

  final LiveHunt live;
  final Hunt hunt;
  final HuntLobby lobby;

  @override
  State<_Lobby> createState() => _LobbyState();
}

class _LobbyState extends State<_Lobby> {
  final _code = TextEditingController();
  final _name = TextEditingController();
  bool _isSending = false;

  @override
  void dispose() {
    _code.dispose();
    _name.dispose();
    super.dispose();
  }

  Future<void> _send(String text, Future<void> Function(String) action) async {
    if (text.trim().isEmpty || _isSending) return;
    FocusScope.of(context).unfocus();
    setState(() => _isSending = true);
    await attempt(context, () => action(text.trim()));
    if (mounted) setState(() => _isSending = false);
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final lobby = widget.lobby;
    final team = widget.hunt.team;
    final muted = TextStyle(color: context.crush.muted, height: 1.45);
    final formsTeams = lobby.canJoin || team?.joinCode != null;
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 20, 16, 32),
      children: [
        Text(
          '${widget.hunt.game} · ${widget.hunt.event}',
          style: TextStyle(
            color: context.crush.accent,
            fontWeight: FontWeight.w600,
          ),
        ),
        const SizedBox(height: 4),
        Text(widget.hunt.title, style: context.headline(28)),
        if (lobby.text case final text?) ...[
          const SizedBox(height: 10),
          Text(text, style: muted),
        ],
        const SizedBox(height: 18),
        if (lobby.title case final title?)
          StatusCard(
            title: title,
            text: [
              ?lobby.note,
              if (lobby.isWaiting && team == null) l10n.huntWaiting,
            ].join('\n'),
            tone: lobby.isRegistered ? 'info' : 'warning',
            children: [
              if (!lobby.isRegistered)
                OutlinedButton(
                  onPressed: () => openPath(context, widget.hunt.eventPath),
                  child: Text(l10n.huntViewEvent),
                ),
            ],
          )
        else if (lobby.note case final note?) ...[
          Text(note, style: muted),
          const SizedBox(height: 14),
        ],
        if (team != null)
          _TeamCard(
            team,
            isWaiting: lobby.isWaiting,
            onLeave: () => _leave(context, widget.live),
          ),
        if (lobby.canJoin) _join(context),
        if (lobby.isWaiting && formsTeams) ...[
          const SizedBox(height: 20),
          _Step(Icons.groups_outlined, l10n.huntHowTeam, l10n.huntHowTeamText),
          _Step(
            Icons.explore_outlined,
            l10n.huntHowClues,
            l10n.huntHowCluesText,
          ),
          _Step(
            Icons.extension_outlined,
            l10n.huntHowPoints,
            l10n.huntHowPointsText,
          ),
        ],
        if (lobby.teams.isNotEmpty) ...[
          _Heading(l10n.huntTeams(lobby.teams.length)),
          for (final other in lobby.teams)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 8),
              child: MergeSemantics(
                child: Row(
                  children: [
                    Expanded(child: _TeamName(other.name, other.color)),
                    Text(
                      lobby.teamSize == null
                          ? '${other.count}'
                          : '${other.count}/${lobby.teamSize}',
                      style: muted,
                    ),
                  ],
                ),
              ),
            ),
        ],
        _Links(widget.hunt),
      ],
    );
  }

  Widget _join(BuildContext context) {
    final l10n = context.l10n;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 12,
          children: [
            Text(l10n.huntJoinTitle, style: context.headline(22)),
            CodeField(
              controller: _code,
              label: l10n.huntTeamCode,
              button: l10n.huntJoin,
              onSubmit: _isSending
                  ? null
                  : (code) => _send(code, widget.live.join),
            ),
            Text(
              l10n.huntOrNew,
              textAlign: TextAlign.center,
              style: TextStyle(color: context.crush.muted),
            ),
            TextField(
              controller: _name,
              maxLength: 100,
              textCapitalization: TextCapitalization.words,
              textInputAction: TextInputAction.done,
              onSubmitted: (name) => _send(name, widget.live.create),
              decoration: InputDecoration(
                labelText: l10n.huntTeamName,
                border: const OutlineInputBorder(),
                counterText: '',
              ),
            ),
            FilledButton(
              onPressed: _isSending
                  ? null
                  : () => _send(_name.text, widget.live.create),
              child: Text(l10n.huntCreate),
            ),
          ],
        ),
      ),
    );
  }
}

class _Step extends StatelessWidget {
  const _Step(this.icon, this.title, this.text);

  final IconData icon;
  final String title;
  final String text;

  @override
  Widget build(BuildContext context) => ListTile(
    contentPadding: EdgeInsets.zero,
    leading: Icon(icon, color: context.crush.accent),
    title: Text(title, style: const TextStyle(fontWeight: FontWeight.w600)),
    subtitle: Text(text, style: TextStyle(color: context.crush.muted)),
  );
}

// --------------------------------------------------------------------------
// From station to station
// --------------------------------------------------------------------------

class _Play extends StatelessWidget {
  const _Play(this.live, this.guide, this.play);

  final LiveHunt live;
  final Guide guide;
  final HuntPlay play;

  @override
  Widget build(BuildContext context) {
    final station = play.station;
    if (station == null) return Notice(title: context.l10n.huntWaiting);
    final question = play.question;
    return ListView(
      // The next station and the next question start at the top again.
      key: ValueKey((station.id, question?.id)),
      padding: const EdgeInsets.fromLTRB(16, 16, 16, 32),
      children: [
        _StationHeader(play, station),
        const SizedBox(height: 14),
        if (question != null)
          _Question(live, question, key: ValueKey(question.id))
        else if (!station.isUnlocked)
          ..._way(context, station),
      ],
    );
  }

  List<Widget> _way(BuildContext context, HuntStation station) {
    final l10n = context.l10n;
    final map = station.map;
    return [
      if (station.text case final text?) ...[
        Text(text, style: const TextStyle(fontSize: 16, height: 1.5)),
        const SizedBox(height: 14),
      ],
      if (station.photoUrl case final url?) ...[
        ClipRRect(
          borderRadius: BorderRadius.circular(20),
          child: Image.network(
            url,
            headers: context.session.api.photoHeaders(url),
            semanticLabel: station.name,
            errorBuilder: (_, _, _) => const SizedBox.shrink(),
          ),
        ),
        const SizedBox(height: 14),
      ],
      if (station.needsLocation) ...[
        WayFinder(guide, showsWay: station.showsWay),
        const SizedBox(height: 14),
      ],
      if (map != null) ...[
        ClipRRect(
          borderRadius: BorderRadius.circular(20),
          child: SizedBox(
            height: 300,
            child: HuntMapView(
              map,
              guide,
              key: ValueKey(station.id),
              onLarge: () =>
                  openScreen(context, LargeMapPage(station.name, map, guide)),
            ),
          ),
        ),
        const SizedBox(height: 14),
      ],
      if (station.needsCode)
        Card(
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 14,
              children: station.needsLocation
                  ? [
                      Text(
                        l10n.huntCodeLater,
                        style: TextStyle(color: context.crush.muted),
                      ),
                    ]
                  : [
                      Text(
                        l10n.huntFindCode,
                        style: const TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                      FilledButton.icon(
                        onPressed: () => openScreen(
                          context,
                          ScannerPage(onCode: (code) => _scan(context, code)),
                        ),
                        icon: const Icon(Icons.qr_code_scanner),
                        label: Text(l10n.huntScan),
                      ),
                    ],
            ),
          ),
        ),
    ];
  }

  Future<bool> _scan(BuildContext context, String code) async =>
      await attempt(context, () async {
        await live.scan(code);
        return true;
      }) ??
      false;
}

class _StationHeader extends StatelessWidget {
  const _StationHeader(this.play, this.station);

  final HuntPlay play;
  final HuntStation station;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        gradient: CrushColors.dark.brandGradient,
        borderRadius: BorderRadius.circular(20),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 8,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  l10n.huntStation(station.order, play.stations),
                  style: const TextStyle(
                    color: Colors.white,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
              Text(
                l10n.huntPoints(play.points),
                semanticsLabel: l10n.huntTeamPoints(play.points),
                style: const TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.w800,
                ),
              ),
            ],
          ),
          Semantics(
            header: true,
            child: Text(
              station.name,
              style: context.headline(26, color: Colors.white),
            ),
          ),
          ExcludeSemantics(
            child: LinearProgressIndicator(
              value: (station.order - 1) / play.stations,
              minHeight: 6,
              borderRadius: BorderRadius.circular(3),
              color: Colors.white,
              backgroundColor: Colors.white24,
            ),
          ),
        ],
      ),
    );
  }
}

class _Question extends StatefulWidget {
  const _Question(this.live, this.question, {super.key});

  final LiveHunt live;
  final HuntQuestion question;

  @override
  State<_Question> createState() => _QuestionState();
}

class _QuestionState extends State<_Question> {
  late final _answer = TextEditingController(text: widget.question.lastAnswer);
  String? _choice;
  bool _isSending = false;

  @override
  void dispose() {
    _answer.dispose();
    super.dispose();
  }

  Future<void> _run(Future<void> Function() action) async {
    if (_isSending) return;
    FocusScope.of(context).unfocus();
    setState(() => _isSending = true);
    await attempt(context, action);
    if (mounted) setState(() => _isSending = false);
  }

  Future<void> _reply(String answer) async {
    if (answer.trim().isEmpty) return;
    await _run(() => widget.live.reply(widget.question, answer.trim()));
  }

  Future<void> _takePhoto() async {
    final photo = await pickPhoto(
      context,
      ImageSource.camera,
      camera: CameraDevice.rear,
      size: 1600,
    );
    if (photo == null || !mounted) return;
    final Uint8List bytes = await photo.readAsBytes();
    if (!mounted) return;
    await _run(
      () => widget.live.sendPhoto(widget.question, bytes, filename: photo.name),
    );
  }

  Future<void> _askForHint(HuntHint hint) async {
    final l10n = context.l10n;
    final isSure = await confirm(
      context,
      title: l10n.huntHint(hint.number, hint.cost),
      text: l10n.huntHintQuestion(hint.cost),
      yes: l10n.huntHintReveal,
    );
    if (!isSure || !mounted) return;
    await _run(() => widget.live.askForHint(widget.question, hint));
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final question = widget.question;
    final muted = TextStyle(color: context.crush.muted);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 14,
      children: [
        if (widget.live.celebration case final celebration?)
          Semantics(
            liveRegion: true,
            child: StatusCard(
              title: l10n.huntCorrect,
              text: celebration.text ?? '',
              tone: 'success',
            ),
          ),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 14,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        question.total > 1
                            ? l10n.huntQuestion(question.number, question.total)
                            : '',
                        style: muted,
                      ),
                    ),
                    Text(l10n.huntPoints(question.points), style: muted),
                  ],
                ),
                Text(
                  question.text,
                  style: const TextStyle(
                    fontSize: 18,
                    height: 1.4,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                ...switch (question.kind) {
                  QuestionKind.choice => _choices(context),
                  QuestionKind.photo => _photo(context),
                  QuestionKind.text => _text(context),
                },
                if (widget.live.isWrong)
                  Semantics(
                    liveRegion: true,
                    child: Text(
                      l10n.huntWrong(question.tries),
                      textAlign: TextAlign.center,
                      style: TextStyle(
                        color: context.crush.danger,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  )
                else if (question.tries > 0)
                  Text(
                    l10n.huntTries(question.tries),
                    textAlign: TextAlign.center,
                    style: muted,
                  ),
              ],
            ),
          ),
        ),
        if (question.hints.isNotEmpty) ...[
          Text(l10n.huntHints, style: muted),
          for (final hint in question.hints)
            if (hint.text case final text?)
              StatusCard(
                title: l10n.huntHint(hint.number, hint.cost),
                text: text,
              )
            else
              OutlinedButton.icon(
                onPressed: _isSending ? null : () => _askForHint(hint),
                icon: const Icon(Icons.lightbulb_outline),
                label: Text(l10n.huntHint(hint.number, hint.cost)),
              ),
        ],
      ],
    );
  }

  Widget _submit(BuildContext context, String? answer) => FilledButton(
    onPressed: _isSending || answer == null || answer.trim().isEmpty
        ? null
        : () => _reply(answer),
    child: Text(context.l10n.huntSend),
  );

  List<Widget> _choices(BuildContext context) => [
    RadioGroup<String>(
      groupValue: _choice,
      onChanged: (key) => setState(() => _choice = key),
      child: Column(
        children: [
          for (final option in widget.question.options)
            RadioListTile(
              contentPadding: EdgeInsets.zero,
              value: option.key,
              enabled: !_isSending,
              title: Text(option.text),
            ),
        ],
      ),
    ),
    _submit(context, _choice),
  ];

  List<Widget> _text(BuildContext context) => [
    TextField(
      controller: _answer,
      autocorrect: false,
      enableSuggestions: false,
      textInputAction: TextInputAction.send,
      onSubmitted: _reply,
      style: const TextStyle(fontSize: 18),
      decoration: InputDecoration(
        labelText: context.l10n.huntAnswer,
        border: const OutlineInputBorder(),
      ),
    ),
    ValueListenableBuilder(
      valueListenable: _answer,
      builder: (context, answer, _) => _submit(context, answer.text),
    ),
  ];

  List<Widget> _photo(BuildContext context) => [
    FilledButton.icon(
      onPressed: _isSending ? null : _takePhoto,
      icon: const Icon(Icons.photo_camera_outlined),
      label: Text(
        _isSending ? context.l10n.photoUploading : context.l10n.photoTake,
      ),
    ),
  ];
}

// --------------------------------------------------------------------------
// The good moments
// --------------------------------------------------------------------------

/// For two seconds, over everything else.
class _Arrival extends StatelessWidget {
  const _Arrival(this.station);

  final String station;

  @override
  Widget build(BuildContext context) => Positioned.fill(
    child: Material(
      child: DecoratedBox(
        decoration: BoxDecoration(gradient: CrushColors.dark.brandGradient),
        child: Semantics(
          liveRegion: true,
          container: true,
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            spacing: 12,
            children: [
              Image.asset(
                'assets/ghost_party.png',
                width: 140,
                excludeFromSemantics: true,
              ),
              Text(
                context.l10n.huntArrived,
                textAlign: TextAlign.center,
                style: context.headline(36, color: Colors.white),
              ),
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 32),
                child: Text(
                  station,
                  textAlign: TextAlign.center,
                  style: const TextStyle(fontSize: 18, color: Colors.white),
                ),
              ),
            ],
          ),
        ),
      ),
    ),
  );
}

class _Celebration extends StatelessWidget {
  const _Celebration(
    this.celebration, {
    required this.total,
    required this.onGoOn,
  });

  final HuntCelebration celebration;
  final int total;
  final VoidCallback onGoOn;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final isDone = celebration.kind == CelebrationKind.hunt;
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(28),
        child: Column(
          spacing: 12,
          children: [
            Image.asset(
              'assets/ghost_party.png',
              width: 140,
              excludeFromSemantics: true,
            ),
            Semantics(
              liveRegion: true,
              child: Text(
                isDone ? l10n.huntDone : l10n.huntStationDone,
                textAlign: TextAlign.center,
                style: context.headline(30),
              ),
            ),
            if (celebration.points case final points?)
              Text(
                '+${l10n.huntPoints(points)}',
                style: TextStyle(
                  fontSize: 38,
                  fontWeight: FontWeight.w800,
                  color: context.crush.accent,
                ),
              ),
            Text(
              l10n.huntTotal(total),
              style: TextStyle(color: context.crush.muted),
            ),
            if (celebration.text case final text?)
              Text(
                text,
                textAlign: TextAlign.center,
                style: const TextStyle(fontSize: 16, height: 1.45),
              ),
            const SizedBox(height: 8),
            FilledButton(
              onPressed: onGoOn,
              child: Text(isDone ? l10n.huntResults : l10n.huntNext),
            ),
          ],
        ),
      ),
    );
  }
}

class _Finish extends StatelessWidget {
  const _Finish(this.hunt, this.result);

  final Hunt hunt;
  final HuntResult result;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final muted = TextStyle(color: context.crush.muted);
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 24, 16, 32),
      children: [
        Image.asset(
          'assets/ghost_party.png',
          height: 110,
          excludeFromSemantics: true,
        ),
        const SizedBox(height: 10),
        Text(
          l10n.huntDone,
          textAlign: TextAlign.center,
          style: context.headline(30),
        ),
        const SizedBox(height: 16),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Column(
              spacing: 6,
              children: [
                Text(hunt.team!.name, style: muted),
                Text(
                  l10n.huntPoints(result.points),
                  style: context.headline(44),
                ),
                if (result.rank case final rank?)
                  Pill(
                    l10n.huntRank(rank, result.ranking.length),
                    icon: Icons.emoji_events_outlined,
                    color: context.crush.warning,
                  ),
              ],
            ),
          ),
        ),
        if (!result.isFinal) ...[
          const SizedBox(height: 12),
          Text(l10n.huntOthers, textAlign: TextAlign.center, style: muted),
        ],
        _Heading(l10n.huntRanking),
        for (final (index, rank) in result.ranking.indexed)
          MergeSemantics(
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 8),
              child: Row(
                spacing: 12,
                children: [
                  Text('${index + 1}.', style: muted),
                  Expanded(
                    child: _TeamName(
                      rank.name,
                      rank.color,
                      isStrong: rank.isMine,
                    ),
                  ),
                  if (rank.hasFinished)
                    Icon(
                      Icons.sports_score,
                      size: 20,
                      color: context.crush.success,
                    ),
                  Text(l10n.huntPoints(rank.points)),
                ],
              ),
            ),
          ),
        _Heading(l10n.huntRoute),
        for (final (index, stop) in result.route.indexed)
          MergeSemantics(
            child: ListTile(
              contentPadding: EdgeInsets.zero,
              leading: Icon(
                stop.isDone
                    ? Icons.check_circle_outline
                    : Icons.radio_button_unchecked,
                color: stop.isDone
                    ? context.crush.success
                    : context.crush.muted,
              ),
              title: Text('${index + 1}. ${stop.name}'),
              subtitle: stop.isDone ? null : Text(l10n.huntNotDone),
              trailing: Text(l10n.huntPoints(stop.points)),
            ),
          ),
        const SizedBox(height: 20),
        FilledButton(
          onPressed: () => openPath(context, hunt.eventPath),
          child: Text(l10n.huntBack),
        ),
        _Links(hunt),
      ],
    );
  }
}

// --------------------------------------------------------------------------
// A code scanned outside the app
// --------------------------------------------------------------------------

/// The phone's own camera opened the address in a station's QR code.
class HuntCodePage extends StatefulWidget {
  const HuntCodePage(this.token, {super.key});

  final String token;

  @override
  State<HuntCodePage> createState() => _HuntCodePageState();
}

class _HuntCodePageState extends State<HuntCodePage> {
  Object? _error;

  @override
  void initState() {
    super.initState();
    _send();
  }

  Future<void> _send() async {
    setState(() => _error = null);
    final Hunt hunt;
    try {
      hunt = Hunt.fromJson(
        await context.session.api.post('/api/app/v1/cache/qr/${widget.token}/'),
      );
    } on Exception catch (error) {
      if (mounted) setState(() => _error = error);
      return;
    }
    if (!mounted) return;
    await Navigator.of(context).pushReplacement(
      MaterialPageRoute<void>(
        builder: (_) => HuntPage(hunt.eventId, notice: hunt.notice),
      ),
    );
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: 'Crush Cache',
    body: switch (_error) {
      final error? => ErrorNotice(error, onRetry: _send),
      null => const Center(child: CircularProgressIndicator()),
    },
  );
}
