import 'dart:async';

import 'package:flutter/widgets.dart';

import 'api.dart';
import 'live.dart';

/// What the phone of a guest shows during the live quiz.
enum QuizStage { waiting, question, review, roundBreak, rotate, finished }

/// The JSON of `quiz` in `crush_lu/api_member_app_evening.py`.
class QuizInfo {
  QuizInfo.fromJson(Json json)
    : title = json['title'] as String,
      status = json['status'] as String,
      hasTables = json['tables'] as bool,
      hasScores = json['scoring'] as bool,
      socketPath = json['socketPath'] as String,
      seat = QuizSeat.fromJson(json['seat'] as Json);

  final String title;
  final String status;

  /// Teams at tables, who move after each round.
  final bool hasTables;

  /// False on an evening where each table shares one answer instead.
  final bool hasScores;
  final String socketPath;
  final QuizSeat seat;
}

/// Where the member sits, now and in the next round.
class QuizSeat {
  const QuizSeat({
    this.table,
    this.role = '',
    this.tablemates = const [],
    this.score = 0,
    this.nextTable,
  });

  QuizSeat.fromJson(Json json)
    : this(
        table: json['table_number'] as int?,
        role: json['role'] as String,
        tablemates: listOf(
          json['tablemates'],
          (mate) => (
            name: mate['display_name'] as String,
            role: mate['role'] as String,
          ),
        ),
        score: json['personal_score'] as int,
        nextTable: json['next_table'] as int?,
      );

  final int? table;

  /// "anchor" stays at the table, "rotator" moves on.
  final String role;
  final List<({String name, String role})> tablemates;
  final int score;

  /// Null when it is not known (yet).
  final int? nextTable;
}

/// A picture, a film or music that belongs to a question.
class QuizMedia {
  QuizMedia.fromJson(Json json)
    : kind = json['kind'] as String,
      url = json['url'] as String?,
      isEmbed = json['source'] == 'external',
      description = json['description'] as String? ?? '';

  /// "image", "video", "audio" or "none".
  final String kind;
  final String? url;

  /// The player of another site, such as YouTube, rather than a file.
  final bool isEmbed;
  final String description;
}

class QuizQuestion {
  QuizQuestion.fromJson(Json json, String language)
    : id = json['id'] as int,
      text = _localized(json, 'text', language) as String? ?? '',
      points = json['points'] as int? ?? 0,
      choices = [
        for (final choice
            in _localized(json, 'choices', language) as List? ?? const [])
          (choice as Json)['text'] as String,
      ],
      media = maybe(json['media'], QuizMedia.fromJson);

  final int id;

  /// A hidden word is a run of underscores.
  final String text;
  final int points;
  final List<String> choices;
  final QuizMedia? media;
}

/// The live messages carry every language: `text_de`, or `text` for all.
Object? _localized(Json json, String key, String language) {
  final own = json['${key}_$language'];
  return own == null || (own is List && own.isEmpty) ? json[key] : own;
}

typedef Standing = ({String name, int? table, int score});

/// The live quiz as one guest sees it.
///
/// Follows the host through the website's WebSocket
/// (`QuizConsumer` in `crush_lu/consumers.py`), step by step like the page
/// (`quizLive` in `quiz-live.js`).
class LiveQuiz extends ChangeNotifier {
  LiveQuiz(this._api, this.eventId) {
    _connection = LiveConnection(
      open: () => _api.connect(_info!.socketPath),
      onMessage: _onMessage,
      onChange: notifyListeners,
      onRefused: _askForSeat,
    );
  }

  final CrushApi _api;
  final int eventId;
  late final LiveConnection _connection;

  QuizInfo? _info;
  QuizInfo? get info => _info;

  /// Why there is nothing to show.
  Object? get error => _error;
  Object? _error;

  bool get isConnected => _connection.isConnected;

  QuizStage stage = QuizStage.waiting;
  QuizSeat seat = const QuizSeat();
  bool hasTables = true;
  bool hasScores = true;

  String roundTitle = '';
  bool isBonus = false;

  QuizQuestion? question;
  int questionNumber = 0;
  int questionCount = 0;

  /// The time for this question, and what was left when it arrived.
  Duration time = Duration.zero;
  Duration timeLeft = Duration.zero;

  /// Changes whenever the time starts anew.
  int questionStarts = 0;

  /// How the member's table did on the question before.
  ({bool isRight, int points})? result;

  /// The question with its hidden words: text and word in turns.
  List<String>? revealed;
  final _countedQuestions = <int>{};

  List<Standing> tables = const [];
  List<Standing> players = const [];

