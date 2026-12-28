import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../connect_models.dart';
import '../connect_widgets.dart';
import '../links.dart';
import '../profile_models.dart';
import '../scope.dart';
import '../server_view.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'chats_page.dart';
import 'crush_id_page.dart';
import 'requests_page.dart';
import 'review_page.dart';
import 'today_page.dart';

enum ConnectSection { home, today, requests, chats }

/// Crush Connect: home, today's cards, requests and chats. A member who is
/// still preparing sees the steps instead, or the screen crush.lu names.
class ConnectPage extends StatefulWidget {
  const ConnectPage({super.key, this.onBadge, this.onFindEvent});

  /// Requests to answer and unread chats, for the tab bar.
  final ValueChanged<int>? onBadge;
  final VoidCallback? onFindEvent;

  @override
  State<ConnectPage> createState() => ConnectPageState();
}

class ConnectPageState extends State<ConnectPage>
    with TickerProviderStateMixin, ReloadsWhenShown {
  final _web = GlobalKey<CrushWebViewState>();
  final _view = GlobalKey<ServerViewState>();
  final _lists = {
    for (final section in ConnectSection.values)
      section: GlobalKey<DataPageState<Object?>>(),
  };

  ConnectHome? _home;

  /// Where crush.lu sends a member who has no Connect yet.
  String? _path;

  /// This server has only the website's page for it.
  bool _isWebPage = false;
  Object? _error;
  List<ConnectSection> _sections = const [];
  TabController? _tabs;

  @override
  void dispose() {
    _tabs?.dispose();
    super.dispose();
  }

  /// After the last step on the website this is also what opens Connect
  /// itself.
  @override
  Future<void> reload() async {
    try {
      final data = await context.session.api.fetch(
        '/api/app/v1/connect/',
        ConnectHome.fromJson,
      );
      if (!mounted) return;
      setState(() {
        _home = data.value;
        _path = null;
        _error = null;
        _useSections([
          ConnectSection.home,
          if (data.value.week != null) ConnectSection.today,
          ConnectSection.requests,
          ConnectSection.chats,
        ]);
      });
      widget.onBadge?.call(data.value.badge);
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _path = error.path;
        _error = error;
        if (error.path != null) _home = null;
      });
    } on OfflineException catch (error) {
      if (mounted) setState(() => _error = error);
    }
  }

  void _useSections(List<ConnectSection> sections) {
    if (sections.length == _sections.length) return;
    final shown = _tabs == null ? null : _sections[_tabs!.index];
    final index = shown == null ? 0 : sections.indexOf(shown);
    _tabs?.dispose();
    _sections = sections;
    _tabs = TabController(
      length: sections.length,
      initialIndex: index < 0 ? 0 : index,
      vsync: this,
    )..addListener(_onTab);
  }

  void _onTab() {
    if (_tabs!.indexIsChanging) return;
    reload();
    _lists[_sections[_tabs!.index]]!.currentState?.reload();
  }

  void show(ConnectSection section) {
    final index = _sections.indexOf(section);
    if (index >= 0) _tabs?.animateTo(index);
  }

  /// The tab was tapped again.
  Future<void> goToStart() async {
    if (_path == null) return show(ConnectSection.home);
    await reload();
    await _view.currentState?.reload();
    await _web.currentState?.goToStart();
  }

  /// One step back inside the tab. False when there is none.
  bool goBack() {
    if (_path != null) return _web.currentState?.goBack() ?? false;
    if (_home == null || _tabs?.index == 0) return false;
    show(ConnectSection.home);
    return true;
  }

  Future<void> _reactivate() async {
    final done = await attempt(
      context,
      () => context.session.api.post('/api/app/v1/connect/reactivate/'),
    );
    if (done != null) await reload();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final home = _home;
    final path = _path;
    final error = _error;
    return CrushScaffold(
      title: l10n.tabConnect,
      body: path != null && isCrushId(path)
          ? _StepsToConnect(onOpenConnect: reload)
          : path != null && _isWebPage
          ? CrushWebView(key: _web, path: path, handlesBack: false)
          : path != null
          ? ServerView(
              key: _view,
              path,
              // Nothing else takes the place of the tab.
              onMoved: (_) => reload(),
              onNoScreen: () => setState(() => _isWebPage = true),
            )
          : home != null
          ? _sectionsView(home)
          : error != null
          ? ErrorNotice(
              error,
              onRetry: () {
                setState(() => _error = null);
                reload();
              },
            )
          : const Center(child: CircularProgressIndicator()),
    );
  }

  Widget _sectionsView(ConnectHome home) {
    final l10n = context.l10n;
    Widget tab(String label, [int count = 0]) => Tab(
      child: Row(
        mainAxisSize: MainAxisSize.min,
        spacing: 6,
        children: [
          Flexible(child: Text(label, overflow: TextOverflow.ellipsis)),
          if (count > 0) Badge(label: Text('$count')),
        ],
      ),
    );
    return Column(
      children: [
        Material(
          color: context.crush.bar,
          child: TabBar(
            controller: _tabs,
            labelColor: context.crush.accent,
            unselectedLabelColor: context.crush.muted,
            indicatorColor: context.crush.accent,
            labelPadding: const EdgeInsets.symmetric(horizontal: 6),
            tabs: [
              for (final section in _sections)
                switch (section) {
                  ConnectSection.home => tab(l10n.tabHome),
                  ConnectSection.today => tab(l10n.today),
                  ConnectSection.requests => tab(l10n.requests, home.requests),
                  ConnectSection.chats => tab(l10n.chats, home.unreadChats),
                },
            ],
          ),
        ),
        Expanded(
          child: TabBarView(
            controller: _tabs,
            children: [
              for (final section in _sections)
                switch (section) {
                  ConnectSection.home => RefreshIndicator(
                    onRefresh: reload,
                    child: _homeView(home),
                  ),
                  ConnectSection.today => TodayList(
                    listKey: _lists[section],
                    onChanged: reload,
                  ),
                  ConnectSection.requests => RequestsList(
                    listKey: _lists[section],
                    onChanged: reload,
                  ),
                  ConnectSection.chats => ChatsList(listKey: _lists[section]),
                },
            ],
          ),
        ),
      ],
    );
  }

  Widget _homeView(ConnectHome home) {
    final l10n = context.l10n;
    final cards = home.paused ? [_paused(home)] : _cards(home);
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        if (!home.paused) ...[
          Text(
            home.visible ? l10n.connectVisible : l10n.connectHidden,
            style: TextStyle(color: context.crush.muted),
          ),
          const SizedBox(height: 16),
        ],
        for (final card in cards) ...[card, const SizedBox(height: 16)],
        Card(
          child: Column(
            children: [
              if (!home.paused)
                _link(Icons.auto_awesome_outlined, l10n.myMix, home.mixPath),
              _link(
                Icons.edit_outlined,
                l10n.editConnectProfile,
                home.profilePath,
              ),
              if (home.peopleMetPath case final path?)
                _link(Icons.handshake_outlined, l10n.peopleMet, path),
              if (home.pausePath case final path? when !home.paused)
                _link(Icons.pause_circle_outline, l10n.pauseConnect, path),
            ],
          ),
        ),
        const SizedBox(height: 16),
        Text(
          l10n.noBrowsing,
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 13, color: context.crush.muted),
        ),
      ],
    );
  }

  Widget _link(IconData icon, String label, String path) => ListTile(
    leading: Icon(icon, color: context.crush.accent),
    title: Text(label),
    trailing: const Icon(Icons.chevron_right),
    onTap: () => openPath(context, path),
  );

  Widget _paused(ConnectHome home) => PromptCard(
    title: context.l10n.connectPaused,
    text: context.l10n.connectPausedText,
    button: context.l10n.connectReactivate,
    onPressed: _reactivate,
    later: home.chats > 0 ? context.l10n.openChats : null,
    onLater: () => show(ConnectSection.chats),
  );

  /// What needs an answer first, then the week, then the rest.
  List<Widget> _cards(ConnectHome home) {
    final l10n = context.l10n;
    final week = home.week;
    return [
      if (home.requests > 0)
        PromptCard(
          title: l10n.requestsWaiting(home.requests),
          text: l10n.requestsWaitingText,
          button: l10n.seeRequests,
          onPressed: () => show(ConnectSection.requests),
        ),
      if (home.unreadChats > 0)
        PromptCard(
          title: l10n.unreadMessages(home.unreadChats),
          text: l10n.unreadMessagesText,
          button: l10n.openChats,
          onPressed: () => show(ConnectSection.chats),
        ),
      if (home.photoStep case final step?)
        PromptCard(
          title: l10n.almostReady,
          text: step.text,
          button: step.button,
          onPressed: () => openPath(context, step.path),
        )
      else if (week != null && week.reviewOpen)
        PromptCard(
          title: l10n.reviewReady,
          text: l10n.reviewReadyText,
          button: l10n.reviewOpen,
          onPressed: () => Navigator.of(
            context,
          ).push(MaterialPageRoute<void>(builder: (_) => const ReviewPage())),
          child: WeekSteps(week),
        )
      else if (week != null)
        PromptCard(
          title: l10n.weekTitle,
          text: switch (week.day) {
            final day? => [
              l10n.dayOf(day, week.days),
              if (week.total > 0) l10n.doneOf(week.done, week.total),
            ].join(' · '),
            null => l10n.weekIdle,
          },
          button: l10n.openToday,
          onPressed: () => show(ConnectSection.today),
          child: week.step == null ? null : WeekSteps(week),
        )
      else
        PromptCard(
          title: l10n.canReceive,
          text: l10n.canReceiveText,
          button: widget.onFindEvent == null ? null : l10n.findEvent,
          onPressed: widget.onFindEvent,
        ),
      if (home.coachCall case final path?)
        PromptCard(
          title: l10n.coachCallTitle,
          text: switch (home.coach) {
            final coach? => l10n.coachCallText(coach),
            null => null,
          },
          button: l10n.openPage,
          onPressed: () => openPath(context, path),
        ),
      if (home.coachNote case final note?)
        PromptCard(title: l10n.tabConnect, text: note),
      if (home.coachPick case final path?)
        PromptCard(
          title: home.coachPickAccepted
              ? l10n.coachPickAccepted
              : l10n.coachPickNew,
          button: l10n.openPage,
          onPressed: () => openPath(context, path),
        ),
      if (home.lobby case final lobby?)
        PromptCard(
          title: home.lobbyIsRecap ? l10n.lobbyRecap : l10n.lobbyLive,
          text: lobby.title,
          button: l10n.openPage,
          onPressed: () => openPath(context, lobby.path),
        ),
      if (home.nextStep ?? home.verification case final step?)
        PromptCard(
          title: step.title,
          text: step.text,
          button: step.button.isEmpty ? l10n.openPage : step.button,
          onPressed: () => openPath(context, step.path),
        ),
    ];
  }
}

