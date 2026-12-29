import 'package:flutter/foundation.dart';

import 'api.dart';
import 'live.dart';

/// The JSON of `crush_lu/api_member_app_cache.py`.

/// `lobby` until the coach starts, then `play` from station to station, or
/// `walk` for the one in which partners change.
enum HuntKind { lobby, walk, play, finished }

class HuntTeam {
  HuntTeam.fromJson(Json json)
    : name = json['name'] as String,
      color = json['color'] as String,
      joinCode = json['joinCode'] as String?,
      members = [for (final name in json['members'] as List) name as String],
      canLeave = json['canLeave'] as bool;

  final String name;

  /// "#f97316"
  final String color;

  /// None where the coach makes the teams.
  final String? joinCode;
  final List<String> members;
  final bool canLeave;
}

/// One line of a list of teams.
typedef TeamSize = ({String name, String color, int count});

class HuntLobby {
  HuntLobby.fromJson(Json json)
    : text = json['text'] as String?,
      title = json['title'] as String?,
      note = json['note'] as String?,
      isRegistered = json['isRegistered'] as bool,
      isWaiting = json['isWaiting'] as bool,
      canJoin = json['canJoin'] as bool,
      teamSize = json['teamSize'] as int?,
      teams = listOf(
        json['teams'],
        (team) => (
          name: team['name'] as String,
          color: team['color'] as String,
          count: team['count'] as int,
        ),
      );

  final String? text;

  /// Why the member can't play, or what to do first.
  final String? title;
  final String? note;
  final bool isRegistered;

  /// For the coach to start the hunt.
  final bool isWaiting;
  final bool canJoin;
  final int? teamSize;
  final List<TeamSize> teams;
}

typedef Place = ({double lat, double lng});

Place _place(Json json) => (
  lat: (json['lat'] as num).toDouble(),
  lng: (json['lng'] as num).toDouble(),
);

class HuntMap {
  HuntMap.fromJson(Json json)
    : target = _place(json),
      radius = json['radius'] as int,
      trail = listOf(json['trail'], _place);

  final Place target;

  /// How close the team has to get, in metres.
  final int radius;

  /// The stations behind the team.
  final List<Place> trail;
}

class HuntStation {
  HuntStation.fromJson(Json json)
    : id = json['id'] as int,
      order = json['order'] as int,
      name = json['name'] as String,
      text = json['text'] as String?,
      photoUrl = json['photoUrl'] as String?,
      needsLocation = json['needsLocation'] as bool,
      needsCode = json['needsCode'] as bool,
      isUnlocked = json['isUnlocked'] as bool,
      showsWay = json['showsWay'] as bool,
      map = maybe(json['map'], HuntMap.fromJson);

  final int id;
  final int order;
  final String name;

  /// The clue on how to get there.
  final String? text;
  final String? photoUrl;

  /// The team still has to arrive there.
  final bool needsLocation;

  /// The team still has to scan the QR code there.
  final bool needsCode;
  final bool isUnlocked;

  /// False when the hunt keeps distance and direction to itself.
  final bool showsWay;
  final HuntMap? map;
}

class HuntHint {
  HuntHint.fromJson(Json json)
    : number = json['number'] as int,
      cost = json['cost'] as int,
      text = json['text'] as String?;

  final int number;
  final int cost;

  /// Null until the team has asked for it.
  final String? text;
}

enum QuestionKind { choice, photo, text }

class HuntQuestion {
  HuntQuestion.fromJson(Json json)
    : id = json['id'] as int,
      kind = QuestionKind.values.byName(json['kind'] as String),
      text = json['text'] as String,
      options = listOf(
        json['options'],
        (option) =>
            (key: option['key'] as String, text: option['text'] as String),
      ),
      points = json['points'] as int,
      number = json['number'] as int,
      total = json['total'] as int,
      tries = json['tries'] as int,
      lastAnswer = json['lastAnswer'] as String,
      hints = listOf(json['hints'], HuntHint.fromJson);

  final int id;
  final QuestionKind kind;
  final String text;
  final List<({String key, String text})> options;
  final int points;
  final int number;
  final int total;
  final int tries;
  final String lastAnswer;
  final List<HuntHint> hints;
}

class HuntPlay {
  HuntPlay.fromJson(Json json)
    : points = json['points'] as int,
      stations = json['stations'] as int,
      station = maybe(json['station'], HuntStation.fromJson),
      question = maybe(json['question'], HuntQuestion.fromJson);

  final int points;
  final int stations;
  final HuntStation? station;
  final HuntQuestion? question;
}

