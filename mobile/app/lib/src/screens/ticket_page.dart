import 'package:material_ui/material_ui.dart';
import 'package:qr_flutter/qr_flutter.dart';

import '../api.dart';
import '../dates.dart';
import '../models.dart';
import '../scope.dart';
import '../session.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';

/// The ticket, laid out like the website's. Works without a network once it
/// has been loaded or kept by [Session.keepTickets].
class TicketPage extends StatelessWidget {
  const TicketPage(this.eventId, {super.key});

  final int eventId;

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.ticketTitle,
    body: DataPage<Ticket>(
      load: () =>
          context.session.api.load(ticketPath(eventId), Ticket.fromJson),
      onError: (error) => error is ApiException && error.status == 404
          ? Notice(title: context.l10n.ticketNotFound)
          : null,
      builder: (context, ticket) => ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        children: [
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 440),
              child: Column(
                spacing: 16,
                children: [
                  if (ticket.paymentDue) _PaymentDue(ticket),
                  TicketCard(ticket),
                  OutlinedButton(
                    onPressed: () => openWebPage(context, ticket.event.webPath),
                    child: Text(context.l10n.manageBooking),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    ),
  );
}

class _PaymentDue extends StatelessWidget {
  const _PaymentDue(this.ticket);

  final Ticket ticket;

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 12,
        children: [
          Text(
            context.l10n.paymentDue,
            style: TextStyle(color: context.crush.warning),
          ),
          FilledButton(
            onPressed: () => openWebPage(context, ticket.event.webPath),
            child: Text(context.l10n.payNow),
          ),
        ],
      ),
    ),
  );
}

class TicketCard extends StatelessWidget {
  const TicketCard(this.ticket, {super.key});

  final Ticket ticket;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final event = ticket.event;
    return Card(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Ink(
            decoration: BoxDecoration(gradient: context.crush.brandGradient),
            padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 20),
            child: DefaultTextStyle.merge(
              style: const TextStyle(color: Colors.white),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                spacing: 4,
                children: [
                  Text(
                    event.title,
                    style: const TextStyle(
                      fontSize: 20,
                      fontWeight: FontWeight.w700,
                      color: Colors.white,
                    ),
                  ),
                  Text(event.typeLabel),
                ],
              ),
            ),
          ),
          Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 16,
              children: [
                if (event.isCancelled)
                  Text(
                    l10n.eventCancelled,
                    style: TextStyle(
                      color: context.crush.danger,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  spacing: 16,
                  children: [
                    Expanded(
                      child: _Field(l10n.date, context.day(event.startsAt)),
                    ),
                    Expanded(
                      child: _Field(l10n.time, context.clock(event.startsAt)),
                    ),
                  ],
                ),
                _Field(l10n.location, event.placeName, event.address),
              ],
            ),
          ),
          Divider(height: 1, color: context.crush.border),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 14),
            child: Row(
              spacing: 8,
              children: [
                Icon(Icons.person, size: 18, color: context.crush.accent),
                Expanded(
                  child: Text(
                    ticket.name,
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                ),
              ],
            ),
          ),
          Divider(height: 1, color: context.crush.border),
          Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              spacing: 12,
              children: [
                if (ticket.checkedIn) _CheckedIn(ticket),
                // White in dark mode too: scanners need dark squares on a
                // light edge.
                Container(
                  width: 232,
                  height: 232,
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: Colors.white,
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(color: context.crush.border),
                  ),
                  child: QrImageView(
                    data: ticket.checkinUrl,
                    padding: EdgeInsets.zero,
                    semanticsLabel: l10n.ticketQr,
                  ),
                ),
                Text(
                  '${l10n.ticketNumber} ${ticket.number}',
                  style: const TextStyle(fontWeight: FontWeight.w600),
                ),
                Text(
                  l10n.ticketShow,
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 13, color: context.crush.muted),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _Field extends StatelessWidget {
  const _Field(this.label, this.value, [this.detail]);

  final String label;
  final String value;
  final String? detail;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 2,
    children: [
      Text(label, style: TextStyle(fontSize: 13, color: context.crush.muted)),
      Text(value, style: const TextStyle(fontWeight: FontWeight.w600)),
      if (detail case final text? when text.isNotEmpty)
        Text(text, style: TextStyle(fontSize: 13, color: context.crush.muted)),
    ],
  );
}

class _CheckedIn extends StatelessWidget {
  const _CheckedIn(this.ticket);

  final Ticket ticket;

  @override
  Widget build(BuildContext context) {
    final table = ticket.table;
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: context.crush.success.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(15),
      ),
      child: Column(
        spacing: 6,
        children: [
          Icon(Icons.check_circle, size: 32, color: context.crush.success),
          Text(
            context.l10n.checkedIn,
            style: TextStyle(
              fontWeight: FontWeight.w600,
              color: context.crush.success,
            ),
          ),
          if (table != null)
            Text(
              context.l10n.table(table),
              style: TextStyle(
                fontSize: 20,
                fontWeight: FontWeight.w700,
                color: context.crush.accent,
              ),
            ),
        ],
      ),
    );
  }
}
