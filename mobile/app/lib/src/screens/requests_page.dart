import 'package:material_ui/material_ui.dart';

import '../connect_models.dart';
import '../connect_widgets.dart';
import '../dates.dart';
import '../safety.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'chat_page.dart';

/// Members who chose this one after their week.
class RequestsList extends StatefulWidget {
  const RequestsList({super.key, this.listKey, this.onChanged});

  final GlobalKey<DataPageState<Object?>>? listKey;
  final VoidCallback? onChanged;

  @override
  State<RequestsList> createState() => _RequestsListState();
}

class _RequestsListState extends State<RequestsList>
    with AutomaticKeepAliveClientMixin {
  late final _list = widget.listKey ?? GlobalKey<DataPageState<Object?>>();
  int? _answering;

  @override
  bool get wantKeepAlive => true;

  Future<void> _reload() async {
    widget.onChanged?.call();
    await _list.currentState?.reload();
  }

  Future<void> _answer(ConnectRequest request, {required bool accept}) async {
    final l10n = context.l10n;
    if (!accept &&
        !await confirm(
          context,
          title: l10n.requestNoQuestion,
          text: l10n.requestNoText(request.member.name),
          yes: l10n.requestNo,
        )) {
      return;
    }
    if (!mounted) return;
    setState(() => _answering = request.id);
    final answer = await attempt(
      context,
      () => context.session.api.post(
        '/api/app/v1/connect/requests/${request.id}/answer/',
        {'accept': accept},
      ),
    );
    if (!mounted) return;
    setState(() => _answering = null);
    final chatId = answer?['chatId'] as int?;
    if (answer != null) showMessage(context, answer['message'] as String);
    if (chatId != null) {
      await Navigator.of(context)
          .push(MaterialPageRoute<void>(builder: (_) => ChatPage(chatId)));
    }
    await _reload();
  }

  @override
  Widget build(BuildContext context) {
    super.build(context);
    final l10n = context.l10n;
    return DataPage<Object?>(
      key: _list,
      load: () => context.session.api.fetch(
        '/api/app/v1/connect/requests/',
        ConnectRequest.listFromJson,
      ),
      builder: (context, data) {
        final requests = data! as List<ConnectRequest>;
        return ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          children: [
            if (requests.isEmpty)
              Notice(title: l10n.noRequests, text: l10n.noRequestsText),
            for (final request in requests) ...[
              _card(request),
              const SizedBox(height: 16),
            ],
          ],
        );
      },
    );
  }

  Widget _card(ConnectRequest request) {
    final l10n = context.l10n;
    final member = request.member;
    final busy = _answering == request.id;
    return Card(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PhotoGallery(member, height: 340),
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 12,
              children: [
                Text(
                  l10n.requestTitle(member.name),
                  style: TextStyle(
                    fontWeight: FontWeight.w600,
                    color: context.crush.accent,
                  ),
                ),
                MemberFacts(
                  member,
                  menu: SafetyMenu(
                    memberId: member.id,
                    name: member.name,
                    source: 'connect_week',
                    onBlocked: _reload,
                  ),
                ),
                Text(
                  l10n.requestText,
                  style: TextStyle(color: context.crush.muted),
                ),
                if (request.answerUntil case final until?)
                  IconLine(
                    Icons.schedule,
                    l10n.answerUntil(context.dayAndClock(until)),
                    strong: true,
                  ),
                FilledButton(
                  onPressed: busy ? null : () => _answer(request, accept: true),
                  child: Text(l10n.requestYes),
                ),
                TextButton(
                  onPressed: busy
                      ? null
                      : () => _answer(request, accept: false),
                  child: Text(l10n.requestNo),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
