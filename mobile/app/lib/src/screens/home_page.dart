import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../home_cards.dart';
import '../links.dart';
import '../models.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'event_page.dart';
import 'events_page.dart' show TicketButton;
import 'notifications_page.dart';

/// Greeting, what needs the member, the next event with its ticket, and the way
/// to everything else.
class HomePage extends StatefulWidget {
  const HomePage({
    super.key,
    required this.onHome,
    required this.onBrowseEvents,
  });

  final ValueChanged<Home> onHome;
  final VoidCallback onBrowseEvents;

  @override
  State<HomePage> createState() => HomePageState();
}

class HomePageState extends State<HomePage> {
  final _page = GlobalKey<DataPageState<Home>>();
  Home? _home;
  bool _offerPush = false;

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

  Future<void> _reload() async => _page.currentState?.reload();

  Future<void> _answerPush(Future<void> Function() answer) async {
    setState(() => _offerPush = false);
    await answer();
  }

  @override
  Widget build(BuildContext context) {
    final home = _home;
    final unread = home?.unreadNotifications ?? 0;
    return CrushScaffold(
      actions: [
        if (home != null)
          IconButton(
            tooltip: context.l10n.notifications,
            onPressed: () => openScreen(context, const NotificationsPage()),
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
    final evenings = home.evenings;
    // The evening's own card has what matters now.
    final isNextShown = evenings.any((e) => e.event.id == booking?.event.id);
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
        for (final card in home.cards) ...[
          ActionCardView(card, onDone: _reload),
          const SizedBox(height: 16),
        ],
        for (final evening in evenings) ...[
          EveningCard(evening),
          const SizedBox(height: 16),
        ],
        if (isNextShown)
          OutlinedButton(
            onPressed: widget.onBrowseEvents,
            child: Text(l10n.browseEvents),
          )
        else if (booking == null)
          PromptCard(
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
            onTap: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => EventPage(booking.event.id),
              ),
            ),
            action: booking.hasTicket ? TicketButton(booking.event.id) : null,
          ),
          const SizedBox(height: 16),
          OutlinedButton(
            onPressed: widget.onBrowseEvents,
            child: Text(l10n.browseEvents),
          ),
        ],
        // Among the numbers below there is a way to them as well.
        if (home.matchesPath case final path? when home.stats.isEmpty) ...[
          const SizedBox(height: 20),
          Card(
            child: LinkTile(
              Icons.favorite_border,
              l10n.myMatches,
              text: l10n.myMatchesText,
              onTap: () => openPath(context, path),
            ),
          ),
        ],
        if (home.member.hasUnfinishedProfile) ...[
          const SizedBox(height: 20),
          PromptCard(
            title: l10n.finishProfile,
            text: l10n.finishProfileText,
            button: l10n.finishProfile,
            onPressed: () => openWebPage(context, home.tabs.dashboard),
          ),
        ],
        if (session.push case final push? when _offerPush) ...[
          const SizedBox(height: 20),
          PromptCard(
            title: l10n.pushTitle,
            text: l10n.pushText,
            button: l10n.turnOn,
            onPressed: () => _answerPush(push.ask),
            later: l10n.notNow,
            onLater: () => _answerPush(push.later),
          ),
        ],
        for (final card in standingCards(home, onDone: _reload)) ...[
          const SizedBox(height: 20),
          card,
        ],
        const SizedBox(height: 12),
        // Premium and getting verified are not in the app yet.
        TextButton(
          onPressed: () => openWebPage(context, home.tabs.dashboard),
          child: Text(l10n.moreOnDashboard),
        ),
      ],
    );
  }
}

/// The event the member is checked in at, with what they can join there.
class EveningCard extends StatelessWidget {
  const EveningCard(this.evening, {super.key});

  final Evening evening;

  @override
  Widget build(BuildContext context) => Card(
    child: InkWell(
      onTap: () => openScreen(context, EventPage(evening.event.id)),
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 12,
          children: [
            if (evening.isLive)
              Pill(
                context.l10n.liveNow,
                icon: Icons.circle,
                color: context.crush.button,
                filled: true,
              ),
            Text(evening.event.title, style: context.headline(22)),
            EveningButtons(evening.actions),
          ],
        ),
      ),
    ),
  );
}
