import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'chat.dart' show Bubble;
import 'clock_view.dart';
import 'connect_widgets.dart';
import 'form_view.dart';
import 'framing.dart';
import 'game_blocks.dart';
import 'home_cards.dart';
import 'home_models.dart' show CardAction;
import 'links.dart';
import 'live.dart';
import 'media_view.dart';
import 'own_photos.dart';
import 'phone_alerts.dart';
import 'place_map.dart';
import 'quiz_media.dart';
import 'safety.dart';
import 'scope.dart';
import 'score_board.dart';
import 'screen_models.dart';
import 'search_view.dart';
import 'showcase_view.dart';
import 'theme.dart';
import 'ticket_printer.dart';
import 'widgets.dart';

/// Draws a screen that the server describes: `crush_lu/api_member_app_screens.py`.
/// [path] is its address on the website.
class ServerView extends StatefulWidget {
  const ServerView(
    this.path, {
    super.key,
    this.onTitle,
    required this.onMoved,
    required this.onNoScreen,
  });

  final String path;
  final ValueChanged<String>? onTitle;

  /// Another path takes the place of this one.
  final ValueChanged<String> onMoved;

  /// The server has only a page of the website for [path].
  final VoidCallback onNoScreen;

  /// Where the API describes the screen for the website's [path].
  static String addressFor(String path) =>
      '/api/app/v1/screens${withoutLanguage(path)}';

  @override
  State<ServerView> createState() => ServerViewState();
}

class ServerViewState extends State<ServerView> {
  final _page = GlobalKey<DataPageState<ServerScreen>>();
  final _top = GlobalKey();

  /// Of each form by its button, because two may ask for the same.
  final _answers = <String, FormAnswers>{};

  /// Switches that were tapped, until the server's own state is back.
  final _tapped = <String, bool>{};

  /// What the server showed after an answer. It stays until the member leaves:
  /// loading again would drop what is wrong in their form.
  ServerScreen? _answered;
  bool _isSending = false;
  bool _phoneInBrowser = false;

  Timer? _refresh;
  int? _refreshSeconds;

