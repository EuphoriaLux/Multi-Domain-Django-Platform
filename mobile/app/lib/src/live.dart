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
