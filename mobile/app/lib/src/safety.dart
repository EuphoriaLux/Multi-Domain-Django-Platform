import 'package:material_ui/material_ui.dart';

import 'api.dart' show Json;
import 'connect_models.dart';
import 'scope.dart';
import 'theme.dart';
import 'widgets.dart';

/// Asks what is wrong and sends it to [path], together with [fields], which say
/// who it is about.
Future<void> reportMember(
  BuildContext context, {
  required String path,
  required Json fields,
  VoidCallback? onBlocked,
}) async {
  final reasons = await attempt(
    context,
    () => context.session.api.get('/api/app/v1/report-reasons/'),
  );
  if (reasons == null || !context.mounted) return;
  final report = await showModalBottomSheet<Json>(
    context: context,
    isScrollControlled: true,
    backgroundColor: context.crush.card,
    builder: (_) =>
        _ReportSheet(Choice.listFromJson(reasons), canBlock: onBlocked != null),
  );
  if (report == null || !context.mounted) return;
  final sent = await attempt(
    context,
    () => context.session.api.post(path, {...report, ...fields}),
  );
  if (sent == null || !context.mounted) return;
  showMessage(context, context.l10n.reportThanks);
  if (report['alsoBlock'] == true) onBlocked?.call();
}

/// Report and block, wherever another member is shown.
class SafetyMenu extends StatelessWidget {
  /// [source] says where the report comes from (`UserReport.SOURCE_CHOICES`),
  /// [sourceId] which one it is. [chatId] is a chat of Crush Connect.
  SafetyMenu({
    super.key,
    required int memberId,
    required this.name,
    required String source,
    int? chatId,
    int? sourceId,
    required this.onBlocked,
    this.extra = const [],
  }) : _reportPath = '/api/app/v1/members/$memberId/report/',
       _blockPath = chatId == null
           ? '/api/app/v1/members/$memberId/block/'
           : '/api/app/v1/connect/chats/$chatId/block/',
       _reportFields = {'source': source, 'sourceId': ?(chatId ?? sourceId)},
       _blockFields = const {},
       _inChat = chatId != null;

  /// In the lobby of an event, where members only have a [handle].
  SafetyMenu.inLobby({
    super.key,
    required String lobbyPath,
    required String handle,
    required this.name,
    required this.onBlocked,
  }) : extra = const [],
       _reportPath = '${lobbyPath}report/',
       _blockPath = '${lobbyPath}block/',
       _reportFields = {'handle': handle},
       _blockFields = {'handle': handle},
       _inChat = false;

  final String name;

  /// The member is gone from every list now.
  final VoidCallback onBlocked;

  final List<({IconData icon, String label, VoidCallback onTap})> extra;

  final String _reportPath;
  final String _blockPath;
  final Json _reportFields;
  final Json _blockFields;

  /// In a chat, blocking can also tell a coach.
  final bool _inChat;

  Future<void> _report(BuildContext context) => reportMember(
    context,
    path: _reportPath,
    fields: _reportFields,
    onBlocked: onBlocked,
  );

  Future<void> _block(BuildContext context) async {
    final answer = await showDialog<({bool tellCoach})>(
      context: context,
      builder: (_) => _BlockDialog(name: name, inChat: _inChat),
    );
    if (answer == null || !context.mounted) return;
    final done = await attempt(
      context,
      () => context.session.api.post(_blockPath, {
        ..._blockFields,
        if (_inChat) 'tellCoach': answer.tellCoach,
      }),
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
  const _ReportSheet(this.reasons, {required this.canBlock});

  final List<Choice> reasons;
  final bool canBlock;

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
            if (widget.canBlock)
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
