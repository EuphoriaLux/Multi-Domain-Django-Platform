import 'package:material_ui/material_ui.dart';

import '../api.dart' show Json;
import '../home_models.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';

/// Choosing when a coach calls to verify the member.
class CallPage extends StatefulWidget {
  const CallPage({super.key});

  @override
  State<CallPage> createState() => _CallPageState();
}

class _CallPageState extends State<CallPage> {
  static const _path = '/api/app/v1/call/';
  final _page = GlobalKey<DataPageState<CallInvite>>();
  String? _choice;
  bool _isSending = false;

  Future<void> _send(CallInvite call, Json answer) async {
    setState(() => _isSending = true);
    final api = context.session.api;
    final done = await attempt(
      context,
      () => api.post(_path, {...answer, 'revision': call.revision}),
    );
    if (!mounted) return;
    if (done?['message'] case final String message) {
      showMessage(context, message);
    }
    setState(() {
      _isSending = false;
      _choice = null;
    });
    // Refused means that the invitation is another one by now.
    await _page.currentState?.reload();
  }

  Future<void> _askForOtherTimes(CallInvite call) async {
    final l10n = context.l10n;
    if (call.isBooked &&
        !await confirm(
          context,
          title: l10n.rescheduleQuestion,
          text: l10n.rescheduleText,
          yes: l10n.rescheduleYes,
        )) {
      return;
    }
    if (mounted) await _send(call, {'action': 'request'});
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.verificationCall,
    body: DataPage<CallInvite>(
      key: _page,
      load: () => context.session.api.fetch(_path, CallInvite.fromJson),
      builder: _content,
    ),
  );

  Widget _content(BuildContext context, CallInvite call) {
    final choice = _choice;
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 14,
          children: [
            Text(call.title, style: context.headline(26)),
            if (call.coach case final coach?)
              IconLine(Icons.phone_outlined, coach),
            if (call.when case final time?)
              StatusCard(title: time, tone: 'success'),
            Text(call.text),
            if (call.choices.isNotEmpty) ...[
              _times(call),
              FilledButton(
                onPressed: choice == null || _isSending
                    ? null
                    : () => _send(call, {'action': 'book', 'choice': choice}),
                child: Text(call.confirm),
              ),
            ],
            if (call.otherTimes case final otherTimes?)
              OutlinedButton(
                onPressed: _isSending ? null : () => _askForOtherTimes(call),
                child: Text(otherTimes, textAlign: TextAlign.center),
              ),
          ],
        ),
      ],
    );
  }

  Widget _times(CallInvite call) => Card(
    child: RadioGroup<String>(
      groupValue: _choice,
      onChanged: (value) => setState(() => _choice = value),
      child: Column(
        children: [
          for (final time in call.choices)
            RadioListTile(
              value: time.value,
              title: Text(time.day),
              secondary: Text(
                time.time,
                style: const TextStyle(
                  fontSize: 17,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
        ],
      ),
    ),
  );
}
