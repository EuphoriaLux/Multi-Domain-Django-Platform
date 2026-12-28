import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

/// Where the app keeps the session and the copies for offline use.
abstract interface class KeyValueStore {
  Future<String?> read(String key);
  Future<void> write(String key, String value);
  Future<void> delete(String key);
  Future<void> clear();
}

/// The server answered with an error. [code] is the machine-readable reason.
class ApiException implements Exception {
  const ApiException(this.status, this.code, {this.message, this.path});
  final int status;
  final String code;

  /// The reason in the member's language, where the server gives one.
  final String? message;

  /// With the code `open_page`: the crush.lu page that comes first.
  final String? path;

  /// The member may not see this, or not any more.
  bool get isRefusal => const [401, 403, 404].contains(status);

  @override
  String toString() => 'ApiException($status, $code)';
}

/// No answer from the server: no network, a timeout, or an outage.
class OfflineException implements Exception {
  const OfflineException();
}

/// What a screen shows: the data, and whether it is a saved copy.
class Loaded<T> {
  const Loaded(this.value, {this.saved = false});
  final T value;
  final bool saved;
}

typedef Json = Map<String, dynamic>;

/// An open WebSocket with JSON messages both ways.
abstract interface class LiveSocket {
  /// Ends when the connection does.
  Stream<Json> get messages;
  void send(Json message);
  Future<void> close();
}

typedef OpenSocket = Future<LiveSocket> Function(
  Uri address,
  Map<String, String> headers,
);

List<T> listOf<T>(Object? items, T Function(Json) parse) => [
  for (final item in items! as List) parse(item as Json),
];

T? maybe<T>(Object? json, T Function(Json) parse) =>
    json == null ? null : parse(json as Json);

/// Talks to crush.lu with the member's Django session.
///
/// The session cookie lives in the phone's secure storage and is sent only to
/// [origin].
class CrushApi {
  CrushApi({
    required this.origin,
    required this.platform,
    required this.userAgent,
    required this._store,
    http.Client? client,
    this._openSocket = PhoneSocket.open,
    this.onSignedOut,
  }) : _client = client ?? http.Client();

  static const _sessionKey = 'session';
  static const _savedPrefix = 'saved:';
  static const _keptCookies = {'sessionid', 'csrftoken'};
  static const _timeout = Duration(seconds: 20);

  final String origin;
  final String platform;
  final String userAgent;
  final KeyValueStore _store;
  final http.Client _client;
  final OpenSocket _openSocket;

  /// Called when the server no longer accepts the session.
  void Function()? onSignedOut;

  /// Sent as Accept-Language: labels and page paths come back in it.
  String language = 'en';

  Map<String, String> _cookies = {};

  bool get hasSession => _cookies.containsKey('sessionid');

  Future<void> restore() async {
    final saved = await _store.read(_sessionKey);
    if (saved != null) {
      _cookies = Map<String, String>.from(jsonDecode(saved) as Map);
    }
  }

  /// Forget the member: the session and every saved copy.
  Future<void> forget() async {
    _cookies = {};
    await _store.clear();
  }

  /// Another account has the session now: its saved copies are not theirs.
  Future<void> forgetCopies() async {
    await _store.clear();
    await _store.write(_sessionKey, jsonEncode(_cookies));
  }

  /// Members' photos are only served with the session.
  Map<String, String> photoHeaders(String url) => {
    'User-Agent': userAgent,
    if (url.startsWith('$origin/')) 'Cookie': _cookieHeader,
  };

  String get _cookieHeader =>
      _cookies.entries.map((c) => '${c.key}=${c.value}').join('; ');

  Future<Json> get(String path) => _send('GET', path);

  Future<Json> post(String path, [Json body = const {}]) =>
      _send('POST', path, body);

  /// Opens one of the website's WebSockets with the member's session.
  Future<LiveSocket> connect(String path) =>
      _openSocket(Uri.parse(origin.replaceFirst('http', 'ws')).resolve(path), {
        'Cookie': _cookieHeader,
        // The server only accepts its own pages, and so its own address.
        'Origin': origin,
        'User-Agent': userAgent,
      });

  /// GET that keeps a copy on the phone and falls back to it when offline.
  Future<Loaded<T>> load<T>(String path, T Function(Json) parse) async {
    try {
      final data = await get(path);
      final value = parse(data);
      if (hasSession) {
        await _store.write('$_savedPrefix$path', jsonEncode(data));
      }
      return Loaded(value);
    } on OfflineException {
      final copy = await saved(path, parse);
      if (copy == null) rethrow;
      return copy;
    }
  }

  /// GET without a copy on the phone, for what shows other members.
  Future<Loaded<T>> fetch<T>(String path, T Function(Json) parse) async =>
      Loaded(parse(await get(path)));