class HuntRank {
  HuntRank.fromJson(Json json)
    : name = json['name'] as String,
      color = json['color'] as String,
      points = json['points'] as int,
      isMine = json['isMine'] as bool,
      hasFinished = json['hasFinished'] as bool;

  final String name;
  final String color;
  final int points;
  final bool isMine;
  final bool hasFinished;
}

class HuntResult {
  HuntResult.fromJson(Json json)
    : points = json['points'] as int,
      rank = json['rank'] as int?,
      isFinal = json['isFinal'] as bool,
      ranking = listOf(json['ranking'], HuntRank.fromJson),
      route = listOf(
        json['route'],
        (stop) => (
          name: stop['name'] as String,
          points: stop['points'] as int,
          isDone: stop['isDone'] as bool,
        ),
      );

  final int points;
  final int? rank;

  /// False while other teams are still out there.
  final bool isFinal;
  final List<HuntRank> ranking;
  final List<({String name, int points, bool isDone})> route;
}

/// A right answer. With it the station, or the whole hunt, may be done too.
enum CelebrationKind { answer, station, hunt }

class HuntCelebration {
  HuntCelebration.fromJson(Json json)
    : kind = CelebrationKind.values.byName(json['kind'] as String),
      points = json['points'] as int?,
      text = json['text'] as String?;

  final CelebrationKind kind;
  final int? points;
  final String? text;
}

class Hunt {
  Hunt.fromJson(Json json)
    : kind = HuntKind.values.byName(json['kind'] as String),
      eventId = json['id'] as int,
      game = json['game'] as String,
      title = json['title'] as String,
      event = json['event'] as String,
      eventPath = json['eventPath'] as String,
      socketPath = json['socketPath'] as String?,
      team = maybe(json['team'], HuntTeam.fromJson),
      links = listOf(
        json['links'],
        (link) =>
            (label: link['label'] as String, path: link['path'] as String),
      ),
      lobby = maybe(json['lobby'], HuntLobby.fromJson),
      play = maybe(json['play'], HuntPlay.fromJson),
      result = maybe(json['result'], HuntResult.fromJson),
      notice = maybe(json['notice'], (notice) => notice['text'] as String),
      celebration = maybe(json['celebration'], HuntCelebration.fromJson),
      isWrong = json['isWrong'] as bool;

  final HuntKind kind;
  final int eventId;

  /// "Crush Cache", or "Crush Walk" for the one with changing partners.
  final String game;
  final String title;
  final String event;
  final String eventPath;
  final String? socketPath;
  final HuntTeam? team;

  /// For coaches who try a hunt out.
  final List<({String label, String path})> links;
  final HuntLobby? lobby;
  final HuntPlay? play;
  final HuntResult? result;

  /// Only in the answer to something the member did.
  final String? notice;
  final HuntCelebration? celebration;
  final bool isWrong;
}

/// A hunt as one member of a team sees it. What one of them does moves the
/// whole team on, so the other phones hear of it over the WebSocket.
class LiveHunt extends LiveAnswer<Hunt> {
  LiveHunt(CrushApi api, int eventId)
    : super(
        api,
        '/api/app/v1/events/$eventId/cache/',
        // The WebSocket says nothing of an arrival, a scan or a hint.
        every: const Duration(seconds: 5),
      );

  /// What to say about a scan, or about a run that started over.
  ValueChanged<String>? onNotice;

  /// The team has just reached the station with this name.
  ValueChanged<String>? onArrival;

  /// A teammate found the code, or the coach opened the station.
  VoidCallback? onOpened;

  /// Stays until the member goes on.
  HuntCelebration? get celebration => _celebration;
  HuntCelebration? _celebration;

  /// The last answer of this member was wrong.
  bool get isWrong => _isWrong;
  bool _isWrong = false;

  @override
  Hunt read(Json json) => Hunt.fromJson(json);

  @override
  String? socketOf(Hunt answer) =>
      answer.kind == HuntKind.finished ? null : answer.socketPath;

  @override
  void onAnswer(Hunt answer, {required Hunt? before}) {
    final notice = answer.notice;
    if (notice != null) onNotice?.call(notice);

    final station = answer.play?.station;
    final last = before?.play?.station;
    if (last != null &&
        last.id == station?.id &&
        last.needsLocation &&
        !station!.needsLocation) {
      onArrival?.call(station.name);
    } else if (last != null &&
        last.id == station?.id &&
        !last.isUnlocked &&
        station!.isUnlocked) {
      onOpened?.call();
    }

    final question = answer.play?.question?.id;
    if (answer.celebration case final celebration?) {
      _celebration = celebration;
      _isWrong = false;
    } else if (question != before?.play?.question?.id) {
      // A teammate was faster.
      _isWrong = false;
      if (_celebration?.kind == CelebrationKind.answer) _celebration = null;
    } else if (answer.isWrong) {
      _isWrong = true;
      _celebration = null;
    }
  }

