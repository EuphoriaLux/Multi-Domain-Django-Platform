import 'dart:async';
import 'dart:math';

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../connect_models.dart';
import '../connect_widgets.dart';
import '../dates.dart';
import '../safety.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'coffee_plan.dart';

/// A message on its way. The server stores it once per [submissionId], so
/// trying again after a lost answer never posts it twice.
class _Outgoing {
  _Outgoing(this.text);

  final String text;
  final String submissionId = _uuid();
  final DateTime writtenAt = DateTime.now();
  bool failed = false;

  static String _uuid() {
    final random = Random.secure();
    final bytes = List.generate(16, (_) => random.nextInt(256));
    bytes[6] = bytes[6] & 0x0f | 0x40;
    bytes[8] = bytes[8] & 0x3f | 0x80;
    final hex = [for (final b in bytes) b.toRadixString(16).padLeft(2, '0')]
        .join();
    return [
      hex.substring(0, 8),
      hex.substring(8, 12),
      hex.substring(12, 16),
      hex.substring(16, 20),
      hex.substring(20),
    ].join('-');
  }
}

/// A Connect chat. While it is on the screen the app asks for new messages
/// every few seconds; otherwise a notification brings the member back.
class ChatPage extends StatefulWidget {
  const ChatPage(this.id, {super.key});

  final int id;

  @override
  State<ChatPage> createState() => _ChatPageState();
}

class _ChatPageState extends State<ChatPage> {
  static const _pollEvery = Duration(seconds: 4);

  final _text = TextEditingController();
  final _scroll = ScrollController();
  late final AppLifecycleListener _lifecycle;
  Timer? _timer;

  ConnectChat? _chat;
  Object? _error;

  /// By id, oldest first.
  List<ChatMessage> _messages = [];
  final _outgoing = <_Outgoing>[];
  Future<void> _sending = Future.value();

  /// The newest message the server listed. A sent message does not move it:
  /// one from the other side may have come just before.
  int _cursor = 0;
  bool _isOpen = true;
  String _closesLabel = '';
  CoffeePlan? _plan;
  bool _hasOlder = false;
  bool _loadingOlder = false;
  bool _polling = false;
  bool _reconnecting = false;
  bool _newBelow = false;

  String get _path => '/api/app/v1/connect/chats/${widget.id}/';
  CrushApi get _api => context.session.api;
  bool get _scrolledUp => _scroll.hasClients && _scroll.offset > 200;

  @override
  void initState() {
    super.initState();
    _scroll.addListener(_onScroll);
    _lifecycle = AppLifecycleListener(
      onHide: () => _timer?.cancel(),
      onShow: () {
        _startPolling();
        _poll();
      },
    );
    _open();
  }

  @override
  void dispose() {
    _timer?.cancel();
    _lifecycle.dispose();
    _scroll.dispose();
    _text.dispose();
    super.dispose();
  }

  void _startPolling() {
    _timer?.cancel();
    _timer = Timer.periodic(_pollEvery, (_) => _poll());
  }

  Future<void> _open() async {
    setState(() => _error = null);
    try {
      final chat = ConnectChat.fromJson(await _api.get(_path));
      if (!mounted) return;
      setState(() => _show(chat));
      _startPolling();
    } on Exception catch (error) {
      if (mounted) setState(() => _error = error);
    }
  }

  void _show(ConnectChat chat) {
    final first = _chat == null;
    _chat = chat;
    if (first) _hasOlder = chat.hasOlder;
    _merge(chat);
  }

  void _merge(ChatPageData page) {
    _add(page.messages);
    if (page.messages.isNotEmpty) {
      _cursor = max(_cursor, page.messages.last.id);
    }
    _isOpen = page.isOpen;
    _closesLabel = page.closesLabel;
    _plan = page.plan;
  }

  void _add(List<ChatMessage> messages) {
    final byId = {
      for (final message in [..._messages, ...messages]) message.id: message,
    };
    _messages = byId.values.toList()..sort((a, b) => a.id.compareTo(b.id));
  }

  /// New messages, while this page is what the member looks at.
  Future<void> _poll() async {
    if (_polling ||
        !mounted ||
        _chat == null ||
        !_isOpen ||
        !(ModalRoute.of(context)?.isCurrent ?? true)) {
      return;
    }
    _polling = true;
    try {
      var more = true;
      while (more && mounted) {
        final sending = _outgoing.length;
        final page = ChatPageData.fromJson(
          await _api.get('${_path}messages/?after=$_cursor'),
        );
        // A message sent meanwhile would show twice; ask again next time.
        if (!mounted || sending != _outgoing.length) return;
        final received = [
          for (final message in page.messages)
            if (!message.mine) message.id,
        ];
        setState(() {
          _merge(page);
          _reconnecting = false;
          if (received.isNotEmpty && _scrolledUp) _newBelow = true;
        });
        if (received.isNotEmpty) {
          await _api.post('${_path}read/', {'messageIds': received});
        }
        more = page.hasMore;
      }
    } on OfflineException {
      if (mounted) setState(() => _reconnecting = true);
    } on ApiException catch (error) {
      // The other member is gone, or this one may not chat any more.
      if (mounted && error.status == 404) setState(() => _error = error);
    } finally {
      _polling = false;
    }
  }

