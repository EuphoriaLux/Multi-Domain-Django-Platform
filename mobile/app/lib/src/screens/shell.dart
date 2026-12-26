import 'package:material_ui/material_ui.dart';

import '../models.dart';
import '../scope.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'connect_page.dart';
import 'events_page.dart';
import 'home_page.dart';

/// The signed-in app: the website's five phone tabs. Coaching and Crush ID
/// are crush.lu pages for now.
class Shell extends StatefulWidget {
  const Shell({super.key});

  @override
  State<Shell> createState() => _ShellState();
}

class _ShellState extends State<Shell> {
  static const _home = 0, _events = 1, _connect = 2, _firstWebTab = 3;

  final _connectPage = GlobalKey<ConnectPageState>();
  final _webTabs = List.generate(2, (_) => GlobalKey<CrushWebViewState>());
  final _opened = <int>{_home};
  int _tab = _home;
  WebTabs? _tabs;
  int _connectBadge = 0;

  void _select(int tab) {
    if (tab == _tab) {
      if (tab == _connect) _connectPage.currentState?.goToStart();
      if (tab >= _firstWebTab) {
        _webTabs[tab - _firstWebTab].currentState?.goToStart();
      }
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
              onHome: (home) => setState(() {
                _tabs = home.tabs;
                _connectBadge = home.connectBadge;
              }),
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
            _web(3, l10n.tabCoaching, (tabs) => tabs.coaching),
            _web(4, l10n.tabCrushId, (tabs) => tabs.crushId),
          ],
        ),
      ),
    );
  }

  bool _tabWentBack() =>
      switch (_tab) {
        _connect => _connectPage.currentState?.goBack(),
        >= _firstWebTab => _webTabs[_tab - _firstWebTab].currentState?.goBack(),
        _ => false,
      } ??
      false;

  /// Builds a tab the first time it is opened, then keeps it.
  Widget _lazy(int tab, Widget Function() build) =>
      _opened.contains(tab) ? build() : const SizedBox.shrink();

  Widget _web(int tab, String title, String Function(WebTabs) path) =>
      _lazy(tab, () {
        final tabs = _tabs;
        return CrushScaffold(
          title: title,
          body: tabs == null
              ? const Center(child: CircularProgressIndicator())
              : CrushWebView(
                  key: _webTabs[tab - _firstWebTab],
                  path: path(tabs),
                  handlesBack: false,
                ),
        );
      });
}
