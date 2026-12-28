import 'package:material_ui/material_ui.dart';

import '../connect_models.dart';
import '../connect_widgets.dart';
import '../dates.dart';
import '../links.dart';
import '../matches.dart';
import '../safety.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'events_page.dart';

/// Everyone the member connected with after an event.
class MatchesPage extends StatefulWidget {
  const MatchesPage({super.key});

  @override
  State<MatchesPage> createState() => _MatchesPageState();
}

class _MatchesPageState extends State<MatchesPage> {
  final _page = GlobalKey<DataPageState<MatchList>>();
  int? _answering;

  Future<void> _reload() async => _page.currentState?.reload();

  Future<void> _answer(MatchRow request, {required bool accept}) async {
    final l10n = context.l10n;
    if (!accept &&
        !await confirm(
          context,
          title: l10n.declineQuestion,
          text: l10n.declineText,
          yes: l10n.decline,
        )) {
      return;
    }
    if (!mounted) return;
    setState(() => _answering = request.id);
    final api = context.session.api;
    final answer = await attempt(
      context,
      () => api.post('/api/app/v1/matches/${request.id}/answer/', {
        'accept': accept,
      }),
    );
    if (!mounted) return;
    setState(() => _answering = null);
    if (answer != null) showMessage(context, answer['message'] as String);
    await _reload();
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.myMatches,
    body: DataPage<MatchList>(
      key: _page,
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
        if (matches.received.isNotEmpty) ...[
          _Heading(l10n.requestsReceived),
          for (final request in matches.received) ...[
            _request(context, request),
            const SizedBox(height: 14),
          ],
          const SizedBox(height: 10),
        ],
        for (final (title, rows) in [
          (l10n.activeMatches, matches.active),
          (l10n.requestsSent, matches.sent),
        ])
          if (rows.isNotEmpty) ...[
            _Heading(title),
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

  Widget _request(BuildContext context, MatchRow request) {
    final l10n = context.l10n;
    final isBusy = _answering == request.id;
    final name = request.member.name;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 12,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 14,
              children: [
                MemberAvatar(request.member.photos.firstOrNull, size: 56),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 4,
                    children: [
                      Text(
                        l10n.wantsToConnect(name),
                        style: const TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                      Text(
                        request.event,
                        style: TextStyle(color: context.crush.muted),
                      ),
                    ],
                  ),
                ),
                SafetyMenu(
                  memberId: request.member.id,
                  name: name,
                  source: 'connection',
                  sourceId: request.id,
                  onBlocked: _reload,
                ),
              ],
            ),
            if (request.note case final note?) Text('“$note”'),
            FilledButton(
              onPressed: isBusy ? null : () => _answer(request, accept: true),
              child: Text(l10n.accept),
            ),
            OutlinedButton(
              onPressed: isBusy ? null : () => _answer(request, accept: false),
              child: Text(l10n.decline),
            ),
          ],
        ),
      ),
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

class _Heading extends StatelessWidget {
  const _Heading(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 10),
    child: Text(
      text,
      style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
    ),
  );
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
