import 'dart:io';

import 'package:material_ui/material_ui.dart';
import 'package:url_launcher/url_launcher.dart';

import '../api.dart';
import '../dates.dart';
import '../links.dart';
import '../models.dart';
import '../payment.dart';
import '../scope.dart';
import '../theme.dart';
import '../outside.dart';
import '../sign_in_buttons.dart';
import '../widgets.dart';
import 'booking_page.dart';
import 'cancel_page.dart';
import 'server_page.dart';
import 'ticket_page.dart';

/// One event, with the member's own booking of it.
class EventPage extends StatefulWidget {
  const EventPage(this.eventId, {super.key, this.next});

  final int eventId;

  /// Opens on top at once, for a link to booking or cancelling: Back then
  /// leads to the event.
  final Widget? next;

  @override
  State<EventPage> createState() => _EventPageState();
}

class _EventPageState extends State<EventPage> {
  final _page = GlobalKey<DataPageState<CrushEventDetail>>();

  @override
  void initState() {
    super.initState();
    if (widget.next case final next?) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) openScreen(context, next);
      });
    }
  }

  Future<void> _reload() async => _page.currentState?.reload();

  Future<void> _checkPayment() async {
    await checkPayment(context, widget.eventId);
    await _reload();
  }

  Future<void> _sayComing() async {
    final api = context.session.api;
    final answer = await attempt(
      context,
      () => api.post('/api/app/v1/events/${widget.eventId}/coming/'),
    );
    if (!mounted) return;
    if (answer?['message'] case final String message) {
      showMessage(context, message);
    }
    await _reload();
  }

  void _cancel() => openScreen(context, CancelPage(widget.eventId));

  Future<void> _signIn() async {
    if (await askToSignIn(context, context.l10n.signInToBook)) {
      await _page.currentState?.reload();
    }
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
              if (detail.evening.isNotEmpty) EveningButtons(detail.evening),
              ..._ownBooking(detail),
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
              Wrap(
                spacing: 24,
                children: [
                  if (detail.seat?.cancel case final cancel?)
                    TextButton(
                      style: TextButton.styleFrom(
                        padding: EdgeInsets.zero,
                        foregroundColor: context.crush.danger,
                      ),
                      onPressed: _cancel,
                      child: Text(cancel),
                    ),
                  // How the evening goes, its coaches, the calendar, ...
                  if (signedIn)
                    TextButton(
                      style: TextButton.styleFrom(padding: EdgeInsets.zero),
                      onPressed: () =>
                          openScreen(context, ServerPage(event.webPath)),
                      child: Text(l10n.moreOnEventPage),
                    ),
                  if (detail.shareUrl case final url?)
                    Builder(
                      builder: (button) => TextButton(
                        style: TextButton.styleFrom(padding: EdgeInsets.zero),
                        onPressed: () => share(button, '${event.title}\n$url'),
                        child: Text(l10n.shareEvent),
                      ),
                    ),
                ],
              ),
            ],
          ),
        ),
      ],
    );
  }

  /// Where the member's place and its payment stand, or why there is none.
  List<Widget> _ownBooking(CrushEventDetail detail) {
    final seat = detail.seat;
    final payment = seat?.payment;
    return [
      if (detail.paymentStatus case final status?)
        StatusCard(
          title: status.title,
          text: status.text,
          tone: status.tone,
          children: [
            if (status.check case final check?)
              OutlinedButton(onPressed: _checkPayment, child: Text(check)),
          ],
        ),
      if (seat?.card case final card?)
        StatusCard(
          title: card.title,
          text: card.text,
          tone: card.tone,
          children: [
            if (payment != null)
              PaymentOptions(widget.eventId, payment, onChanged: _reload),
          ],
        ),
      if (seat?.attendance case final question?)
        StatusCard(
          title: question.title,
          text: question.text,
          children: [
            FilledButton(onPressed: _sayComing, child: Text(question.yes)),
            OutlinedButton(
              onPressed: _cancel,
              child: Text(question.no, textAlign: TextAlign.center),
            ),
          ],
        ),
      if (detail.blocked case final blocked?)
        StatusCard(
          title: blocked.text,
          tone: 'warning',
          children: [
            if (blocked.path case final path?)
              FilledButton(
                onPressed: () => openPath(context, path),
                child: Text(blocked.button!),
              ),
          ],
        ),
    ];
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
    if (event.booking != null) {
      if (!detail.hasTicket) return const SizedBox.shrink();
      return ActionBar(
        children: [
          FilledButton(
            onPressed: () => openScreen(context, TicketPage(event.id)),
            child: Text(l10n.viewTicket),
          ),
        ],
      );
    }
    if (bookLabel == null || detail.blocked != null) {
      return const SizedBox.shrink();
    }
    return ActionBar(
      children: [
        if (SessionScope.of(context).api.hasSession)
          FilledButton(
            onPressed: () => openScreen(context, BookingPage(event.id)),
            child: Text(bookLabel),
          )
        else
          FilledButton(onPressed: _signIn, child: Text(l10n.signInToBook)),
      ],
    );
  }
}
