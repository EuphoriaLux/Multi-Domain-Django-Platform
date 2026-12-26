import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../models.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'event_page.dart';
import 'events_page.dart';

/// Greeting, next event with its ticket, and the way to everything else.
class HomePage extends StatefulWidget {
  const HomePage({
    super.key,
    this.bottom,
    required this.onHome,
    required this.onBrowseEvents,
  });

  final Widget? bottom;
  final ValueChanged<Home> onHome;
  final VoidCallback onBrowseEvents;

  @override
  State<HomePage> createState() => HomePageState();
}

class HomePageState extends State<HomePage> {
  final _page = GlobalKey<DataPageState<Home>>();
  Home? _home;
  bool _offerPush = false;

  Future<void> reload() async => _page.currentState?.reload();

  Future<Loaded<Home>> _load() async {
    final session = context.session;
    final home = await session.api.load('/api/app/v1/home/', Home.fromJson);
    if (!home.saved) session.keepTickets([?home.value.nextBooking]);
    final offerPush = await session.push?.shouldOffer() ?? false;
    if (mounted) {
      setState(() {
        _home = home.value;
        _offerPush = offerPush;
      });
    }
    widget.onHome(home.value);
    return home;
  }

  Future<void> _openWeb(String path) async {
    await openWebPage(context, path);
    await reload();
  }

  Future<void> _answerPush(Future<void> Function() answer) async {
    setState(() => _offerPush = false);
    await answer();
  }

  @override
  Widget build(BuildContext context) {
    final home = _home;
    final unread = home?.unreadNotifications ?? 0;
    return CrushScaffold(
      bottom: widget.bottom,
      actions: [
        if (home != null)
          IconButton(
            tooltip: context.l10n.notifications,
            onPressed: () => _openWeb(home.tabs.notifications),
            icon: Badge(
              isLabelVisible: unread > 0,
              label: Text(unread > 99 ? '99+' : '$unread'),
              child: const Icon(Icons.notifications_outlined),
            ),
          ),
      ],
      body: DataPage<Home>(key: _page, load: _load, builder: _content),
    );
  }

  Widget _content(BuildContext context, Home home) {
    final l10n = context.l10n;
    final name = home.member.firstName;
    final booking = home.nextBooking;
    final session = context.session;
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        Text(
          name.isEmpty ? l10n.helloPlain : l10n.hello(name),
          style: context.headline(30),
        ),
        const SizedBox(height: 20),
        if (booking == null)
          _PromptCard(
            title: l10n.noNextEvent,
            text: l10n.noNextEventText,
            button: l10n.browseEvents,
            onPressed: widget.onBrowseEvents,
          )
        else ...[
          Text(
            l10n.nextEvent,
            style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
          ),
          const SizedBox(height: 10),
          EventCard(
            booking.event,
            onTap: () async {
              await Navigator.of(context).push(
                MaterialPageRoute<void>(
                  builder: (_) => EventPage(booking.event.id),
                ),
              );
              await reload();
            },
            action: booking.hasTicket ? TicketButton(booking.event.id) : null,
          ),
          const SizedBox(height: 16),
          OutlinedButton(
            onPressed: widget.onBrowseEvents,
            child: Text(l10n.browseEvents),
          ),
        ],
        if (home.member.hasUnfinishedProfile) ...[
          const SizedBox(height: 20),
          _PromptCard(
            title: l10n.finishProfile,
            text: l10n.finishProfileText,
            button: l10n.finishProfile,
            onPressed: () => _openWeb(home.tabs.dashboard),
          ),
        ],
        if (session.push case final push? when _offerPush) ...[
          const SizedBox(height: 20),
          _PromptCard(
            title: l10n.pushTitle,
            text: l10n.pushText,
            button: l10n.turnOn,
            onPressed: () => _answerPush(push.ask),
            onLater: () => _answerPush(push.later),
          ),
        ],
        const SizedBox(height: 12),
        TextButton(
          onPressed: () => _openWeb(home.tabs.dashboard),
          child: Text(l10n.moreOnDashboard),
        ),
      ],
    );
  }
}

class _PromptCard extends StatelessWidget {
  const _PromptCard({
    required this.title,
    required this.text,
    required this.button,
    required this.onPressed,
    this.onLater,
  });

  final String title;
  final String text;
  final String button;
  final VoidCallback onPressed;
  final VoidCallback? onLater;

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 10,
        children: [
          Text(title, style: context.headline(22)),
          Text(text, style: TextStyle(color: context.crush.muted)),
          FilledButton(onPressed: onPressed, child: Text(button)),
          if (onLater != null)
            TextButton(onPressed: onLater, child: Text(context.l10n.notNow)),
        ],
      ),
    ),
  );
}