  void goOn() {
    _celebration = null;
    notifyListeners();
  }

  Future<void> join(String code) => send('join', {'code': code});

  Future<void> create(String name) => send('join', {'name': name});

  Future<void> leave() => send('leave', const {});

  Future<void> scan(String code) => send('scan', {'code': code});

  Future<void> reply(HuntQuestion question, String answer) =>
      send('questions/${question.id}/answer', {'answer': answer});

  Future<void> askForHint(HuntQuestion question, HuntHint hint) =>
      send('questions/${question.id}/hint', {'number': hint.number});

  Future<void> sendPhoto(
    HuntQuestion question,
    Uint8List photo, {
    required String filename,
  }) => take(
    () => api.upload(
      '${path}questions/${question.id}/photo/',
      'photo',
      photo,
      filename: filename,
    ),
  );
}

/// `navigate` to a market, `waiting` for the other team there, then a `change`
/// of partners before each `round`. After the last round there the group may
/// `leave` for the next market. `finale` is the last riddle. `blocked`: the coach
/// has to sort something out. `change` and `leave` last until someone taps.
enum WalkPhase {
  blocked,
  navigate,
  waiting,
  change,
  round,
  leave,
  finale,
  finished,
}

class WalkTask {
  WalkTask.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      cards = [for (final card in json['cards'] as List) card as String];

  final String title;
  final String text;
  final List<String> cards;
}

/// Where the group is in the walk with changing partners.
class Walk {
  Walk.fromJson(Json json)
    : phase = WalkPhase.values.byName(json['phase'] as String),
      secondsLeft = json['secondsLeft'] as int,
      station = json['station'] as int?,
      stationId = json['stationId'] as int?,
      stationName = json['stationName'] as String?,
      hint = json['hint'] as String?,
      seat = json['seat'] as String?,
      partner = maybe(
        json['partner'],
        (partner) =>
            (seat: partner['seat'] as String, name: partner['name'] as String),
      ),
      isSolo = json['isSolo'] as bool,
      round = json['round'] as int?,
      rounds = json['rounds'] as int?,
      arrivedTeams = json['arrivedTeams'] as int,
      task = maybe(json['task'], WalkTask.fromJson),
      teamsMeet = json['teamsMeet'] as bool,
      clue = json['clue'] as String?,
      isWrong = json['isWrong'] as bool,
      isSolved = json['isSolved'] as bool;

  /// How many markets there are.
  static const stations = 4;

  final WalkPhase phase;
  final int secondsLeft;
  final int? station;
  final int? stationId;
  final String? stationName;
  final String? hint;

  /// The member's letter, by which partners find each other.
  final String? seat;
  final ({String seat, String name})? partner;

  /// With seven players someone has a round alone.
  final bool isSolo;
  final int? round;
  final int? rounds;
  final int arrivedTeams;
  final WalkTask? task;

  /// From this change on both teams stay together.
  final bool teamsMeet;
  final String? clue;
  final bool isWrong;
  final bool isSolved;
}

class LiveWalk extends LiveAnswer<Walk> {
  LiveWalk(CrushApi api, int eventId)
    : super(
        api,
        '/api/app/v1/events/$eventId/cache/',
        every: const Duration(seconds: 4),
      );

  /// Something new has begun after this one. Players look at each other, not at
  /// the phone.
  ValueChanged<Walk>? onPhase;

  bool get isWrong => _isWrong;
  bool _isWrong = false;

  @override
  Future<Json> ask() => api.post('${path}walk/');

  @override
  Walk read(Json json) => Walk.fromJson(json);

  @override
  int secondsOf(Walk answer) => answer.secondsLeft;

  @override
  void onAnswer(Walk answer, {required Walk? before}) {
    if (answer.phase != WalkPhase.finale) _isWrong = false;
    if (answer.isWrong) _isWrong = true;
    if (before != null &&
        (before.phase, before.round) != (answer.phase, answer.round)) {
      onPhase?.call(before);
    }
  }

  Future<void> solve(String word) {
    _isWrong = false;
    return send('walk', {'answer': word});
  }

  /// Starts [round] for everyone. When another phone was faster, crush.lu only
  /// answers with how things are.
  Future<void> startRound(int round) => send('walk', {'start_round': round});

  /// Sends everyone on from the market [stationId].
  Future<void> leave(int stationId) =>
      send('walk', {'leave_station': stationId});
}