  void _onScroll() {
    if (_newBelow && !_scrolledUp) setState(() => _newBelow = false);
    if (_scroll.position.extentAfter < 400) _loadOlder();
  }

  Future<void> _loadOlder() async {
    if (!_hasOlder || _loadingOlder || _messages.isEmpty) return;
    _loadingOlder = true;
    try {
      final page = ChatPageData.fromJson(
        await _api.get('${_path}messages/?before=${_messages.first.id}'),
      );
      if (!mounted) return;
      setState(() {
        _add(page.messages);
        _hasOlder = page.hasOlder;
      });
    } on Exception {
      // Scrolling again tries again.
    } finally {
      _loadingOlder = false;
    }
  }

  void _send() {
    final text = _text.text.trim();
    if (text.isEmpty) return;
    _text.clear();
    final message = _Outgoing(text);
    setState(() => _outgoing.add(message));
    if (_scroll.hasClients) _scroll.jumpTo(0);
    _deliver(message);
  }

  /// One after the other, so messages arrive in the order they were written.
  void _deliver(_Outgoing message) {
    setState(() => message.failed = false);
    _sending = _sending.then((_) async {
      if (!mounted) return;
      try {
        final answer = await _api.post('${_path}send/', {
          'text': message.text,
          'submissionId': message.submissionId,
        });
        if (!mounted) return;
        setState(() {
          _outgoing.remove(message);
          _add([ChatMessage.fromJson(answer['message'] as Json)]);
          _closesLabel = answer['closes_label'] as String? ?? _closesLabel;
        });
      } on Exception catch (error) {
        if (!mounted) return;
        setState(() => message.failed = true);
        if (error case ApiException(code: 'chat_closed', :final message?)) {
          showMessage(context, message);
          await _open();
        }
      }
    });
  }

  /// Something about the plan: the answer is the chat as it is now.
  Future<bool> _change(String path, Json body) async {
    final answer = await attempt(context, () => _api.post('$_path$path', body));
    if (answer == null || !mounted) return false;
    setState(() => _show(ConnectChat.fromJson(answer)));
    return true;
  }

