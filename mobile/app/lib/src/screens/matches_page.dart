import 'package:material_ui/material_ui.dart';

import '../connect_models.dart';
import '../connect_widgets.dart';
import '../dates.dart';
import '../links.dart';
import '../matches.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'events_page.dart';

/// Everyone the member connected with after an event.
class MatchesPage extends StatelessWidget {
  const MatchesPage({super.key});

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.myMatches,
    body: DataPage<MatchList>(
      load: () =>
          context.session.api.fetch('/api/app/v1/matches/', MatchList.fromJson),
      builder: _content,
    ),
  );

  Widget _content(BuildContext context, MatchList matches) {
    final l10n = context.l10n;
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        if (matches.isEmpty)
          Notice(
            title: l10n.noMatches,
            text: l10n.noMatchesText,
            actions: [
              FilledButton(
                onPressed: () => openScreen(context, const EventsPage()),
                child: Text(l10n.browseEvents),
              ),
            ],
          ),
        for (final (title, rows) in [
          (l10n.requestsReceived, matches.received),
          (l10n.activeMatches, matches.active),
          (l10n.requestsSent, matches.sent),
        ])
          if (rows.isNotEmpty) ...[
            Text(
              title,
              style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
            ),
            const SizedBox(height: 10),
            Card(
              child: Column(
                children: [for (final row in rows) _row(context, row)],
              ),
            ),
            const SizedBox(height: 24),
          ],
        if (matches.peoplePath case final path?)
          Card(
            child: LinkTile(
              Icons.favorite_border,
              '${l10n.peopleMet} (${matches.peopleMet})',
              text: l10n.peopleMetText,
              onTap: () => openPath(context, path),
            ),
          ),
      ],
    );
  }

  Widget _row(BuildContext context, MatchRow match) {
    final l10n = context.l10n;
    final status = match.status;
    final text = match.lastText;
    return MatchTile(
      match.member,
      text:
          status ??
          (text == null
              ? l10n.sayHello
              : match.lastIsMine
              ? l10n.you(text)
              : text),
      note: match.event,
      at: match.lastAt,
      // As long as a coach arranges it, the website shows where it stands.
      onTap: () => status == null
          ? openPath(context, match.path)
          : openWebPage(context, match.path),
    );
  }
}

/// Another member in a list, with a line about the two.
class MatchTile extends StatelessWidget {
  const MatchTile(
    this.member, {
    super.key,
    required this.text,
    this.note,
    this.at,
    required this.onTap,
  });

  final ConnectMember member;
  final String text;
  final String? note;

  /// When the last message was sent.
  final DateTime? at;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => ListTile(
    onTap: onTap,
    contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
    leading: MemberAvatar(member.photos.firstOrNull, size: 52),
    title: Row(
      spacing: 8,
      children: [
        Expanded(
          child: Text(
            member.name,
            style: const TextStyle(fontWeight: FontWeight.w600),
          ),
        ),
        if (at case final at?)
          Text(
            context.messageTime(at),
            style: TextStyle(fontSize: 12, color: context.crush.muted),
          ),
      ],
    ),
    subtitle: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 4,
      children: [
        Text(
          text,
          maxLines: 2,
          overflow: TextOverflow.ellipsis,
          style: TextStyle(color: context.crush.muted),
        ),
        if (note case final note?)
          Text(
            note,
            style: TextStyle(fontSize: 12, color: context.crush.muted),
          ),
      ],
    ),
    trailing: const Icon(Icons.chevron_right),
  );
}
