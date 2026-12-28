import 'dart:async';
import 'dart:math';

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'connect_models.dart';
import 'connect_widgets.dart';
import 'dates.dart';
import 'scope.dart';
import 'theme.dart';
import 'widgets.dart';

/// A message on its way. The server stores it once per [submissionId], so
/// trying again after a lost answer never posts it twice.
class OutgoingMessage {
  OutgoingMessage(this.text);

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

/// A conversation with another member at [path]. While it is on the screen the
/// app asks for new messages every few seconds; otherwise a notification brings
/// the member back.
class ChatThread<T extends ChatPageData> extends ChangeNotifier {
  ChatThread(
    this.api,
    this.path, {
    this.query = '',
    required this.parse,
    required this.isShown,
    this.reportsRead = true,
  });

  static const _pollEvery = Duration(seconds: 4);

  final CrushApi api;
  final String path;
  final String query;
  final T Function(Json json) parse;

  /// False while something else covers the chat.
  final bool Function() isShown;

  /// Whether crush.lu wants to know which messages were read.
  final bool reportsRead;

  /// Something new from the other side.
  VoidCallback? onReceived;

  /// Why a message was refused.
  ValueChanged<String>? onRefused;

  Timer? _timer;
  bool _isDisposed = false;

  /// The chat as it was opened, with who it is with.
  T? get chat => _chat;
  T? _chat;

  /// Why there is nothing to show.
  Object? get error => _error;
  Object? _error;

  /// By id, oldest first.
  List<ChatMessage> get messages => _messages;
  List<ChatMessage> _messages = [];

  final outgoing = <OutgoingMessage>[];
  Future<void> _sending = Future.value();

  /// The newest message the server listed. A sent message does not move it:
  /// one from the other side may have come just before.
  int _cursor = 0;

  bool get isOpen => _isOpen;
  bool _isOpen = true;
  String get closesLabel => _closesLabel;
  String _closesLabel = '';
  CoffeePlan? get plan => _plan;
  CoffeePlan? _plan;
  bool get hasOlder => _hasOlder;
  bool _hasOlder = false;
  bool get isReconnecting => _isReconnecting;
  bool _isReconnecting = false;

  bool _loadingOlder = false;
  bool _polling = false;

  @override
  void dispose() {
    _isDisposed = true;
    pause();
    super.dispose();
  }

  void _changed() {
    if (!_isDisposed) notifyListeners();
  }

  Future<void> open() async {
    _error = null;
    _changed();
    try {
      final chat = parse(await api.get('$path$query'));
      if (_isDisposed) return;
      show(chat);
      _startPolling();
    } on Exception catch (error) {
      _error = error;
      _changed();
    }
  }

  /// The app is on the screen again.
  void resume() {
    _startPolling();
    poll();
  }

  void pause() => _timer?.cancel();

  void _startPolling() {
    _timer?.cancel();
    _timer = Timer.periodic(_pollEvery, (_) => poll());
  }

