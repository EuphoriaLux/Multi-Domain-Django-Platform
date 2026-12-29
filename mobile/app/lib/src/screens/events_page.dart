import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../links.dart';
import '../models.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'cancel_page.dart';
import 'event_page.dart';
import 'ticket_page.dart';

/// Coming events for everyone, and the member's own bookings.
class EventsPage extends StatelessWidget {
  const EventsPage({super.key, this.showMine = false});

  /// Start with the member's own bookings.
  final bool showMine;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    if (!SessionScope.of(context).api.hasSession) {
      return CrushScaffold(title: l10n.tabEvents, body: const _UpcomingList());
    }
    return DefaultTabController(
      length: 2,
      initialIndex: showMine ? 1 : 0,
      child: CrushScaffold(
        title: l10n.tabEvents,
        body: Column(
          children: [
            Material(
              color: context.crush.bar,
              child: TabBar(
                labelColor: context.crush.accent,
                unselectedLabelColor: context.crush.muted,
                indicatorColor: context.crush.accent,
                tabs: [
                  Tab(text: l10n.upcoming),
                  Tab(text: l10n.myEvents),
                ],
              ),
            ),
            const Expanded(
              child: TabBarView(children: [_UpcomingList(), _MyEventsList()]),
            ),
          ],
        ),
      ),
    );
  }
}

Future<void> _openEvent(BuildContext context, CrushEvent event) =>
    Navigator.of(context)
        .push(MaterialPageRoute<void>(builder: (_) => EventPage(event.id)));

class _UpcomingList extends StatefulWidget {
  const _UpcomingList();

  @override
  State<_UpcomingList> createState() => _UpcomingListState();
}

class _UpcomingListState extends State<_UpcomingList>
    with AutomaticKeepAliveClientMixin {
  String? _type;

  @override
  bool get wantKeepAlive => true;

  @override
  Widget build(BuildContext context) {
    super.build(context);
    return DataPage<List<CrushEvent>>(
      load: () => context.session.api.load(
        '/api/app/v1/events/',
        CrushEvent.listFromJson,
      ),
      builder: _list,
    );
  }

  Widget _list(BuildContext context, List<CrushEvent> events) {
    final l10n = context.l10n;
    final types = {for (final event in events) event.type: event.typeLabel};
    final type = types.containsKey(_type) ? _type : null;
    final shown = [
      for (final event in events)
        if (type == null || event.type == type) event,
    ];
    if (events.isEmpty) {
      return ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        children: [Notice(title: l10n.noEvents, text: l10n.noEventsText)],
      );
    }
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      children: [
        // As on the website: only when the list mixes several kinds.
        if (types.length > 1)
          Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Row(
                spacing: 8,
                children: [
                  for (final (value, label) in [
                    (null, l10n.allTypes),
                    for (final entry in types.entries) (entry.key, entry.value),
                  ])
                    ChoiceChip(
                      label: Text(label),
                      selected: type == value,
                      onSelected: (_) => setState(() => _type = value),
                    ),
                ],
              ),
            ),
          ),
        for (final event in shown)
          Padding(
            padding: const EdgeInsets.only(bottom: 16),
            child: EventCard(event, onTap: () => _openEvent(context, event)),
          ),
      ],
    );
  }
}

class _MyEventsList extends StatefulWidget {
  const _MyEventsList();

  @override
  State<_MyEventsList> createState() => _MyEventsListState();
}

class _MyEventsListState extends State<_MyEventsList> {
  Future<Loaded<Bookings>> _load() async {
    final session = context.session;
    final bookings = await session.api.load(
      '/api/app/v1/bookings/',
      Bookings.fromJson,
    );
    if (!bookings.saved) session.keepTickets(bookings.value.upcoming);
    return bookings;
  }

  @override
  Widget build(BuildContext context) => DataPage<Bookings>(
    load: _load,
    builder: (context, bookings) {
      final l10n = context.l10n;
      return ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        children: [
          if (bookings.upcoming.isEmpty)
            Notice(title: l10n.noNextEvent, text: l10n.noNextEventText),
          for (final booking in bookings.upcoming) _card(context, booking),
          if (bookings.past.isNotEmpty) ...[
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 12),
              child: Text(l10n.pastEvents, style: context.headline(22)),
            ),
            for (final booking in bookings.past) _card(context, booking),
          ],
          if (bookings.matchesPath case final path?)
            Card(
              child: LinkTile(
                Icons.favorite_border,
                l10n.myMatches,
                text: l10n.myMatchesText,
                onTap: () => openPath(context, path),
              ),
            ),
        ],
      );
    },
  );

  Widget _card(BuildContext context, Booking booking) => Padding(
    padding: const EdgeInsets.only(bottom: 16),
    child: EventCard(
      booking.event,
      onTap: () => _openEvent(context, booking.event),
      action: _action(context, booking),
    ),
  );

  /// What came of an event, and what the member can do about their booking.
  Widget? _action(BuildContext context, Booking booking) {
    final eventId = booking.event.id;
    final children = [
      if (booking.matches case final matches?)
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: Pill(matches, icon: Icons.favorite),
        ),
      if (booking.hasTicket && !booking.event.endsAt.isPast)
        TicketButton(eventId),
      if (booking.actions.isNotEmpty) EveningButtons(booking.actions),
      if (booking.cancel case final cancel?)
        TextButton(
          style: TextButton.styleFrom(foregroundColor: context.crush.danger),
          onPressed: () => openScreen(context, CancelPage(eventId)),
          child: Text(cancel),
        ),
    ];
    if (children.isEmpty) return null;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 10,
      children: children,
    );
  }
}

class TicketButton extends StatelessWidget {
  const TicketButton(this.eventId, {super.key});

  final int eventId;

  @override
  Widget build(BuildContext context) => SizedBox(
    width: double.infinity,
    child: FilledButton.icon(
      onPressed: () => Navigator.of(context)
          .push(MaterialPageRoute<void>(builder: (_) => TicketPage(eventId))),
      icon: const Icon(Icons.qr_code_2),
      label: Text(context.l10n.viewTicket),
    ),
  );
}