  /// Whether the standings are unfolded. The host can ask for it.
  bool showsStandings = false;

  // Without scores: the answer the table shares.
  final draft = TextEditingController();
  String tableAnswer = '';
  bool areAnswersShown = false;

  // Without tables: every guest answers alone.
  int? choice;
  bool hasAnswered = false;
  ({bool isRight, int points, String answer})? ownResult;

  /// The server refused what the member sent last.
  VoidCallback? onRefused;

  int _seatRequests = 0;
  Timer? _seatRetry;
  bool _isClosed = false;

  /// Loads the quiz and follows it until [pause].
  Future<void> open() async {
    if (_info == null) {
      _error = null;
      notifyListeners();
      try {
        final info = await _load();
        if (_isClosed) return;
        _info = info;
        seat = info.seat;
        hasTables = info.hasTables;
        hasScores = info.hasScores;
        if (info.status == 'finished') stage = QuizStage.finished;
      } on Exception catch (error) {
        if (_isClosed) return;
        _error = error;
        notifyListeners();
        return;
      }
      notifyListeners();
    }
    _connection.start();
  }

  /// While the app is not on the screen. Coming back brings the current state.
  void pause() => _connection.stop();

  @override
  void dispose() {
    _isClosed = true;
    _connection.stop();
    _seatRetry?.cancel();
    draft.dispose();
    super.dispose();
  }

  Future<QuizInfo> _load() async =>
      QuizInfo.fromJson(await _api.get('/api/app/v1/events/$eventId/quiz/'));

  /// The seat may have changed, and with it the score and who sits there.
  Future<void> _askForSeat([int retries = 2]) async {
    final number = ++_seatRequests;
    _seatRetry?.cancel();
    try {
      final info = await _load();
      if (_isClosed || number != _seatRequests) return;
      seat = info.seat;
      notifyListeners();
    } on OfflineException {
      if (_isClosed || number != _seatRequests || retries == 0) return;
      _seatRetry = Timer(
        const Duration(seconds: 2),
        () => _askForSeat(retries - 1),
      );
    } on ApiException catch (error) {
      if (_isClosed || error.status != 404) return;
      // Not a guest any more, for example after a check-in by mistake.
      _connection.stop();
      _info = null;
      _error = error;
      notifyListeners();
    }
  }

  void chooseAnswer(int index) {
    if (hasAnswered) return;
    choice = index;
    notifyListeners();
  }

  void sendChoice() {
    final question = this.question;
    final choice = this.choice;
    if (hasAnswered || choice == null || question == null) return;
    hasAnswered = _connection.send({
      'action': 'table_answer',
      'question_id': question.id,
      'answer': question.choices[choice],
    });
    notifyListeners();
  }

  /// Sends the table's shared answer, or a new version of it.
  void sendTableAnswer() {
    final question = this.question;
    final text = draft.text.trim();
    if (question == null || text.isEmpty) return;
    _connection.send({
      'action': 'submit_table_answer',
      'question_id': question.id,
      'text': text,
    });
  }

  void toggleStandings() {
    showsStandings = !showsStandings;
    notifyListeners();
  }

  void _onMessage(Json message) {
    final data = message['data'] as Json;
    switch (message['type']) {
      case 'quiz.state':
        _onState(data);
      case 'quiz.question':
        // Sent again when the host goes on after a pause between two rounds.
        data['round_complete'] == true ? _onRoundOver() : _show(data, data);
      case 'quiz.answer_result':
        ownResult = (
          isRight: data['is_correct'] == true,
          points: data['points_earned'] as int? ?? 0,
          answer: data['correct_answer'] as String? ?? '',
        );
      case 'quiz.table_answer' when data['question_id'] == question?.id:
        final text = data['text'] as String;
        // Keep what the member is still writing.
        final mine = draft.text.trim();
        if (mine.isEmpty || mine == tableAnswer) draft.text = text;
        tableAnswer = text;
      case 'quiz.answers_shown' when data['question_id'] == question?.id:
        areAnswersShown = data['shown'] == true;
      case 'quiz.leaderboard':
        _setStandings(data);
        if (data['spotlight'] == true) showsStandings = true;
      case 'quiz.rotate':
        // The table announced in the break at once; the answer confirms it.
        seat = QuizSeat(
          table: seat.nextTable ?? seat.table,
          role: seat.role,
          score: seat.score,
        );
        _setRound(data, 'round_title');
        stage = QuizStage.rotate;
        _askForSeat();
      case 'quiz.status':
        _onStatus(data);
      case 'quiz.reveal_scores':
        _onScores(data);
      case 'quiz.my_assignment' ||
          'quiz.table_update' ||
          'quiz.table_dissolved' ||
          'quiz.tables_consolidated':
        _askForSeat();
      case 'quiz.error':
        hasAnswered = hasAnswered && ownResult != null;
        onRefused?.call();
      default:
        return;
    }
    notifyListeners();
  }