  /// The whole chat as crush.lu just answered.
  void show(T chat) {
    if (_chat == null) _hasOlder = chat.hasOlder;
    _chat = chat;
    _merge(chat);
    _changed();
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

  /// New messages, while this chat is what the member looks at.
  Future<void> poll() async {
    if (_polling || _isDisposed || !isShown()) return;
    if (_chat == null || _error != null || !_isOpen) return;
    _polling = true;
    try {
      var more = true;
      while (more && !_isDisposed) {
        final sending = outgoing.length;
        final page = ChatPageData.fromJson(
          await api.get('${path}messages/?after=$_cursor'),
        );
        // A message sent meanwhile would show twice; ask again next time.
        if (_isDisposed || sending != outgoing.length) return;
        final received = [
          for (final message in page.messages)
            if (!message.mine) message.id,
        ];
        _merge(page);
        _isReconnecting = false;
        if (received.isNotEmpty) onReceived?.call();
        _changed();
        if (received.isNotEmpty && reportsRead) {
          await api.post('${path}read/', {'messageIds': received});
        }
        more = page.hasMore;
      }
    } on OfflineException {
      _isReconnecting = true;
      _changed();
    } on ApiException catch (error) {
      // The other member is gone, or this one may not chat any more.
      if (const [404, 409].contains(error.status)) {
        _error = error;
        _changed();
      }
    } finally {
      _polling = false;
    }
  }

  Future<void> loadOlder() async {
    if (!_hasOlder || _loadingOlder || _messages.isEmpty) return;
    _loadingOlder = true;
    try {
      final page = ChatPageData.fromJson(
        await api.get('${path}messages/?before=${_messages.first.id}'),
      );
      _add(page.messages);
      _hasOlder = page.hasOlder;
      _changed();
    } on Exception {
      // Scrolling again tries again.
    } finally {
      _loadingOlder = false;
    }
  }

  void send(String text) {
    final message = OutgoingMessage(text);
    outgoing.add(message);
    deliver(message);
  }

  /// One after the other, so messages arrive in the order they were written.
  void deliver(OutgoingMessage message) {
    message.failed = false;
    _changed();
    _sending = _sending.then((_) async {
      if (_isDisposed) return;
      try {
        final answer = await api.post('${path}send/', {
          'text': message.text,
          'submissionId': message.submissionId,
        });
        outgoing.remove(message);
        _add([ChatMessage.fromJson(answer['message'] as Json)]);
        _closesLabel = answer['closes_label'] as String? ?? _closesLabel;
        _changed();
      } on Exception catch (error) {
        message.failed = true;
        _changed();
        if (error case ApiException(status: 409, :final message?)) {
          if (_isDisposed) return;
          onRefused?.call(message);
          await open();
        }
      }
    });
  }
}

/// A page with a [ChatThread] of its own.
mixin ShowsChat<W extends StatefulWidget, T extends ChatPageData> on State<W> {
  late final ChatThread<T> thread;
  late final AppLifecycleListener _lifecycle;

  /// Where the chat is in the app's API.
  String get path;

  /// For the first request only.
  String get query => '';
  T parse(Json json);

  /// Tells crush.lu which messages were read.
  bool get reportsRead => true;

  Widget errorPage(Object error);
  Widget chatPage(T chat);

  @override
  void initState() {
    super.initState();
    thread = ChatThread<T>(
      context.session.api,
      path,
      query: query,
      parse: parse,
      isShown: () => mounted && (ModalRoute.of(context)?.isCurrent ?? true),
      reportsRead: reportsRead,
    );
    thread.onRefused = (message) => showMessage(context, message);
    thread.open();
    _lifecycle = AppLifecycleListener(
      onHide: thread.pause,
      onShow: thread.resume,
    );
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    thread.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: thread,
    builder: (context, _) {
      final (error, chat) = (thread.error, thread.chat);
      if (error != null) return errorPage(error);
      if (chat != null) return chatPage(chat);
      return const CrushScaffold(
        title: '',
        body: Center(child: CircularProgressIndicator()),
      );
    },
  );
}

/// Who the chat is with, on top of the page.
class ChatHeading extends StatelessWidget {
  const ChatHeading(this.partner, {super.key, required this.onTap});

  final ConnectMember partner;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => InkWell(
    onTap: onTap,
    child: Row(
      spacing: 10,
      children: [
        MemberAvatar(partner.photos.firstOrNull, size: 38),
        Expanded(child: Text(partner.name, overflow: TextOverflow.ellipsis)),
      ],
    ),
  );
}

/// The messages of a [ChatThread] with the line to write in.
class ChatView extends StatefulWidget {
  const ChatView(this.thread, {super.key, required this.maxLength, this.intro});

  final ChatThread thread;
  final int maxLength;

  /// Comes before the first message.
  final Widget? intro;

  @override
  State<ChatView> createState() => _ChatViewState();
}

class _ChatViewState extends State<ChatView> {
  final _text = TextEditingController();
  final _scroll = ScrollController();
  bool _newBelow = false;

  bool get _scrolledUp => _scroll.hasClients && _scroll.offset > 200;

  @override
  void initState() {
    super.initState();
    _scroll.addListener(_onScroll);
    widget.thread.onReceived = () {
      if (_scrolledUp) setState(() => _newBelow = true);
    };
  }

  @override
  void dispose() {
    widget.thread.onReceived = null;
    _scroll.dispose();
    _text.dispose();
    super.dispose();
  }

  void _onScroll() {
    if (_newBelow && !_scrolledUp) setState(() => _newBelow = false);
    if (_scroll.position.extentAfter < 400) widget.thread.loadOlder();
  }

