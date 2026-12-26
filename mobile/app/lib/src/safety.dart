import 'package:material_ui/material_ui.dart';

import 'api.dart' show Json;
import 'connect_models.dart';
import 'scope.dart';
import 'theme.dart';
import 'widgets.dart';

/// Report and block, wherever another member is shown.
class SafetyMenu extends StatelessWidget {
  const SafetyMenu({
    super.key,
    required this.memberId,
    required this.name,
    required this.source,
    this.chatId,
    required this.onBlocked,
    this.extra = const [],
  });

  final int memberId;
  final String name;

  /// Where the report comes from: `UserReport.SOURCE_CHOICES`.
  final String source;

  /// In a chat, blocking can also tell a coach.
  final int? chatId;

  /// The member is gone from every list now.
  final VoidCallback onBlocked;

  final List<({IconData icon, String label, VoidCallback onTap})> extra;

  Future<void> _report(BuildContext context) async {
    final reasons = await attempt(
      context,
      () => context.session.api.get('/api/app/v1/report-reasons/'),
    );
    if (reasons == null || !context.mounted) return;
    final report = await showModalBottomSheet<Json>(
      context: context,
      isScrollControlled: true,
      backgroundColor: context.crush.card,
      builder: (_) => _ReportSheet(Choice.listFromJson(reasons)),
    );
    if (report == null || !context.mounted) return;
    final sent = await attempt(
      context,
      () => context.session.api.post('/api/app/v1/members/$memberId/report/', {
        ...report,
        'source': source,
        'sourceId': ?chatId,
      }),
    );
    if (sent == null || !context.mounted) return;
    showMessage(context, context.l10n.reportThanks);
    if (report['alsoBlock'] == true) onBlocked();
  }

  Future<void> _block(BuildContext context) async {
    final answer = await showDialog<({bool tellCoach})>(
      context: context,
      builder: (_) => _BlockDialog(name: name, inChat: chatId != null),
    );
    if (answer == null || !context.mounted) return;
    final done = await attempt(
      context,
      () => chatId == null
          ? context.session.api.post('/api/app/v1/members/$memberId/block/')
          : context.session.api.post(
              '/api/app/v1/connect/chats/$chatId/block/',
              {'tellCoach': answer.tellCoach},
            ),
    );
    if (done == null || !context.mounted) return;
    showMessage(context, context.l10n.blocked(name));
    onBlocked();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return PopupMenuButton<VoidCallback>(
      tooltip: l10n.safety,
      onSelected: (action) => action(),
      itemBuilder: (_) => [
        for (final (:icon, :label, :onTap) in [
          ...extra,
          (
            icon: Icons.flag_outlined,
            label: l10n.report,
            onTap: () => _report(context),
          ),
          (icon: Icons.block, label: l10n.block, onTap: () => _block(context)),
        ])
          PopupMenuItem(
            value: onTap,
            child: Row(
              spacing: 12,
              children: [
                Icon(icon, size: 20),
                Flexible(child: Text(label)),
              ],
            ),
          ),
      ],
    );
  }
}

class _BlockDialog extends StatefulWidget {
  const _BlockDialog({required this.name, required this.inChat});

  final String name;
  final bool inChat;

  @override
  State<_BlockDialog> createState() => _BlockDialogState();
}

class _BlockDialogState extends State<_BlockDialog> {
  bool _tellCoach = false;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return AlertDialog(
      scrollable: true,
      title: Text(l10n.blockQuestion(widget.name)),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        spacing: 12,
        children: [
          Text(l10n.blockText),
          if (widget.inChat)
            CheckboxListTile(
              contentPadding: EdgeInsets.zero,
              controlAffinity: ListTileControlAffinity.leading,
              title: Text(l10n.blockTellCoach),
              value: _tellCoach,
              onChanged: (value) => setState(() => _tellCoach = value!),
            ),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: Text(l10n.cancel),
        ),
        TextButton(
          onPressed: () => Navigator.pop(context, (tellCoach: _tellCoach)),
          child: Text(
            l10n.blockYes,
            style: TextStyle(color: context.crush.danger),
          ),
        ),
      ],
    );
  }
}

class _ReportSheet extends StatefulWidget {
  const _ReportSheet(this.reasons);

  final List<Choice> reasons;

  @override
  State<_ReportSheet> createState() => _ReportSheetState();
}

class _ReportSheetState extends State<_ReportSheet> {
  final _details = TextEditingController();
  String? _reason;
  bool _block = false;

  @override
  void dispose() {
    _details.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return SafeArea(
      child: SingleChildScrollView(
        padding: EdgeInsets.fromLTRB(
          20,
          24,
          20,
          20 + MediaQuery.viewInsetsOf(context).bottom,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 8,
          children: [
            Text(l10n.report, style: context.headline(22)),
            RadioGroup<String>(
              groupValue: _reason,
              onChanged: (value) => setState(() => _reason = value),
              child: Column(
                children: [
                  for (final reason in widget.reasons)
                    RadioListTile(
                      contentPadding: EdgeInsets.zero,
                      title: Text(reason.label),
                      value: reason.value,
                    ),
                ],
              ),
            ),
            TextField(
              controller: _details,
              maxLines: 3,
              maxLength: 2000,
              decoration: InputDecoration(
                labelText: l10n.reportDetails,
                border: const OutlineInputBorder(),
                counterText: '',
              ),
            ),
            CheckboxListTile(
              contentPadding: EdgeInsets.zero,
              controlAffinity: ListTileControlAffinity.leading,
              title: Text(l10n.reportBlock),
              subtitle: Text(l10n.blockText),
              value: _block,
              onChanged: (value) => setState(() => _block = value!),
            ),
            FilledButton(
              onPressed: _reason == null
                  ? null
                  : () => Navigator.pop<Json>(context, {
                      'reason': _reason,
                      'details': _details.text,
                      'alsoBlock': _block,
                    }),
              child: Text(l10n.reportSend),
            ),
          ],
        ),
      ),
    );
  }
}
