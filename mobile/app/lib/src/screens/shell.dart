import 'package:material_ui/material_ui.dart';

import '../models.dart';
import '../scope.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'events_page.dart';
import 'home_page.dart';

/// The signed-in app: the website's five phone tabs. Home and Events are the
/// app's own screens, the others are crush.lu pages for now.
class Shell extends StatefulWidget {
  const Shell({super.key});

  @override
  State<Shell> createState() => _ShellState();
}

class _ShellState extends State<Shell> {
  static const _home = 0, _events = 1, _firstWebTab = 2;

  final _homePage = GlobalKey<HomePageState>();
  final _webTabs = List.generate(3, (_) => GlobalKey<CrushWebViewState>());
  final _opened = <int>{_home};
  int _tab = _home;
  WebTabs? _tabs;

  void _select(int tab) {
    if (tab == _tab && tab >= _firstWebTab) {
      _webTabs[tab - _firstWebTab].currentState?.goToStart();
    }
    if (tab == _home && _tab != _home) _homePage.currentState?.reload();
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
          icon: const Icon(Icons.auto_awesome_outlined),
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
        if (!didPop && !_webTabWentBack()) _select(_home);
      },
      child: IndexedStack(
        index: _tab,
        children: [
          HomePage(
            key: _homePage,
            bottom: bar,
            onHome: (home) => setState(() => _tabs = home.tabs),
            onBrowseEvents: () => _select(_events),
          ),
          _lazy(_events, () => EventsPage(bottom: bar)),
          _web(2, bar, l10n.tabConnect, (tabs) => tabs.connect),
          _web(3, bar, l10n.tabCoaching, (tabs) => tabs.coaching),
          _web(4, bar, l10n.tabCrushId, (tabs) => tabs.crushId),
        ],
      ),
    );
  }

  bool _webTabWentBack() =>
      _tab >= _firstWebTab &&
      (_webTabs[_tab - _firstWebTab].currentState?.goBack() ?? false);

  /// Builds a tab the first time it is opened, then keeps it.
  Widget _lazy(int tab, Widget Function() build) =>
      _opened.contains(tab) ? build() : const SizedBox.shrink();

  Widget _web(
    int tab,
    Widget bar,
    String title,
    String Function(WebTabs) path,
  ) => _lazy(tab, () {
    final tabs = _tabs;
    return CrushScaffold(
      title: title,
      bottom: bar,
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
