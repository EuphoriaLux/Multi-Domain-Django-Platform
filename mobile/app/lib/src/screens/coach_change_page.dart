import 'package:material_ui/material_ui.dart';

import '../home_models.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';

/// Asking the team for a different coach. Free, for everyone.
class CoachChangePage extends StatefulWidget {
  const CoachChangePage({super.key});

  @override
  State<CoachChangePage> createState() => _CoachChangePageState();
}

class _CoachChangePageState extends State<CoachChangePage> {
  static const _path = '/api/app/v1/coach-change/';
  final _note = TextEditingController();
  String? _reason;
  bool _isSending = false;

  @override
  void dispose() {
    _note.dispose();
    super.dispose();
  }

  Future<void> _send() async {
    setState(() => _isSending = true);
    final api = context.session.api;
    final answer = await attempt(
      context,
      () => api.post(_path, {'reason': _reason, 'note': _note.text}),
    );
    if (!mounted) return;
    setState(() => _isSending = false);
    if (answer == null) return;
    showMessage(context, answer['message'] as String);
    Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.otherCoach,
    body: DataPage<CoachChange>(
      load: () => context.session.api.fetch(_path, CoachChange.fromJson),
      builder: _content,
    ),
  );

  Widget _content(BuildContext context, CoachChange change) => ListView(
    physics: const AlwaysScrollableScrollPhysics(),
    padding: const EdgeInsets.all(20),
    children: [
      Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 14,
        children: [
          Text(change.title, style: context.headline(26)),
          Text(change.text, style: TextStyle(color: context.crush.muted)),
          if (change.waitingTitle case final title?)
            StatusCard(title: title, text: change.waitingText)
          else
            ..._form(change),
        ],
      ),
    ],
  );

  List<Widget> _form(CoachChange change) => [
    Text(
      change.question,
      style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
    ),
    RadioGroup<String>(
      groupValue: _reason,
      onChanged: (value) => setState(() => _reason = value),
      child: Column(
        children: [
          for (final (value, label) in change.reasons)
            RadioListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(label),
              value: value,
            ),
        ],
      ),
    ),
    TextField(
      controller: _note,
      maxLines: 4,
      maxLength: 1000,
      decoration: InputDecoration(
        labelText: change.note,
        alignLabelWithHint: true,
        helperText: change.noteHelp,
        helperMaxLines: 4,
        border: const OutlineInputBorder(),
        counterText: '',
      ),
    ),
    FilledButton(
      onPressed: _reason == null || _isSending ? null : _send,
      child: Text(change.submit),
    ),
  ];
}
