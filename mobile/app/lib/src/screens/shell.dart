import 'package:material_ui/material_ui.dart';

import '../links.dart';
import '../models.dart' show Home;
import '../scope.dart';
import '../server_view.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'connect_page.dart';
import 'crush_id_page.dart';
import 'events_page.dart';
import 'home_page.dart';

/// The signed-in app: the website's five phone tabs. For a coach the first one
/// is their dashboard, and Home is a tap away from there.
class Shell extends StatefulWidget {
  const Shell({super.key});

  @override
  State<Shell> createState() => _ShellState();
}

class _ShellState extends State<Shell> {
  static const _home = 0,
      _events = 1,
      _connect = 2,
      _coaching = 3,
      _crushId = 4,
      _coach = 5;

  static const _coachingPath = '/coaching/';
  static const _coachPath = '/coach/dashboard/';

  final _connectPage = GlobalKey<ConnectPageState>();
  final _coachingPage = GlobalKey<ServerViewState>();
  final _coachPage = GlobalKey<ServerViewState>();
  final _opened = <int>{_home};
  late int _tab = _first;
  bool _hasCoaching = true;
  int _connectBadge = 0;
  int _coachBadge = 0;

  bool get _isCoach => context.session.settings.isCoach;
  int get _first => _isCoach ? _coach : _home;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    SessionScope.of(context).showHome = () => _select(_home);
    _opened.add(_tab);
  }

  Future<void> _update(Home home) async {
    final wasFirst = _tab == _first;
    await context.session.settings.setCoach(home.member.isCoach);
    if (!mounted) return;
    setState(() {
      _connectBadge = home.connectBadge;
      _coachBadge = home.coachBadge;
    });
    if (wasFirst && _tab != _first) _select(_first);
  }

  void _select(int tab) {
    if (tab == _tab) {
      if (tab == _connect) _connectPage.currentState?.goToStart();
      if (tab == _coaching) _coachingPage.currentState?.reload();
      if (tab == _coach) _coachPage.currentState?.reload();
    }
    setState(() {
      _tab = tab;
      _opened.add(tab);
    });
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final bar = NavigationBar(
      selectedIndex: _tab == _coach ? _home : _tab,
      onDestinationSelected: (tab) => _select(tab == _home ? _first : tab),
      destinations: [
        if (_isCoach)
          NavigationDestination(
            icon: Badge(
              isLabelVisible: _coachBadge > 0,
              label: Text('$_coachBadge'),
              child: const Icon(Icons.bar_chart),
            ),
            label: l10n.tabCoach,
          )
        else
          NavigationDestination(
            icon: const Icon(Icons.home_outlined),
            label: l10n.tabHome,
          ),
        NavigationDestination(
          icon: const Icon(Icons.calendar_today_outlined),
          label: l10n.tabEvents,
        ),
        NavigationDestination(
          icon: Badge(
            isLabelVisible: _connectBadge > 0,
            label: Text('$_connectBadge'),
            child: const Icon(Icons.auto_awesome_outlined),
          ),
          label: l10n.tabConnect,
        ),
        NavigationDestination(
          icon: const Icon(Icons.school_outlined),
          label: l10n.tabCoaching,
        ),
        NavigationDestination(
          icon: const Icon(Icons.verified_user_outlined),
          label: l10n.tabCrushId,
        ),
      ],
    );
    return PopScope(
      // Back leads to the first tab, then out of the app.
      canPop: _tab == _first,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !_tabWentBack()) _select(_first);
      },
      child: Scaffold(
        bottomNavigationBar: bar,
        body: IndexedStack(
          index: _tab,
          children: [
            HomePage(onHome: _update, onBrowseEvents: () => _select(_events)),
            _lazy(_events, () => const EventsPage()),
            _lazy(
              _connect,
              () => ConnectPage(
                key: _connectPage,
                onBadge: (count) => setState(() => _connectBadge = count),
                onFindEvent: () => _select(_events),
              ),
            ),
            _lazy(_coaching, _coachingTab),
            _lazy(
              _crushId,
              () => CrushIdPage(onOpenConnect: () => _select(_connect)),
            ),
            _lazy(_coach, _coachTab),
          ],
        ),
      ),
    );
  }

  bool _tabWentBack() =>
      _tab == _connect && (_connectPage.currentState?.goBack() ?? false);

  /// Builds a tab the first time it is opened, then keeps it.
  Widget _lazy(int tab, Widget Function() build) =>
      _opened.contains(tab) ? build() : const SizedBox.shrink();

  Widget _coachTab() => CrushScaffold(
    title: context.l10n.tabCoach,
    actions: [
      IconButton(
        tooltip: context.l10n.tabHome,
        onPressed: () => _select(_home),
        icon: const Icon(Icons.home_outlined),
      ),
    ],
    body: ServerView(
      _coachPath,
      key: _coachPage,
      onMoved: (path) => openPath(context, path),
      // No longer a coach. The start page knows that as well.
      onNoScreen: () => _select(_home),
    ),
  );

  Widget _coachingTab() => CrushScaffold(
    title: context.l10n.tabCoaching,
    body: _hasCoaching
        ? ServerView(
            _coachingPath,
            key: _coachingPage,
            onMoved: (path) => openPath(context, path),
            onNoScreen: () => setState(() => _hasCoaching = false),
          )
        : const WebsiteNotice(_coachingPath),
  );
}
