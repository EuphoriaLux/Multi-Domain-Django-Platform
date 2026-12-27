import 'dart:async';

import 'package:flutter/foundation.dart';

import 'api.dart';
import 'booking_models.dart';
import 'connect_models.dart';
import 'live.dart';

/// `live` until the event ends, then `recap` for 48 hours. `locked`: something
/// has to be done first.
enum LobbyKind { live, recap, locked, closed }

/// Someone else in the lobby. There is no more than a photo until both have
/// chosen each other.
class LobbyPerson {
  LobbyPerson.fromJson(Json json)
    : handle = json['handle'] as String,
      photo = MemberPhoto.fromJson(json['photo'] as Json),
      name = json['firstName'] as String?,
      isMutual = json['mutual'] as bool? ?? true,
      isChosen = json['chosen'] as bool? ?? true,
      isMet = json['met'] as bool? ?? false;

  /// Stands for this person at this event only.
  final String handle;
  final MemberPhoto photo;
  final String? name;

  /// Both wanted to meet at the event.
  final bool isMutual;

  /// The member has sent a signal, or in the recap has confirmed.
  final bool isChosen;

  /// Both have confirmed that they met, at this event or one before.
  final bool isMet;
}

/// The JSON of `lobby` in `crush_lu/api_member_app_lobby.py`.
class Lobby {
  Lobby.fromJson(Json json)
    : kind = LobbyKind.values.byName(json['kind'] as String),
      title = json['title'] as String,
      isPreview = json['preview'] as bool? ?? false,
      socketPath = json['socketPath'] as String?,
      secondsLeft = json['secondsLeft'] as int? ?? 0,
      signalsLeft = json['signalsLeft'] as int? ?? 0,
      signals = json['signals'] as int? ?? 0,
      interested = json['interested'] as int? ?? 0,
      people = listOf(json['people'] ?? const [], LobbyPerson.fromJson),
      mutuals = listOf(json['mutuals'] ?? const [], LobbyPerson.fromJson),
      peoplePath = json['peoplePath'] as String?,
      cardTitle = maybe(json['card'], (card) => card['title'] as String),
      card = maybe(json['card'], TextWithPage.fromJson);

  final LobbyKind kind;

  /// The event's.
  final String title;

  /// For the coach of the event, who only watches.
  final bool isPreview;
  final String? socketPath;
  final int secondsLeft;
  final int signalsLeft;
  final int signals;

  /// How many have sent the member a signal, or have confirmed that they met,
  /// and got no answer yet.
  final int interested;
  final List<LobbyPerson> people;

  /// Those to say hello to, the newest first.
  final List<LobbyPerson> mutuals;

  /// The page with everyone the member has met.
  final String? peoplePath;

  /// What to do before the lobby opens.
  final String? cardTitle;
  final TextWithPage? card;
}

/// The lobby of an event as one member sees it.
///
/// crush.lu decides on every request what the member may see. The WebSocket
/// (`EventLobbyConsumer`) only says that something has changed; without it the
/// app asks every few seconds, like the website's page (`event-lobby.js`).
class LiveLobby extends LiveAnswer<Lobby> {
  LiveLobby(CrushApi api, int eventId)
    : super(
        api,
        '/api/app/v1/events/$eventId/lobby/',
        every: const Duration(seconds: 15),
      );

  Lobby? get lobby => answer;

  /// The event ended while the lobby was open. The recap waits behind a button.
  bool get hasJustEnded => _hasJustEnded;
  bool _hasJustEnded = false;

  /// After a recap that closed: the page with everyone the member has met.
  String? get peoplePath => _peoplePath;
  String? _peoplePath;

  /// Someone of whom it has just turned out that both chose each other.
  LobbyPerson? get revealed => _revealed;
  LobbyPerson? _revealed;

  /// Someone new is in the lobby: at the event, or a guest who was there
  /// already and has just joined Crush Connect.
  ValueChanged<({bool wasThere})>? onArrival;

  LiveConnection? _connection;

  @override
  Lobby read(Json json) => Lobby.fromJson(json);

  @override
  int secondsOf(Lobby answer) => answer.secondsLeft;

  @override
  void pause() {
    super.pause();
    _disconnect();
  }

  @override
  void onRefused() {
    _revealed = null;
    _hasJustEnded = false;
    _disconnect();
  }

  @override
  void onAnswer(Lobby answer, {required Lobby? before}) {
    _peoplePath = answer.peoplePath ?? _peoplePath;
    if (answer.kind == before?.kind) {
      _revealed = _revealedIn(answer, before: before!);
    } else {
      _revealed = null;
      _hasJustEnded =
          before?.kind == LobbyKind.live && answer.kind == LobbyKind.recap;
    }
    if (answer.kind != LobbyKind.live || answer.socketPath == null) {
      _disconnect();
    } else if (isOpen) {
      _connection ??= LiveConnection(
        open: () => api.connect(answer.socketPath!),
        onMessage: _onHint,
        onChange: () {},
        onRefused: () {},
      )..start();
    }
  }

  void _disconnect() {
    _connection?.stop();
    _connection = null;
  }

  /// Someone new in the list of those who said yes too, else the one shown
  /// so far unless they are gone.
  LobbyPerson? _revealedIn(Lobby now, {required Lobby before}) {
    Iterable<LobbyPerson> known(Lobby lobby) => lobby.kind == LobbyKind.recap
        ? lobby.people.where((person) => person.isMet)
        : lobby.mutuals;
    final handles = {for (final person in known(before)) person.handle};
    return known(now)
            .where((person) => !handles.contains(person.handle))
            .firstOrNull ??
        known(now)
            .where((person) => person.handle == _revealed?.handle)
            .firstOrNull;
  }

  void _onHint(Json hint) {
    if (hint['type'] == 'joined') {
      onArrival?.call((wasThere: (hint['data'] as Json)['onboarded'] == true));
    }
    load();
  }

  void hideRevealed() {
    _revealed = null;
    notifyListeners();
  }

  void openRecap() {
    _hasJustEnded = false;
    notifyListeners();
  }

  /// The person has left, the member is no longer let in, or the event ended.
  static const _outdated = {
    'unknown_participant',
    'not_participant',
    'feature_disabled',
    'phase_closed',
  };

  /// Spends a signal on someone, or in the recap confirms that they met. This
  /// cannot be undone. Null when the lobby was no longer up to date: nothing
  /// has happened then.
  Future<String?> choose(LobbyPerson person) async {
    final action = lobby?.kind == LobbyKind.recap ? 'confirm' : 'signal';
    final Json answer;
    try {
      answer = await api.post('$path$action/', {'handle': person.handle});
    } on ApiException catch (error) {
      if (!_outdated.contains(error.code)) rethrow;
      await load();
      return null;
    }
    await load();
    return answer['result'] as String;
  }
}