  /// Where the quiz stands, after every new connection.
  void _onState(Json data) {
    hasTables = data['table_rotation'] as bool? ?? hasTables;
    hasScores = data['scoring'] as bool? ?? hasScores;
    if (data['leaderboard'] case final Json standings) _setStandings(standings);
    if (data['current_round'] case final Json round) _setRound(round, 'title');
    final isActive = data['status'] == 'active';
    if (data['status'] == 'finished') {
      stage = QuizStage.finished;
    } else if (isActive && data['round_complete'] == true) {
      _onRoundOver();
    } else if (data['question'] case final Json question when isActive) {
      final known = this.question?.id == question['id']
          ? (result, revealed)
          : null;
      _show(question, data);
      final scored = data['scored_count'] as int? ?? 0;
      if (hasScores && scored > 0 && scored >= (data['total_tables'] as int)) {
        // Every table has its points: this question is over.
        stage = QuizStage.review;
        if (known != null) {
          result = known.$1;
          revealed = known.$2;
        }
      }
      if (data['my_table_answer'] case final String answer) {
        if (draft.text.trim() == tableAnswer) draft.text = answer;
        tableAnswer = answer;
      }
      areAnswersShown = data['answers_shown'] == true;
    } else if (isActive &&
        listOf(data['rounds'], (r) => r['status']).contains('done')) {
      // Between "change tables" and the first question of the round.
      stage = QuizStage.rotate;
    } else if (data['status'] == 'draft') {
      stage = QuizStage.waiting;
    }
  }

  void _onStatus(Json data) {
    if (data['current_round'] case final Json round) _setRound(round, 'title');
    if (data['leaderboard'] case final Json standings) _setStandings(standings);
    switch (data['status']) {
      case 'finished':
        stage = QuizStage.finished;
      case 'round_complete':
        _onRoundOver();
      case 'draft':
        stage = QuizStage.waiting;
      case 'paused' when stage == QuizStage.finished:
        // The host opened the quiz again.
        stage = QuizStage.waiting;
    }
  }

  void _onRoundOver() {
    stage = QuizStage.roundBreak;
    // Late guests and merged tables can change the next round until it starts.
    _askForSeat();
  }

  void _show(Json question, Json data) {
    final next = QuizQuestion.fromJson(question, _api.language);
    if (next.id != this.question?.id) {
      draft.clear();
      tableAnswer = '';
      areAnswersShown = false;
      choice = null;
      hasAnswered = false;
      ownResult = null;
    }
    this.question = next;
    questionNumber = (data['index'] as int? ?? 0) + 1;
    questionCount = data['total'] as int? ?? 0;
    final seconds = data['time'] as int? ?? 30;
    time = Duration(seconds: seconds);
    timeLeft = Duration(seconds: data['time_remaining'] as int? ?? seconds);
    questionStarts++;
    isBonus = data['is_bonus'] == true;
    result = null;
    revealed = null;
    stage = QuizStage.question;
  }

  /// Every table has its points: how did ours do?
  void _onScores(Json data) {
    final id = data['question_id'] as int;
    if (_countedQuestions.add(id)) {
      for (final row in listOf(data['results'], (row) => row)) {
        if (row['table_number'] != seat.table) continue;
        final points = row['points_awarded'] as int? ?? 0;
        result = (isRight: row['is_correct'] == true, points: points);
        seat = QuizSeat(
          table: seat.table,
          role: seat.role,
          tablemates: seat.tablemates,
          score: seat.score + points,
          nextTable: seat.nextTable,
        );
      }
    }
    revealed = (_localized(data, 'revealed_segments', _api.language) as List?)
        ?.cast<String>();
    stage = QuizStage.review;
  }

  void _setRound(Json data, String titleKey) {
    roundTitle =
        _localized(data, titleKey, _api.language) as String? ?? roundTitle;
    isBonus = data['is_bonus'] == true;
  }

  void _setStandings(Json data) {
    tables = listOf(
      data['tables'],
      (row) => (
        name: '',
        table: row['table_number'] as int,
        score: row['total_score'] as int,
      ),
    );
    players = listOf(
      data['individuals'],
      (row) => (
        name: row['display_name'] as String,
        table: null,
        score: row['total_score'] as int,
      ),
    );
  }
}