  /// Somebody else has changed something: the screen is asked for again.
  LiveConnection? _live;
  String? _livePath;
  Timer? _soon;
  final _messages = StreamController<Json>.broadcast();
  late final AppLifecycleListener _lifecycle;

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(
      onHide: () => _live?.stop(),
      onShow: () => _live?.start(),
    );
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _live?.stop();
    _messages.close();
    _soon?.cancel();
    _refresh?.cancel();
    super.dispose();
  }

  void _listen(String? path) {
    if (path == _livePath || !mounted) return;
    _livePath = path;
    _live?.stop();
    _live = null;
    if (path == null) return;
    final api = context.session.api;
    _live = LiveConnection(
      open: () => api.connect(path),
      onMessage: (message) {
        _messages.add(message);
        // They often come several at once.
        _soon ??= Timer(const Duration(milliseconds: 300), () {
          _soon = null;
          reload();
        });
      },
      onChange: () {},
      onRefused: () {},
    )..start();
  }

  Future<void> reload() async => _page.currentState?.reload();

  Future<void> _reloadPhotos() async {
    setState(() => _answered = null);
    await reload();
  }

  Future<Loaded<ServerScreen>> _load() async {
    _refresh?.cancel();
    final returningFromBrowser = _phoneInBrowser;
    try {
      final json = await context.session.api.get(
        ServerView.addressFor(widget.path),
      );
      if (json['path'] case final String path) {
        if (mounted) {
          if (json['message'] case final String message) {
            showMessage(context, message);
          }
          widget.onMoved(path);
        }
        return await _never();
      }
      final screen = ServerScreen.fromJson(json);
      // LuxID or SMS may have confirmed the number outside the app. Keep a
      // WhatsApp answer until this refresh succeeds, or a newer answer arrives.
      if (returningFromBrowser && _phoneInBrowser) {
        _phoneInBrowser = false;
        // "Change phone number" leaves the previous WhatsApp code valid.
        // Cancelling in the browser can bring that same code screen back.
        final asksForCode = screen.forms
            .expand((form) => form.sections)
            .expand((section) => section.fields)
            .any((field) => field.kind == 'code');
        if (asksForCode && _answered != null) return Loaded(_answered!);
        _answered = null;
        if (screen.forms.isEmpty) _answers.clear();
      }
      _refreshSeconds = screen.refresh;
      _listen(screen.socket);
      if (mounted) widget.onTitle?.call(screen.title);
      return Loaded(screen);
    } on ApiException catch (error) {
      // "not_found": the screen exists, but not for this member.
      if (error.status != 404 || error.code == 'not_found') rethrow;
      if (mounted) widget.onNoScreen();
      return await _never();
    } finally {
      _refreshLater();
    }
  }

  /// This screen is on its way out.
  static Future<Loaded<ServerScreen>> _never() =>
      Completer<Loaded<ServerScreen>>().future;

  void _refreshLater() {
    final seconds = _refreshSeconds;
    if (!mounted || seconds == null) return;
    _refresh = Timer(Duration(seconds: seconds), () {
      // Coming back to this screen loads it again, and so goes on.
      final isShown =
          (ModalRoute.isCurrentOf(context) ?? true) &&
          !const {
            AppLifecycleState.hidden,
            AppLifecycleState.paused,
          }.contains(WidgetsBinding.instance.lifecycleState);
      if (isShown) reload();
    });
  }

  /// [more] goes to the server with what the button itself sends.
  FormAnswers _answersOf(FormBlock form) => _answers.putIfAbsent(
    '${form.submit.send} ${form.submit.button}',
    FormAnswers.new,
  );

  Future<void> _run(CardAction action, {FormBlock? form, Json? more}) async {
    FocusManager.instance.primaryFocus?.unfocus();
    if (action.isInstead) {
      if (await _mayLeave()) widget.onMoved(action.path!);
      return;
    }
    if (action.send == null) {
      final path = action.path;
      if (_isHere('/onboarding/phone/') &&
          path != null &&
          (action.isInBrowser || classifyLink(path) == LinkAction.browser)) {
        _phoneInBrowser = true;
      }
      await runAction(context, action);
      return;
    }
    setState(() => _isSending = true);
    final answer = await runAction(
      context,
      action,
      answers: form == null ? more : _answersOf(form).toJson(form.sections),
    );
    if (!mounted) return;
    setState(() => _isSending = false);
    // Refused or not sent. The answers in a form are worth keeping.
    if (answer == null) {
      if (form == null) await _page.currentState?.reload();
      return;
    }
    await _show(SendResult.fromJson(answer));
  }

  Future<void> _flip(SwitchItem item, bool isOn) async {
    setState(() => _tapped[item.key] = isOn);
    final answer = await runAction(
      context,
      item.action,
      answers: {'value': isOn},
    );
    // Quietly: the next switch may be on its way already.
    if (answer != null) await _page.currentState?.reload();
    if (mounted) setState(() => _tapped.remove(item.key));
  }

  /// The next table may be scored before the answer is there.
  Future<bool> _score(CardAction action, Json answers) async {
    final answer = await runAction(context, action, answers: answers);
    if (answer != null) await _page.currentState?.reload();
    return answer != null;
  }

  Future<void> _show(SendResult result) async {
    _phoneInBrowser = false;
    if (result.isOtherMember) return;
    if (result.isSignedOut) return context.session.leave(toSignInAgain: true);
    if (result.ticket case final ticket?
        when ticket.isAsked || context.session.settings.printsTickets) {
      unawaited(attempt(context, () => printTicket(ticket)));
    }
    if (result.screen case final screen?) {
      final wrong = screen.forms.where((form) => form.isWrong).firstOrNull;
      setState(() {
        _answered = screen;
        if (wrong == null) _answers.clear();
      });
      widget.onTitle?.call(screen.title);
      if (wrong == null) return;
      showMessage(context, context.l10n.checkAnswers);
      // The mistakes must be on the screen to be scrolled to.
      await WidgetsBinding.instance.endOfFrame;
      return _answersOf(wrong).showMistake(wrong.sections, _top);
    }
    _answers.clear();
    if (result.path case final path? when !_isHere(path)) {
      widget.onMoved(path);
    } else if (result.goesBack && Navigator.canPop(context)) {
      Navigator.pop(context);
    } else {
      setState(() => _answered = null);
      await _page.currentState?.reload();
    }
  }

  /// The page that took the answers shows itself again.
  bool _isHere(String path) =>
      withoutLanguage(path) == withoutLanguage(widget.path);

  bool get _hasAnswers => _answers.values.any((answers) => !answers.isEmpty);

  /// Asks before answers that were not sent are lost.
  Future<bool> _mayLeave() async {
    if (!_hasAnswers) return true;
    final l10n = context.l10n;
    final isSure = await confirm(
      context,
      title: l10n.leaveQuestion,
      text: l10n.leaveText,
      yes: l10n.leaveYes,
    );
    if (!isSure || !mounted) return false;
    setState(_answers.clear);
    return true;
  }

  Future<void> _leave() async {
    if (await _mayLeave() && mounted) Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !_hasAnswers,
    onPopInvokedWithResult: (didPop, _) {
      if (!didPop) unawaited(_leave());
    },
    child: DataPage<ServerScreen>(
      key: _page,
      load: _load,
      builder: (context, screen) => _content(_answered ?? screen),
    ),
  );

  // Not a lazy list: a question with a mistake is scrolled to, and one that is
  // far away must exist for that.
  Widget _content(ServerScreen screen) => LayoutBuilder(
    builder: (context, view) => SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      reverse: screen.startsAtEnd,
      // From the top, also when there is little on it.
      child: ConstrainedBox(
        constraints: BoxConstraints(minHeight: view.maxHeight),
        child: SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: _column(screen.blocks, key: _top, spacing: 16),
          ),
        ),
      ),
    ),
  );

  Widget _column(List<Block> blocks, {Key? key, required double spacing}) =>
      Column(
        key: key,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: spacing,
        children: _keyed(blocks),
      );

  /// What is open or typed in stays so when the screen refreshes itself and
  /// something new stands above it.
  List<Widget> _keyed(List<Block> blocks) {
    final times = <Object, int>{};
    return [
      for (final block in blocks)
        if (switch (block) {
              // Without the count of what is in it.
              FoldBlock(:final title, :final isOpen) => (
                title.replaceAll(RegExp(r'\d'), ''),
                isOpen,
              ),
              SearchBlock() => SearchBlock,
              DeckBlock() => DeckBlock,
              PlaceMapBlock() => PlaceMapBlock,
              ScoresBlock() => ScoresBlock,
              _ => null,
            }
            case final name?)
          KeyedSubtree(
            key: ValueKey((
              name,
              times.update(name, (time) => time + 1, ifAbsent: () => 0),
            )),
            child: _block(block),
          )
        else
          _block(block),
    ];
  }

  Widget _block(Block block) {
    final muted = TextStyle(color: context.crush.muted);
    return switch (block) {
      HeadingBlock(:final text, :final isSmall) => Text(
        text,
        style: context.headline(isSmall ? 22 : 28),
      ),
      TextBlock(:final text, :final isQuiet) => Text(
        text,
        style: isQuiet ? muted : null,
      ),
      PointsBlock(:final items) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 10,
        children: [
          for (final item in items)
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 10,
              children: [
                Icon(Icons.check, size: 20, color: context.crush.accent),
                Expanded(child: Text(item)),
              ],
            ),
        ],
      ),
      ChipsBlock(:final items) => Wrap(
        spacing: 6,
        runSpacing: 6,
        children: [
          for (final (index, item) in items.indexed)
            Pill(item, color: context.crush.tone(block.toneAt(index))),
        ],
      ),
      StepsBlock() => _Steps(block),
      CardBlock(:final card) => StatusCard(
        title: card.title,
        text: card.text,
        tone: card.tone,
        children: _buttons(card.actions),
      ),
      PanelBlock(:final title, :final blocks) => Card(
        child: Padding(
          padding: const EdgeInsets.all(20),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            spacing: 12,
            children: [
              if (title.isNotEmpty) _panelHead(block),
              _column(blocks, spacing: 12),
            ],
          ),
        ),
      ),
      FoldBlock(:final title, :final blocks, :final isOpen) => ExpansionTile(
        initiallyExpanded: isOpen,
        tilePadding: EdgeInsets.zero,
        childrenPadding: const EdgeInsets.symmetric(vertical: 8),
        shape: const Border(),
        title: Text(title, style: const TextStyle(fontWeight: FontWeight.w600)),
        children: [_column(blocks, spacing: 12)],
      ),
      StagesBlock(:final items) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 14,
        children: [
          for (final (index, stage) in items.indexed)
            _StageRow(stage, number: index + 1),
        ],
      ),
      LinksBlock(:final items) => LinksCard(items),
      PeopleBlock(:final items) => Card(
        child: Column(children: [for (final person in items) _person(person)]),
      ),
      MemberBlock() => _member(block),
      CoachBlock() => _coach(block),
      CoachesBlock(:final items) => Wrap(
        alignment: WrapAlignment.center,
        spacing: 24,
        runSpacing: 16,
        children: [
          for (final coach in items)
            Column(
              spacing: 6,
              children: [CoachPhoto(coach.photoUrl), Text(coach.name)],
            ),
        ],
      ),
      OwnPhotosBlock(:final items) => OwnPhotos(
        items,
        onChanged: _reloadPhotos,
      ),
      MembershipBlock(:final membership) => MembershipCard(membership),
      TableBlock() => _PlanTable(block),
      BarBlock() => _Bar(block),
      FactsBlock(:final rows) => _facts(rows),
      RowsBlock(:final items) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 16,
        children: [for (final item in items) _row(item)],
      ),
      SwitchesBlock(:final items) => Column(
        children: [
          for (final item in items)
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(item.title),
              subtitle: item.text.isEmpty
                  ? null
                  : Text(item.text, style: muted),
              value: _tapped[item.key] ?? item.isOn,
              onChanged: (isOn) => _flip(item, isOn),
            ),
        ],
      ),
      PhoneAlertsBlock() => PhoneAlerts(onChanged: reload),
      ButtonsBlock(:final actions) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 10,
        children: _buttons(actions),
      ),
      ToolsBlock(:final actions) => _tools(actions),
      TabsBlock(:final items) => _tabs(items),
      FormBlock() => _form(block),
      NoticeBlock(:final title, :final text, :final actions) => Notice(
        title: title,
        text: text,
        actions: _buttons(actions),
      ),
      PictureBlock(:final url, :final text) => ClipRRect(
        borderRadius: BorderRadius.circular(16),
        child: PictureView(url, label: text),
      ),
      MediaBlock(:final url, :final text, :final isFilm) => ClipRRect(
        borderRadius: BorderRadius.circular(16),
        child: MediaPlayer(
          url,
          key: ValueKey(url),
          isFilm: isFilm,
          label: text,
        ),
      ),
      BubblesBlock(:final items, :final no) => _conversation(items, no),
      QuizMediaBlock(:final media) => QuizMediaView(
        media,
        key: ValueKey(media.url),
      ),
      ScoresBlock(:final action) => ScoreBoard(
        block,
        messages: _messages.stream,
        onSend: (answers) => _score(action, answers),
      ),
      PuzzleBlock(:final action) => PuzzleView(
        block,
        onOpen: _isSending
            ? null
            : (piece) => _run(action, more: {'piece_index': piece}),
      ),
      TilesBlock(:final items) => TilesView(items),
      ScannerBlock(:final action) => ScannerView(
        isBusy: _isSending,
        onCode: (code) => _run(action, more: {'code': code}),
      ),
      SearchBlock() => SearchView(block, builder: _block),
      PlaceMapBlock() => PlaceMapView(block),
      ClockBlock() => ClockView(block),
      DeckBlock(:final actions) => ShowcaseView(
        block,
        blocks: (blocks) => _column(blocks, spacing: 12),
        buttons: _buttons(actions),
      ),
      TicketPrinterBlock(:final test) => TicketPrinterView(
        block,
        onTest: _isSending ? null : () => _run(test),
      ),
      PhotoChoiceBlock(:final action) => PhotoChoiceView(
        block,
        onPhoto: _isSending
            ? null
            : (photo) => _run(action, more: {'photo': photo}),
      ),
      FramingBlock(:final save, :final reset) => FramingView(
        block,
        key: ValueKey(block.url),
        onSave: _isSending
            ? null
            : (point) => _run(
                save,
                more: {'focus_x': point.x.round(), 'focus_y': point.y.round()},
              ),
        onReset: _isSending || reset == null ? null : () => _run(reset),
      ),
    };
  }

  Widget _conversation(List<ScreenBubble> items, String no) {
    if (items.isEmpty) return Notice(title: no);
    return SelectionArea(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final item in items)
            Bubble(
              isMine: item.isMine,
              note: item.note,
              hasFailed: item.hasFailed,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                spacing: 8,
                children: [
                  for (final block in item.blocks)
                    if (block case MediaBlock(
                      :final url,
                      :final text,
                      :final isFilm,
                    ))
                      MediaPlayer(
                        url,
                        key: ValueKey(url),
                        isFilm: isFilm,
                        label: text,
                        waits: true,
                      )
                    else
                      _block(block),
                ],
              ),
            ),
        ],
      ),
    );
  }

  Widget _form(FormBlock form) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    spacing: 16,
    children: [
      if (form.error case final error?) FormError(error),
      FormSections(
        form.sections,
        _answersOf(form),
        onChanged: () => setState(() {}),
      ),
      ..._buttons([form.submit, ...form.others], form: form),
    ],
  );

  Widget _panelHead(PanelBlock panel) {
    final title = Text(panel.title, style: context.headline(22));
    final path = panel.path;
    if (!panel.isPerson && path == null) return title;
    return InkWell(
      onTap: path == null ? null : () => openPath(context, path),
      child: Row(
        spacing: 12,
        children: [
          if (panel.isPerson) MemberAvatar(panel.photo, size: 56),
          Expanded(child: title),
          if (path != null) const Icon(Icons.chevron_right),
        ],
      ),
    );
  }

  Widget _tools(List<CardAction> actions) => Wrap(
    spacing: 8,
    runSpacing: 8,
    children: [
      for (final action in actions)
        OutlinedButton(
          style: OutlinedButton.styleFrom(
            minimumSize: const Size(48, 44),
            padding: const EdgeInsets.symmetric(horizontal: 16),
          ),
          onPressed: _isSending ? null : () => _run(action),
          child: Text(action.button, textAlign: TextAlign.center),
        ),
    ],
  );

  Widget _tabs(List<TabItem> items) => Wrap(
    spacing: 8,
    runSpacing: 4,
    children: [
      for (final item in items)
        ChoiceChip(
          label: Text(item.action.button),
          selected: item.isOn,
          onSelected: (_) {
            if (!item.isOn) _run(item.action);
          },
        ),
    ],
  );

  /// The first is the main one, unless the server says otherwise.
  List<Widget> _buttons(List<CardAction> actions, {FormBlock? form}) => [
    for (final (index, action) in actions.indexed)
      ActionButton(
        action,
        isMain: index == 0,
        onPressed: _isSending ? null : () => _run(action, form: form),
      ),
  ];

  Widget _facts(List<Fact> rows) {
    final facts = [
      for (final (label, text) in rows)
        Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 2,
          children: [
            Text(
              label,
              style: TextStyle(fontSize: 13, color: context.crush.muted),
            ),
            Text(text),
          ],
        ),
    ];
    const spacing = 12.0;
    // Numbers stand side by side.
    if (rows.length > 2 && rows.every((row) => row.$2.length <= 8)) {
      return LayoutBuilder(
        builder: (context, box) => Wrap(
          spacing: spacing,
          runSpacing: spacing,
          children: [
            for (final fact in facts)
              SizedBox(width: (box.maxWidth - spacing) / 2, child: fact),
          ],
        ),
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: spacing,
      children: facts,
    );
  }

  Widget _row(RowItem row) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 4,
    children: [
      Text(row.title, style: const TextStyle(fontWeight: FontWeight.w600)),
      if (row.text.isNotEmpty)
        Text(row.text, style: TextStyle(color: context.crush.muted)),
      if (row.photos.isNotEmpty)
        Wrap(
          spacing: 8,
          children: [
            for (final photo in row.photos)
              ClipRRect(
                borderRadius: BorderRadius.circular(8),
                child: SizedBox(
                  width: 60,
                  height: 80,
                  child: MemberPhotoView(photo, small: true),
                ),
              ),
          ],
        ),
      if (row.note.isNotEmpty) Pill(row.note),
      if (row.actions.isNotEmpty)
        Wrap(spacing: 8, children: _buttons(row.actions)),
    ],
  );

  Widget _person(PersonRow person) => ListTile(
    leading: MemberAvatar(person.member.photos.firstOrNull),
    title: Text(person.member.name),
    subtitle: person.text.isEmpty && person.actions.isEmpty
        ? null
        : Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (person.text.isNotEmpty)
                Text(person.text, style: TextStyle(color: context.crush.muted)),
              if (person.actions.isNotEmpty)
                Wrap(spacing: 8, children: _buttons(person.actions)),
            ],
          ),
    trailing: person.path == null ? null : const Icon(Icons.chevron_right),
    minVerticalPadding: 12,
    onTap: switch (person.path) {
      final path? => () => openPath(context, path),
      null => null,
    },
  );

  Widget _coach(CoachBlock block) => Card(
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 12,
        children: [
          CoachHead(block.coach),
          if (block.coach.bio.isNotEmpty) Text(block.coach.bio),
          if (block.text.isNotEmpty)
            Text(block.text, style: TextStyle(color: context.crush.muted)),
          if (block.note.isNotEmpty)
            Align(
              alignment: AlignmentDirectional.centerStart,
              child: Pill(block.note),
            ),
          ..._buttons(block.actions),
        ],
      ),
    ),
  );

  Widget _member(MemberBlock block) {
    final member = block.member;
    final source = block.source;
    return Card(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PhotoGallery(member, height: member.photos.isEmpty ? 160 : 340),
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 12,
              children: [
                MemberFacts(
                  member,
                  menu: source == null
                      ? null
                      : SafetyMenu(
                          memberId: member.id,
                          name: member.name,
                          source: source,
                          sourceId: block.sourceId,
                          onBlocked: reload,
                        ),
                ),
                if (block.rows.isNotEmpty) _facts(block.rows),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _Steps extends StatelessWidget {
  const _Steps(this.steps);

  final StepsBlock steps;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 8,
    children: [
      Text(
        steps.label,
        style: TextStyle(
          fontWeight: FontWeight.w600,
          color: context.crush.accent,
        ),
      ),
      LinearProgressIndicator(
        value: steps.step / steps.of,
        minHeight: 6,
        borderRadius: BorderRadius.circular(3),
        semanticsLabel: steps.label,
      ),
    ],
  );
}

class _StageRow extends StatelessWidget {
  const _StageRow(this.stage, {required this.number});

  final Stage stage;
  final int number;

  @override
  Widget build(BuildContext context) => Row(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 12,
    children: [
      CircleAvatar(
        radius: 14,
        backgroundColor: context.crush.accent.withValues(alpha: 0.15),
        foregroundColor: context.crush.accent,
        child: stage.isDone
            ? const Icon(Icons.check, size: 18)
            : Text(
                '$number',
                textScaler: TextScaler.noScaling,
                style: const TextStyle(
                  fontSize: 14,
                  fontWeight: FontWeight.w700,
                ),
              ),
      ),
      Expanded(
        child: Padding(
          padding: const EdgeInsets.only(top: 4),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            spacing: 2,
            children: [
              Text(
                stage.title,
                style: stage.text.isEmpty
                    ? null
                    : const TextStyle(fontWeight: FontWeight.w600),
              ),
              if (stage.text.isNotEmpty)
                Text(stage.text, style: TextStyle(color: context.crush.muted)),
            ],
          ),
        ),
      ),
    ],
  );
}

class _PlanTable extends StatelessWidget {
  const _PlanTable(this.table);

  final TableBlock table;

  @override
  Widget build(BuildContext context) {
    final muted = TextStyle(fontSize: 13, color: context.crush.muted);
    return Table(
      columnWidths: const {0: FlexColumnWidth(2)},
      defaultVerticalAlignment: TableCellVerticalAlignment.middle,
      border: TableBorder(
        horizontalInside: BorderSide(
          color: context.crush.muted.withValues(alpha: 0.2),
        ),
      ),
      children: [
        TableRow(
          children: [
            const SizedBox.shrink(),
            for (final column in table.columns)
              _cell(
                Text(
                  column,
                  textAlign: TextAlign.center,
                  style: const TextStyle(fontWeight: FontWeight.w600),
                ),
              ),
          ],
        ),
        for (final (label, cells) in table.rows)
          TableRow(
            children: [
              _cell(Text(label)),
              for (final cell in cells)
                _cell(
                  Center(
                    child: switch (cell) {
                      true => Icon(
                        Icons.check,
                        color: context.crush.accent,
                        semanticLabel: '✓',
                      ),
                      false => Text(
                        '–',
                        semanticsLabel: table.no,
                        style: muted,
                      ),
                      _ => Text(
                        '$cell',
                        textAlign: TextAlign.center,
                        style: muted,
                      ),
                    },
                  ),
                ),
            ],
          ),
      ],
    );
  }

  static Widget _cell(Widget child) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 10, horizontal: 4),
    child: child,
  );
}

class _Bar extends StatelessWidget {
  const _Bar(this.bar);

  final BarBlock bar;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    spacing: 6,
    children: [
      Text(bar.title, style: const TextStyle(fontWeight: FontWeight.w600)),
      if (bar.share case final share?)
        LinearProgressIndicator(
          value: share,
          minHeight: 8,
          borderRadius: BorderRadius.circular(4),
        ),
      Text(bar.text, style: TextStyle(color: context.crush.muted)),
    ],
  );
}
