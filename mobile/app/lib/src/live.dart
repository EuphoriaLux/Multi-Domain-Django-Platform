import 'dart:async';
import 'dart:math';

import 'package:flutter/foundation.dart';

import 'api.dart';

/// Keeps a [LiveSocket] open between [start] and [stop]. After a break it
/// connects again, waiting longer each time.
class LiveConnection {
  LiveConnection({
    required this.open,
    required this.onMessage,
    required this.onChange,
    required this.onRefused,
  });

  final Future<LiveSocket> Function() open;
  final ValueChanged<Json> onMessage;

  /// [isConnected] has changed.
  final VoidCallback onChange;

  /// Connecting did not work: no network, or the member may not any more.
  final VoidCallback onRefused;

  LiveSocket? _socket;
  Timer? _pause;
  int _failures = 0;

  /// Counts starts and stops, so that what belongs to an earlier one is
  /// recognised.
  int _run = 0;
  bool _isRunning = false;

  bool get isConnected => _socket != null;

  void start() {
    if (_isRunning) return;
    _isRunning = true;
    _failures = 0;
    _connect(++_run);
  }

  void stop() {
    _isRunning = false;
    _run++;
    _pause?.cancel();
    final socket = _socket;
    _socket = null;
    socket?.close();
  }

  /// False without a connection.
  bool send(Json message) {
    _socket?.send(message);
    return isConnected;
  }

  Future<void> _connect(int run) async {
    final LiveSocket socket;
    try {
      socket = await open();
    } on Exception {
      if (run != _run) return;
      _connectLater(run);
      onRefused();
      return;
    }
    if (run != _run) {
      await socket.close();
      return;
    }
    _socket = socket;
    onChange();
    socket.messages.listen(
      (message) {
        if (run != _run) return;
        _failures = 0;
        onMessage(message);
      },
      onError: (_) {},
      onDone: () {
        if (run != _run) return;
        _socket = null;
        _connectLater(run);
        onChange();
      },
    );
  }

  void _connectLater(int run) {
    final seconds = min(30, 1 << min(_failures++, 5));
    _pause = Timer(Duration(seconds: seconds), () => _connect(run));
  }
}

/// An answer of crush.lu that is asked for again every few seconds while its
/// screen is open, with a countdown in between. Where crush.lu has a WebSocket
/// for it, that only says that something has changed: the app then asks sooner.
abstract class LiveAnswer<T extends Object> extends ChangeNotifier {
  LiveAnswer(this.api, this.path, {required this.every});

  final CrushApi api;
  final String path;
  final Duration every;

  T? get answer => _answer;
  T? _answer;

  /// Why there is nothing to show.
  Object? get error => _error;
  Object? _error;

  /// The last answer is still on the screen, but there was none since.
  bool get isOffline => _isOffline;
  bool _isOffline = false;

  final secondsLeft = ValueNotifier(0);

  @protected
  bool get isOpen => _isOpen;
  bool _isOpen = false;

  LiveConnection? _hints;
  Timer? _poll;
  Timer? _clock;
  int _requests = 0;
  bool _isDisposed = false;

  @protected
  Future<Json> ask() => api.get(path);

  @protected
  T read(Json json);

  @protected
  int secondsOf(T answer) => 0;

  /// The path of the WebSocket, if there is one.
  @protected
  String? socketOf(T answer) => null;

  @protected
  void onHint(Json hint) {}

  /// Right before the listeners hear of [answer].
  @protected
  void onAnswer(T answer, {required T? before}) {}

  /// crush.lu shows the member nothing any more.
  @protected
  void onRefused() {}

  void open() {
    _isOpen = true;
    _poll ??= Timer.periodic(every, (_) => load());
    _clock ??= Timer.periodic(const Duration(seconds: 1), (_) => _tick());
    load();
  }

  /// While the app is not on the screen.
  void pause() {
    _isOpen = false;
    _poll?.cancel();
    _clock?.cancel();
    _poll = _clock = null;
    _listenTo(null);
  }

  void _listenTo(String? socket) {
    if (socket == null) {
      _hints?.stop();
      _hints = null;
    } else {
      _hints ??= LiveConnection(
        open: () => api.connect(socket),
        onMessage: (hint) {
          onHint(hint);
          load();
        },
        onChange: () {},
        onRefused: () {},
      )..start();
    }
  }

  @override
  void dispose() {
    _isDisposed = true;
    _requests++;
    pause();
    secondsLeft.dispose();
    super.dispose();
  }

  void _tick() {
    if (secondsLeft.value == 0) return;
    secondsLeft.value--;
    if (secondsLeft.value == 0) load();
  }

  Future<void> load() async {
    if (_isDisposed) return;
    final number = ++_requests;
    final T answer;
    try {
      answer = read(await ask());
    } on Exception catch (error) {
      if (number != _requests) return;
      if (_answer == null || (error is ApiException && error.isRefusal)) {
        // Nobody's photo or name stays on the screen.
        _answer = null;
        _error = error;
        secondsLeft.value = 0;
        _listenTo(null);
        onRefused();
      } else {
        _isOffline = true;
      }
      notifyListeners();
      return;
    }
    if (number == _requests) _show(answer);
  }

  /// Sends what the member chose. crush.lu answers with how things are then.
  @protected
  Future<void> send(String action, Json fields) =>
      take(() => api.post('$path$action/', fields));

  /// Shows the answer to a request that has changed something.
  @protected
  Future<void> take(Future<Json> Function() request) async {
    final answer = read(await request());
    if (_isDisposed) return;
    // Whatever is still on its way was asked for before.
    _requests++;
    _show(answer);
  }

  void _show(T answer) {
    final before = _answer;
    _answer = answer;
    _error = null;
    _isOffline = false;
    secondsLeft.value = secondsOf(answer);
    _listenTo(isOpen ? socketOf(answer) : null);
    onAnswer(answer, before: before);
    notifyListeners();
  }
}
