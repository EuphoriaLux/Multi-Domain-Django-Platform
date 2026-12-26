import 'package:material_ui/material_ui.dart';

import '../connect_models.dart';
import '../connect_widgets.dart';
import '../dates.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'chat_page.dart';

/// All Connect chats, the newest first.
class ChatsList extends StatefulWidget {
  const ChatsList({super.key, this.listKey});

  final GlobalKey<DataPageState<Object?>>? listKey;

  @override
  State<ChatsList> createState() => _ChatsListState();
}

class _ChatsListState extends State<ChatsList>
    with AutomaticKeepAliveClientMixin {
  @override
  bool get wantKeepAlive => true;

  Future<void> _open(ChatSummary chat) =>
      Navigator.of(context)
          .push(MaterialPageRoute<void>(builder: (_) => ChatPage(chat.id)));

  @override
  Widget build(BuildContext context) {
    super.build(context);
    final l10n = context.l10n;
    return DataPage<Object?>(
      key: widget.listKey,
      load: () => context.session.api.fetch(
        '/api/app/v1/connect/chats/',
        ChatSummary.listFromJson,
      ),
      builder: (context, data) {
        final chats = data! as List<ChatSummary>;
        return ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          children: [
            if (chats.isEmpty)
              Notice(title: l10n.noChats, text: l10n.noChatsText)
            else
              Card(
                child: Column(
                  children: [
                    for (final chat in chats)
                      _ChatTile(chat, onTap: () => _open(chat)),
                  ],
                ),
              ),
          ],
        );
      },
    );
  }
}

class _ChatTile extends StatelessWidget {
  const _ChatTile(this.chat, {required this.onTap});

  final ChatSummary chat;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final text = chat.lastText;
    final lastAt = chat.lastAt;
    final closesAt = chat.closesAt;
    final unread = chat.unread > 0;
    final status = switch (chat.status) {
      'meeting_scheduled' => l10n.chatPlanned,
      'meeting_confirmed' => l10n.chatMet,
      'closed' => l10n.chatClosed,
      _ => closesAt == null ? null : l10n.chatEnds(context.day(closesAt)),
    };
    return ListTile(
      onTap: onTap,
      contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
      leading: MemberAvatar(chat.photo, size: 52),
      title: Row(
        spacing: 8,
        children: [
          Expanded(
            child: Text(
              chat.name,
              style: const TextStyle(fontWeight: FontWeight.w600),
            ),
          ),
          if (lastAt != null)
            Text(
              context.messageTime(lastAt),
              style: TextStyle(
                fontSize: 12,
                color: unread ? context.crush.accent : context.crush.muted,
              ),
            ),
        ],
      ),
      subtitle: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 4,
        children: [
          Text(
            text == null
                ? l10n.sayHello
                : chat.lastIsMine
                ? l10n.you(text)
                : text,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(
              color: unread ? context.crush.text : context.crush.muted,
              fontWeight: unread ? FontWeight.w600 : FontWeight.w400,
            ),
          ),
          if (status != null)
            Text(
              status,
              style: TextStyle(fontSize: 12, color: context.crush.muted),
            ),
        ],
      ),
      trailing: unread ? Badge(label: Text('${chat.unread}')) : null,
    );
  }
}
