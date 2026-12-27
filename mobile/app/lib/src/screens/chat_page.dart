import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../chat.dart';
import '../connect_models.dart';
import '../connect_widgets.dart';
import '../safety.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'coffee_plan.dart';

/// A Connect chat.
class ChatPage extends StatefulWidget {
  const ChatPage(this.id, {super.key});

  final int id;

  @override
  State<ChatPage> createState() => _ChatPageState();
}

class _ChatPageState extends State<ChatPage>
    with ShowsChat<ChatPage, ConnectChat> {
  @override
  String get path => '/api/app/v1/connect/chats/${widget.id}/';

  @override
  ConnectChat parse(Json json) => ConnectChat.fromJson(json);

  /// Something about the plan: the answer is the chat as it is now.
  Future<bool> _change(String action, Json body) async {
    final answer = await attempt(
      context,
      () => context.session.api.post('$path$action', body),
    );
    if (answer == null || !mounted) return false;
    thread.show(ConnectChat.fromJson(answer));
    return true;
  }

  Future<void> _editPlan() => showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    backgroundColor: context.crush.card,
    builder: (sheet) => CoffeePlanSheet(
      chat: thread.chat!,
      plan: thread.plan,
      onSave: (plan) async {
        if (await _change('plan/', plan) && sheet.mounted) {
          Navigator.pop(sheet);
        }
      },
    ),
  );

  @override
  Widget errorPage(Object error) => CrushScaffold(
    title: '',
    body: error is ApiException && error.status == 404
        ? Notice(title: context.l10n.chatNotFound)
        : ErrorNotice(error, onRetry: thread.open),
  );

  @override
  Widget chatPage(ConnectChat chat) {
    final l10n = context.l10n;
    final partner = chat.partner;
    return CrushScaffold(
      heading: ChatHeading(
        partner,
        onTap: partner.photos.isEmpty
            ? null
            : () => openPhotos(context, partner),
      ),
      actions: [
        SafetyMenu(
          memberId: partner.id,
          name: partner.name,
          source: 'connect_chat',
          chatId: chat.id,
          onBlocked: () => Navigator.pop(context),
          extra: [
            (
              icon: Icons.health_and_safety_outlined,
              label: l10n.meetSafely,
              onTap: () => openWebPage(context, chat.safetyPath),
            ),
          ],
        ),
      ],
      body: Column(
        children: [
          CoffeePlanBar(
            partner: partner,
            plan: thread.plan,
            isOpen: thread.isOpen,
            closesLabel: thread.closesLabel,
            onEdit: _editPlan,
            onAnswer: (action) => _change('plan/answer/', {'action': action}),
          ),
          Expanded(child: ChatView(thread, maxLength: chat.maxLength)),
        ],
      ),
    );
  }
}
