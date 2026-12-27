import 'package:material_ui/material_ui.dart';

import '../booking_models.dart';
import '../links.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'booking_page.dart';

/// Giving a place back. Says first what happens to the money.
class CancelPage extends StatefulWidget {
  const CancelPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<CancelPage> createState() => _CancelPageState();
}

class _CancelPageState extends State<CancelPage> {
  late final _path = '/api/app/v1/events/${widget.eventId}/cancel/';
  final _page = GlobalKey<DataPageState<CancelTerms>>();
  bool _isSending = false;

  Future<void> _cancel(CancelTerms terms) async {
    setState(() => _isSending = true);
    final api = context.session.api;
    final answer = await attempt(
      context,
      () => api.post(_path, {'outcome': terms.outcome}),
    );
    if (!mounted) return;
    setState(() => _isSending = false);
    if (answer == null) {
      // The terms may be others by now: show them before asking again.
      await _page.currentState?.reload();
      return;
    }
    if (answer['message'] case final String message when message.isNotEmpty) {
      showMessage(context, message);
    }
    Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.tabEvents,
    body: DataPage<CancelTerms>(
      key: _page,
      load: () => context.session.api.fetch(_path, CancelTerms.fromJson),
      builder: _content,
    ),
  );

  Widget _content(BuildContext context, CancelTerms terms) {
    final note = terms.note;
    final policy = terms.policy;
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        BookingHeader(terms.title, terms.event),
        const SizedBox(height: 20),
        StatusCard(
          title: terms.moneyTitle,
          text: [terms.money, ?note].join('\n\n'),
        ),
        if (policy != null) ...[
          const SizedBox(height: 20),
          Text(policy.text, style: TextStyle(color: context.crush.muted)),
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: TextButton(
              style: TextButton.styleFrom(padding: EdgeInsets.zero),
              onPressed: () => openPath(context, policy.path!),
              child: Text(policy.button!),
            ),
          ),
        ],
        const SizedBox(height: 20),
        Text(
          terms.question,
          style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
        ),
        const SizedBox(height: 16),
        FilledButton(
          onPressed: _isSending ? null : () => Navigator.pop(context),
          child: Text(terms.no),
        ),
        const SizedBox(height: 10),
        OutlinedButton(
          style: OutlinedButton.styleFrom(
            foregroundColor: context.crush.danger,
            side: BorderSide(color: context.crush.danger, width: 2),
          ),
          onPressed: _isSending ? null : () => _cancel(terms),
          child: Text(terms.yes),
        ),
      ],
    );
  }
}
