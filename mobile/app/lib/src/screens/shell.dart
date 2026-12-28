import 'package:material_ui/material_ui.dart';

import '../links.dart';
import '../scope.dart';
import '../server_view.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'connect_page.dart';
import 'crush_id_page.dart';
import 'events_page.dart';
import 'home_page.dart';

/// The signed-in app: the website's five phone tabs.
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
      _crushId = 4;

  static const _coachingPath = '/coaching/';

  final _connectPage = GlobalKey<ConnectPageState>();
  final _coachingPage = GlobalKey<ServerViewState>();
  final _opened = <int>{_home};
  int _tab = _home;
  bool _hasCoaching = true;
  int _connectBadge = 0;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    SessionScope.of(context).showHome = () => _select(_home);
  }

  void _select(int tab) {
    if (tab == _tab) {
      if (tab == _connect) _connectPage.currentState?.goToStart();
      if (tab == _coaching) _coachingPage.currentState?.reload();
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
      selectedIndex: _tab,
      onDestinationSelected: _select,
      destinations: [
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
      // Back leads to Home first, then out of the app.
      canPop: _tab == _home,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !_tabWentBack()) _select(_home);
      },
      child: Scaffold(
        bottomNavigationBar: bar,
        body: IndexedStack(
          index: _tab,
          children: [
            HomePage(
              onHome: (home) =>
                  setState(() => _connectBadge = home.connectBadge),
              onBrowseEvents: () => _select(_events),
            ),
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