/// What is left to do before Connect opens.
class _StepsToConnect extends StatelessWidget {
  const _StepsToConnect({required this.onOpenConnect});

  final VoidCallback onOpenConnect;

  @override
  Widget build(BuildContext context) => DataPage<CrushId>(
    load: () => loadCrushId(context.session.api),
    builder: (context, id) => ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        if (id.connect case final unlock?)
          UnlockConnectCard(unlock, onOpenConnect: onOpenConnect)
        else
          LinkTile(
            Icons.verified_user_outlined,
            context.l10n.tabCrushId,
            onTap: () => openScreen(context, const CrushIdPage()),
          ),
      ],
    ),
  );
}

/// One of the lists as a page of its own, opened from a notification.
class ConnectSectionPage extends StatelessWidget {
  const ConnectSectionPage(this.section, {super.key});

  final ConnectSection section;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return switch (section) {
      ConnectSection.home => const ConnectPage(),
      ConnectSection.today => CrushScaffold(
        title: l10n.today,
        body: const TodayList(),
      ),
      ConnectSection.requests => CrushScaffold(
        title: l10n.requests,
        body: const RequestsList(),
      ),
      ConnectSection.chats => CrushScaffold(
        title: l10n.chats,
        body: const ChatsList(),
      ),
    };
  }
}
