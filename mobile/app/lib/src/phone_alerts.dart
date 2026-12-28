import 'package:material_ui/material_ui.dart';

import 'push.dart';
import 'scope.dart';
import 'widgets.dart';

/// Whether the phone lets the app show alerts, and the way to change that.
class PhoneAlerts extends StatefulWidget {
  const PhoneAlerts({super.key, required this.onChanged});

  /// The member turned them on: crush.lu knows about this phone now.
  final VoidCallback onChanged;

  @override
  State<PhoneAlerts> createState() => _PhoneAlertsState();
}

class _PhoneAlertsState extends State<PhoneAlerts>
    with ReloadsWhenShown<PhoneAlerts> {
  PushPermission? _permission;

  /// Also when the member comes back from the phone's settings.
  @override
  Future<void> reload() async {
    final permission = await context.session.push?.permission();
    if (mounted) setState(() => _permission = permission);
  }

  Future<void> _ask(Push push) async {
    await push.ask();
    await reload();
    if (mounted) widget.onChanged();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final push = context.session.push;
    final permission = _permission;
    if (push == null || permission == null) return const SizedBox.shrink();
    final isOn = permission == PushPermission.on;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 10,
      children: [
        IconLine(
          isOn
              ? Icons.notifications_active_outlined
              : Icons.notifications_off_outlined,
          isOn ? l10n.phoneAlertsOn : l10n.phoneAlertsOff,
          strong: isOn,
        ),
        if (permission == PushPermission.canAsk)
          FilledButton(onPressed: () => _ask(push), child: Text(l10n.pushTitle))
        else
          OutlinedButton(
            onPressed: push.openSettings,
            child: Text(l10n.phoneAlertsSettings, textAlign: TextAlign.center),
          ),
      ],
    );
  }
}
