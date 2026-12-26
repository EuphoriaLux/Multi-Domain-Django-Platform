import 'package:material_ui/material_ui.dart';

import '../l10n/app_localizations.dart';
import 'session.dart';

/// Makes the [Session] available to every screen.
class SessionScope extends InheritedNotifier<Session> {
  const SessionScope({
    super.key,
    required Session session,
    required super.child,
  }) : super(notifier: session);

  static Session of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<SessionScope>()!.notifier!;
}

extension CrushContext on BuildContext {
  /// Without listening: for callbacks and `initState`.
  Session get session =>
      getInheritedWidgetOfExactType<SessionScope>()!.notifier!;

  L10n get l10n => L10n.of(this);
}
