import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../dates.dart';
import '../home_models.dart';
import '../links.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';

/// What the bell stands for: the latest first, the unread ones marked.
class NotificationsPage extends StatefulWidget {
  const NotificationsPage({super.key});

  @override
  State<NotificationsPage> createState() => _NotificationsPageState();
}

class _NotificationsPageState extends State<NotificationsPage> {
  static const _path = '/api/app/v1/notifications/';
  final _page = GlobalKey<DataPageState<Notifications>>();

  Future<void> _markAllRead() async {
    final api = context.session.api;
    await attempt(context, () => api.post('${_path}read/'));
    await _page.currentState?.reload();
  }

  Future<void> _open(CrushNotification item) async {
    if (item.isUnread) {
      final read = context.session.api.post('$_path${item.id}/read/');
      // The member wants to see what it is about, not wait for this.
      unawaited(read.then((_) {}, onError: (_) {}));
    }
    if (item.path case final path?) return openPath(context, path);
    await _page.currentState?.reload();
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.notifications,
    body: DataPage<Notifications>(
      key: _page,
      load: () => context.session.api.fetch(_path, Notifications.fromJson),
      builder: _content,
    ),
  );

  Widget _content(BuildContext context, Notifications notifications) {
    final l10n = context.l10n;
    final items = notifications.items;
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.symmetric(vertical: 8),
      children: [
        if (items.isEmpty)
          Notice(title: l10n.noNotifications, text: l10n.noNotificationsText),
        if (notifications.unread > 0)
          Align(
            alignment: AlignmentDirectional.centerEnd,
            child: TextButton.icon(
              onPressed: _markAllRead,
              icon: const Icon(Icons.done_all),
              label: Text(l10n.markAllRead),
            ),
          ),
        for (final item in items) _tile(context, item),
      ],
    );
  }

  Widget _tile(BuildContext context, CrushNotification item) {
    final colors = context.crush;
    return ListTile(
      onTap: () => _open(item),
      tileColor: item.isUnread ? colors.accent.withValues(alpha: 0.08) : null,
      contentPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 6),
      minLeadingWidth: 10,
      leading: Icon(
        Icons.circle,
        size: 10,
        color: item.isUnread ? colors.accent : Colors.transparent,
        semanticLabel: item.isUnread ? context.l10n.unread : null,
      ),
      title: Text(
        item.title,
        style: TextStyle(
          fontWeight: item.isUnread ? FontWeight.w600 : FontWeight.w400,
        ),
      ),
      subtitle: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 4,
        children: [
          if (item.body.isNotEmpty)
            Text(item.body, style: TextStyle(color: colors.muted)),
          Text(
            context.messageTime(item.at),
            style: TextStyle(fontSize: 12, color: colors.muted),
          ),
        ],
      ),
    );
  }
}