  Future<void> _editPlan() => showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    backgroundColor: context.crush.card,
    builder: (sheet) => CoffeePlanSheet(
      chat: _chat!,
      plan: _plan,
      onSave: (plan) async {
        if (await _change('plan/', plan) && sheet.mounted) {
          Navigator.pop(sheet);
        }
      },
    ),
  );

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final chat = _chat;
    final error = _error;
    if (error != null || chat == null) {
      return CrushScaffold(
        title: '',
        body: switch (error) {
          null => const Center(child: CircularProgressIndicator()),
          ApiException(status: 404) => Notice(title: l10n.chatNotFound),
          _ => ErrorNotice(error, onRetry: _open),
        },
      );
    }
    final partner = chat.partner;
    return CrushScaffold(
      heading: InkWell(
        onTap: partner.photos.isEmpty
            ? null
            : () => openPhotos(context, partner),
        child: Row(
          spacing: 10,
          children: [
            MemberAvatar(partner.photos.firstOrNull, size: 38),
            Expanded(
              child: Text(partner.name, overflow: TextOverflow.ellipsis),
            ),
          ],
        ),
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
            plan: _plan,
            isOpen: _isOpen,
            closesLabel: _closesLabel,
            onEdit: _editPlan,
            onAnswer: (action) => _change('plan/answer/', {'action': action}),
          ),
          if (_reconnecting) _Strip(l10n.chatReconnecting),
          Expanded(child: _conversation()),
          if (_isOpen) _input(chat.maxLength) else _Strip(l10n.chatEnded),
        ],
      ),
    );
  }

  Widget _conversation() {
    final l10n = context.l10n;
    if (_messages.isEmpty && _outgoing.isEmpty) {
      return _isOpen ? Notice(title: l10n.sayHello) : const SizedBox.shrink();
    }
    final sending = _outgoing.length;
    final count = sending + _messages.length;
    return Stack(
      children: [
        ListView.builder(
          controller: _scroll,
          reverse: true,
          keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 16),
          itemCount: count + (_hasOlder ? 1 : 0),
          itemBuilder: (context, index) {
            if (index == count) {
              return const Padding(
                padding: EdgeInsets.all(12),
                child: Center(child: CircularProgressIndicator()),
              );
            }
            if (index < sending) {
              final message = _outgoing[sending - 1 - index];
              return _Bubble(
                text: message.text,
                mine: true,
                note: message.failed ? l10n.notSent : l10n.sending,
                failed: message.failed,
                onTap: message.failed ? () => _deliver(message) : null,
              );
            }
            final place = _messages.length - 1 - (index - sending);
            final message = _messages[place];
            final day = message.sentAt.toLocal();
            final newDay =
                place == 0 ||
                !isSameDay(_messages[place - 1].sentAt.toLocal(), day);
            return Column(
              children: [
                if (newDay)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 12),
                    child: Text(
                      isSameDay(day, DateTime.now())
                          ? l10n.today
                          : context.shortDay(day),
                      style: TextStyle(
                        fontSize: 12,
                        color: context.crush.muted,
                      ),
                    ),
                  ),
                _Bubble(
                  key: ValueKey(message.id),
                  text: message.text,
                  mine: message.mine,
                  note: context.messageClock(message.sentAt),
                ),
              ],
            );
          },
        ),
        if (_newBelow)
          Positioned(
            bottom: 8,
            left: 0,
            right: 0,
            child: Center(
              child: FilledButton.icon(
                onPressed: () => _scroll.animateTo(
                  0,
                  duration: const Duration(milliseconds: 250),
                  curve: Curves.easeOut,
                ),
                icon: const Icon(Icons.arrow_downward, size: 18),
                label: Text(l10n.newMessages),
              ),
            ),
          ),
      ],
    );
  }

  Widget _input(int maxLength) => Material(
    color: context.crush.bar,
    child: SafeArea(
      top: false,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(12, 8, 8, 8),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.end,
          spacing: 4,
          children: [
            Expanded(
              child: TextField(
                controller: _text,
                minLines: 1,
                maxLines: 5,
                maxLength: maxLength,
                maxLengthEnforcement: MaxLengthEnforcement.enforced,
                textCapitalization: TextCapitalization.sentences,
                decoration: InputDecoration(
                  hintText: context.l10n.typeMessage,
                  counterText: '',
                  filled: true,
                  fillColor: context.crush.card,
                  isDense: true,
                  contentPadding: const EdgeInsets.symmetric(
                    horizontal: 16,
                    vertical: 12,
                  ),
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(24),
                    borderSide: BorderSide.none,
                  ),
                ),
              ),
            ),
            IconButton(
              tooltip: context.l10n.sendMessage,
              onPressed: _send,
              icon: Icon(Icons.send_rounded, color: context.crush.accent),
            ),
          ],
        ),
      ),
    ),
  );
}

class _Strip extends StatelessWidget {
  const _Strip(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    color: context.crush.bar,
    child: SafeArea(
      top: false,
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Text(
          text,
          textAlign: TextAlign.center,
          style: TextStyle(color: context.crush.muted),
        ),
      ),
    ),
  );
}

class _Bubble extends StatelessWidget {
  const _Bubble({
    super.key,
    required this.text,
    required this.mine,
    required this.note,
    this.failed = false,
    this.onTap,
  });

  final String text;
  final bool mine;

  /// When it was sent, or that it is not sent yet.
  final String note;
  final bool failed;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Align(
    alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
    child: GestureDetector(
      onTap: onTap,
      child: Container(
        constraints: BoxConstraints(
          maxWidth: MediaQuery.sizeOf(context).width * 0.78,
        ),
        margin: const EdgeInsets.symmetric(vertical: 3),
        child: Column(
          crossAxisAlignment: mine
              ? CrossAxisAlignment.end
              : CrossAxisAlignment.start,
          spacing: 2,
          children: [
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
              decoration: BoxDecoration(
                color: mine ? context.crush.button : context.crush.card,
                borderRadius: BorderRadius.circular(18).copyWith(
                  bottomRight: mine ? const Radius.circular(4) : null,
                  bottomLeft: mine ? null : const Radius.circular(4),
                ),
              ),
              child: SelectableText(
                text,
                onTap: onTap,
                style: TextStyle(
                  fontSize: 16,
                  height: 1.35,
                  color: mine ? Colors.white : context.crush.text,
                ),
              ),
            ),
            Text(
              note,
              style: TextStyle(
                fontSize: 11,
                color: failed ? context.crush.danger : context.crush.muted,
              ),
            ),
          ],
        ),
      ),
    ),
  );
}