  void _send() {
    final text = _text.text.trim();
    if (text.isEmpty) return;
    _text.clear();
    widget.thread.send(text);
    if (_scroll.hasClients) _scroll.jumpTo(0);
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final thread = widget.thread;
    return ListenableBuilder(
      listenable: thread,
      builder: (context, _) => Column(
        children: [
          if (thread.isReconnecting) _Strip(l10n.chatReconnecting),
          Expanded(child: _conversation()),
          if (thread.isOpen) _input() else _Strip(l10n.chatEnded),
        ],
      ),
    );
  }

  Widget _conversation() {
    final l10n = context.l10n;
    final thread = widget.thread;
    final (:messages, :outgoing) = (
      messages: thread.messages,
      outgoing: thread.outgoing,
    );
    final intro = widget.intro;
    if (messages.isEmpty && outgoing.isEmpty) {
      final hello = thread.isOpen
          ? Notice(title: l10n.sayHello)
          : const SizedBox.shrink();
      if (intro == null) return hello;
      return SingleChildScrollView(
        padding: const EdgeInsets.all(12),
        child: Column(children: [intro, hello]),
      );
    }
    final sending = outgoing.length;
    final count = sending + messages.length;
    return Stack(
      children: [
        ListView.builder(
          controller: _scroll,
          reverse: true,
          keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 16),
          itemCount: count + (thread.hasOlder || intro != null ? 1 : 0),
          itemBuilder: (context, index) {
            if (index == count && !thread.hasOlder) return intro;
            if (index == count) {
              return const Padding(
                padding: EdgeInsets.all(12),
                child: Center(child: CircularProgressIndicator()),
              );
            }
            if (index < sending) {
              final message = outgoing[sending - 1 - index];
              final onTap = message.failed
                  ? () => thread.deliver(message)
                  : null;
              return Bubble(
                isMine: true,
                note: message.failed ? l10n.notSent : l10n.sending,
                hasFailed: message.failed,
                onTap: onTap,
                child: SelectableText(message.text, onTap: onTap),
              );
            }
            final place = messages.length - 1 - (index - sending);
            final message = messages[place];
            final day = message.sentAt.toLocal();
            final newDay =
                place == 0 ||
                !isSameDay(messages[place - 1].sentAt.toLocal(), day);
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
                Bubble(
                  key: ValueKey(message.id),
                  isMine: message.mine,
                  note: [
                    if (message.coach case final coach?) l10n.coachNamed(coach),
                    context.messageClock(message.sentAt),
                  ].join(' · '),
                  child: SelectableText(message.text),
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

  Widget _input() => Material(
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
                maxLength: widget.maxLength,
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

/// A message, on the side of who wrote it.
class Bubble extends StatelessWidget {
  const Bubble({
    super.key,
    required this.isMine,
    required this.note,
    this.hasFailed = false,
    this.onTap,
    required this.child,
  });

  final bool isMine;

  /// When it was sent, or that it is not sent yet.
  final String note;
  final bool hasFailed;
  final VoidCallback? onTap;
  final Widget child;

  @override
  Widget build(BuildContext context) => Align(
    alignment: isMine ? Alignment.centerRight : Alignment.centerLeft,
    child: GestureDetector(
      onTap: onTap,
      child: Container(
        constraints: BoxConstraints(
          maxWidth: MediaQuery.sizeOf(context).width * 0.78,
        ),
        margin: const EdgeInsets.symmetric(vertical: 3),
        child: Column(
          crossAxisAlignment: isMine
              ? CrossAxisAlignment.end
              : CrossAxisAlignment.start,
          spacing: 2,
          children: [
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
              decoration: BoxDecoration(
                color: isMine ? context.crush.button : context.crush.card,
                borderRadius: BorderRadius.circular(18).copyWith(
                  bottomRight: isMine ? const Radius.circular(4) : null,
                  bottomLeft: isMine ? null : const Radius.circular(4),
                ),
              ),
              child: DefaultTextStyle.merge(
                style: TextStyle(
                  fontSize: 16,
                  height: 1.35,
                  color: isMine ? Colors.white : context.crush.text,
                ),
                child: child,
              ),
            ),
            Text(
              note,
              style: TextStyle(
                fontSize: 11,
                color: hasFailed ? context.crush.danger : context.crush.muted,
              ),
            ),
          ],
        ),
      ),
    ),
  );
}
