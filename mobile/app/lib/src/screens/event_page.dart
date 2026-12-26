import 'dart:io';

import 'package:material_ui/material_ui.dart';
import 'package:url_launcher/url_launcher.dart';

import '../api.dart';
import '../dates.dart';
import '../models.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'sign_in_page.dart';
import 'ticket_page.dart';

/// One event. Booking itself is still the website's page, which knows every
/// rule (profile, age, languages, payment).
class EventPage extends StatefulWidget {
  const EventPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<EventPage> createState() => _EventPageState();
}

class _EventPageState extends State<EventPage> {
  final _page = GlobalKey<DataPageState<CrushEventDetail>>();

  Future<void> _openWeb(String path) async {
    await openWebPage(context, path);
    // The member may have booked, paid or cancelled there.
    await _page.currentState?.reload();
  }

  Future<void> _signIn() async {
    if (await startSignIn(context)) await _page.currentState?.reload();
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.tabEvents,
    body: DataPage<CrushEventDetail>(
      key: _page,
      load: () async => Loaded(
        CrushEventDetail.fromJson(
          await context.session.api.get(
            '/api/app/v1/events/${widget.eventId}/',
          ),
        ),
      ),
      onError: (error) => error is ApiException && error.status == 404
          ? Notice(title: context.l10n.notFound)
          : null,
      builder: (context, detail) => Column(
        children: [
          Expanded(child: _details(context, detail)),
          _actionBar(context, detail),
        ],
      ),
    ),
  );

  Widget _details(BuildContext context, CrushEventDetail detail) {
    final l10n = context.l10n;
    final event = detail.event;
    final signedIn = SessionScope.of(context).api.hasSession;
    final address = event.address;
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      children: [
        EventBanner(event),
        Padding(
          padding: const EdgeInsets.all(20),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            spacing: 14,
            children: [
              Text(event.title, style: context.headline(28)),
              EventFacts(event),
              IconLine(
                Icons.calendar_today_outlined,
                '${context.dayAndClock(event.startsAt)} – '
                '${context.clock(event.endsAt)}',
                strong: true,
              ),
              IconLine(
                Icons.place_outlined,
                [
                  event.placeName,
                  if (address != null && address.isNotEmpty) address,
                  if (!signedIn) l10n.addressAfterSignIn,
                ].join('\n'),
              ),
              if (detail.hasAgeRange)
                IconLine(
                  Icons.cake_outlined,
                  l10n.ages(detail.minAge, detail.maxAge),
                ),
              if (detail.languages.isNotEmpty)
                IconLine(
                  Icons.chat_bubble_outline,
                  detail.languages.join(', '),
                ),
              if (address != null && address.isNotEmpty)
                TextButton.icon(
                  style: TextButton.styleFrom(padding: EdgeInsets.zero),
                  onPressed: () => _openMap('${event.placeName}, $address'),
                  icon: const Icon(Icons.map_outlined),
                  label: Text(l10n.openMap),
                ),
              Text(detail.description, style: const TextStyle(height: 1.55)),
            ],
          ),
        ),
      ],
    );
  }

  static Future<void> _openMap(String place) => launchUrl(
    Platform.isIOS
        ? Uri.https('maps.apple.com', '/', {'q': place})
        : Uri.https('www.google.com', '/maps/search/', {
            'api': '1',
            'query': place,
          }),
    mode: LaunchMode.externalApplication,
  );

  Widget _actionBar(BuildContext context, CrushEventDetail detail) {
    final l10n = context.l10n;
    final event = detail.event;
    final bookLabel = switch (event.availability) {
      'open' => l10n.book,
      'waitlist' => l10n.joinWaitlist,
      'apply' => l10n.applyNow,
      _ => null,
    };
    final List<Widget> buttons;
    if (event.booking != null) {
      buttons = [
        if (detail.hasTicket)
          FilledButton(
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(builder: (_) => TicketPage(event.id)),
            ),
            child: Text(l10n.viewTicket),
          ),
        OutlinedButton(
          onPressed: () => _openWeb(event.webPath),
          child: Text(l10n.manageBooking),
        ),
      ];
    } else if (bookLabel == null) {
      return const SizedBox.shrink();
    } else if (SessionScope.of(context).api.hasSession) {
      buttons = [
        FilledButton(
          onPressed: () => _openWeb(detail.bookPath),
          child: Text(bookLabel),
        ),
      ];
    } else {
      buttons = [
        FilledButton(onPressed: _signIn, child: Text(l10n.signInToBook)),
      ];
    }
    return Material(
      color: context.crush.bar,
      child: SafeArea(
        top: false,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(16, 10, 16, 10),
          child: Row(
            spacing: 12,
            children: [for (final button in buttons) Expanded(child: button)],
          ),
        ),
      ),
    );
  }
}