  /// The copy of an earlier [load], if there is one.
  Future<Loaded<T>?> saved<T>(String path, T Function(Json) parse) async {
    final text = await _store.read('$_savedPrefix$path');
    if (text == null) return null;
    return Loaded(parse(jsonDecode(text) as Json), saved: true);
  }

  /// POSTs a file as the form field [field], and [answers] beside it.
  Future<Json> upload(
    String path,
    String field,
    List<int> bytes, {
    required String filename,
    Json answers = const {},
  }) => _exchange(
    http.MultipartRequest('POST', Uri.parse('$origin$path'))
      ..fields.addAll({if (answers.isNotEmpty) 'data': jsonEncode(answers)})
      ..files.add(
        http.MultipartFile.fromBytes(field, bytes, filename: filename),
      ),
    timeout: const Duration(minutes: 2),
  );

  Future<Json> _send(String method, String path, [Json? body]) {
    final request = http.Request(method, Uri.parse('$origin$path'));
    if (body != null) {
      request.headers['Content-Type'] = 'application/json';
      request.body = jsonEncode(body);
    }
    return _exchange(request);
  }

  Future<Json> _exchange(
    http.BaseRequest request, {
    Duration timeout = _timeout,
  }) async {
    final hadSession = hasSession;
    request
      ..followRedirects = false
      ..headers.addAll({
        'Accept': 'application/json',
        'Accept-Language': language,
        'User-Agent': userAgent,
        'X-Crush-Client': '$platform-app',
        if (_cookies.isNotEmpty) 'Cookie': _cookieHeader,
        // Django checks both on every signed-in POST over https.
        if (request.method != 'GET') ...{
          'Referer': '$origin/',
          'X-CSRFToken': ?_cookies['csrftoken'],
        },
      });

    final http.Response response;
    try {
      response = await http.Response.fromStream(
        await _client.send(request).timeout(timeout),
      ).timeout(timeout);
    } on TimeoutException {
      throw const OfflineException();
    } on SocketException {
      throw const OfflineException();
    } on HttpException {
      throw const OfflineException();
    } on http.ClientException {
      throw const OfflineException();
    }
    await _keepCookies(response);

    if (response.statusCode >= 500) throw const OfflineException();
    final data = _json(response);
    if (response.statusCode == 200 && data != null) return data;

    final code = data?['code'] ?? data?['error_code'] ?? data?['error'];
    if (response.statusCode == 401 && hadSession) onSignedOut?.call();
    // Too many tries: the sentence is in "error" next to its code.
    final message =
        data?['message'] ??
        (data?['error_code'] == null ? null : data?['error']);
    final page = data?['path'];
    throw ApiException(
      response.statusCode,
      code is String ? code : 'unknown',
      message: message is String && message.isNotEmpty ? message : null,
      path: page is String ? page : null,
    );
  }

  static Json? _json(http.Response response) {
    try {
      final data = jsonDecode(utf8.decode(response.bodyBytes));
      return data is Json ? data : null;
    } on FormatException {
      return null;
    }
  }

  Future<void> _keepCookies(http.Response response) async {
    var changed = false;
    for (final header
        in response.headersSplitValues['set-cookie'] ?? const []) {
      final Cookie cookie;
      try {
        cookie = Cookie.fromSetCookieValue(header);
      } on Exception {
        continue;
      }
      if (!_keptCookies.contains(cookie.name)) continue;
      final expired = cookie.value.isEmpty || (cookie.maxAge ?? 1) <= 0;
      if (expired) {
        changed = _cookies.remove(cookie.name) != null || changed;
      } else if (_cookies[cookie.name] != cookie.value) {
        _cookies[cookie.name] = cookie.value;
        changed = true;
      }
    }
    if (changed) await _store.write(_sessionKey, jsonEncode(_cookies));
  }
}

class PhoneSocket implements LiveSocket {
  PhoneSocket._(this._socket);

  static Future<LiveSocket> open(
    Uri address,
    Map<String, String> headers,
  ) async {
    // Without this the phone would add a User-Agent of its own.
    final client = HttpClient()..userAgent = null;
    final socket = await WebSocket.connect(
      '$address',
      headers: headers,
      customClient: client,
    ).timeout(CrushApi._timeout);
    // Notices a connection that went away without a word.
    socket.pingInterval = const Duration(seconds: 15);
    return PhoneSocket._(socket);
  }

  final WebSocket _socket;

  @override
  Stream<Json> get messages =>
      _socket.map((text) => jsonDecode(text as String) as Json);

  @override
  void send(Json message) => _socket.add(jsonEncode(message));

  @override
  Future<void> close() => _socket.close();
}
