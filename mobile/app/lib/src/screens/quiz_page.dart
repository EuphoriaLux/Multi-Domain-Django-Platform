import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../quiz.dart';
import '../quiz_media.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'event_page.dart';

/// The live quiz, or the live evening of the Single Parents Night: what the
/// host is showing, the member's table and the standings. Dark in any case,
/// like the website's page and the screen in the room.
class QuizPage extends StatefulWidget {
  const QuizPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<QuizPage> createState() => _QuizPageState();
}

class _QuizPageState extends State<QuizPage> {
  late final _quiz = LiveQuiz(context.session.api, widget.eventId)
    ..onRefused = _onRefused;
  late final _lifecycle = AppLifecycleListener(
    onHide: _quiz.pause,
    onShow: _quiz.open,
  );

  @override
  void initState() {
    super.initState();
    _lifecycle;
    _quiz.open();
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _quiz.dispose();
    super.dispose();
  }

  void _onRefused() => showMessage(context, context.l10n.quizNotSent);

  @override
  Widget build(BuildContext context) => Theme(
    data: crushTheme(Brightness.dark),
    child: ListenableBuilder(
      listenable: _quiz,
      builder: (context, _) => CrushScaffold(
        title: _quiz.hasScores
            ? context.l10n.liveQuiz
            : context.l10n.liveEvening,
        body: _Stage(
          child: Column(
            children: [
              if (_quiz.info != null && !_quiz.isConnected)
                const _Reconnecting(),
              Expanded(child: _content(context)),
            ],
          ),
        ),
      ),
    ),
  );

  Widget _content(BuildContext context) {
    final l10n = context.l10n;
    final info = _quiz.info;
    final error = _quiz.error;
    if (error is ApiException && error.status == 404) {
      return Notice(title: l10n.quizNotOpen, text: l10n.quizNotOpenText);
    }
    if (error != null) return ErrorNotice(error, onRetry: _quiz.open);
    if (info == null) return const Center(child: CircularProgressIndicator());
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 20, 16, 32),
      children: [
        Text(info.title, style: context.headline(26)),
        if (_quiz.roundTitle.isNotEmpty) ...[
          const SizedBox(height: 4),
          Text(
            _quiz.roundTitle,
            style: TextStyle(color: context.crush.muted, fontSize: 15),
          ),
        ],
        if (_quiz.hasTables && _quiz.seat.table != null) ...[
          const SizedBox(height: 16),
          _Seat(_quiz),
        ],
        const SizedBox(height: 16),
        ...switch (_quiz.stage) {
          QuizStage.waiting => [_waiting(context)],
          QuizStage.question => _question(context),
          QuizStage.review => _review(context),
          QuizStage.roundBreak => [_roundBreak(context)],
          QuizStage.rotate => [_rotate(context)],
          QuizStage.finished => _finished(context),
        },
        if (_quiz.hasScores &&
            _quiz.tables.isNotEmpty &&
            _quiz.stage != QuizStage.question &&
            _quiz.stage != QuizStage.finished) ...[
          const SizedBox(height: 16),
          _Foldable(
            isOpen: _quiz.showsStandings,
            onTap: _quiz.toggleStandings,
            header: Text(
              l10n.quizStandings,
              style: const TextStyle(fontWeight: FontWeight.w600),
            ),
            child: _Standings(_quiz),
          ),
        ],
      ],
    );
  }

  Widget _waiting(BuildContext context) {
    final l10n = context.l10n;
    return _Moment(
      ghost: 'waiting',
      kicker: l10n.quizGetReady,
      title: _quiz.hasScores ? l10n.quizWaiting : l10n.eveningWaiting,
      text: _quiz.hasScores ? l10n.quizWaitingText : l10n.eveningWaitingText,
    );
  }

  Widget _roundBreak(BuildContext context) {
    final l10n = context.l10n;
    final next = _quiz.seat.nextTable;
    final moves = next != null && next != _quiz.seat.table;
    return _Moment(
      ghost: 'waiting',
      kicker: _quiz.roundTitle,
      title: _quiz.hasScores ? l10n.quizRoundOver : l10n.eveningThemeOver,
      message: switch (next) {
        null => l10n.quizNextSoon,
        _ when moves => l10n.quizNextMove(next),
        _ => l10n.quizNextStay,
      },
      text: moves ? l10n.quizWaitForSignal : null,
    );
  }

  Widget _rotate(BuildContext context) {
    final l10n = context.l10n;
    final table = _quiz.seat.table;
    return _Moment(
      ghost: 'moving',
      kicker: l10n.quizNextRound,
      title: l10n.quizRotate,
      message: _quiz.seat.role == 'anchor'
          ? l10n.quizStay
          : table == null
          ? l10n.quizMoveOn
          : l10n.quizMove(table),
    );
  }

  List<Widget> _question(BuildContext context) {
    final question = _quiz.question!;
    final media = question.media;
    return [
      if (_quiz.hasScores) ...[
        _Timer(_quiz, key: ValueKey(_quiz.questionStarts)),
        const SizedBox(height: 16),
      ],
      _QuestionCard(_quiz),
      if (media != null && media.kind != 'none') ...[
        const SizedBox(height: 12),
        // The same player while the question stays the same.
        QuizMediaView(media, key: ValueKey('media ${question.id}')),
      ],
      for (final (index, text) in question.choices.indexed) ...[
        const SizedBox(height: 10),
        _Choice(_quiz, index, text),
      ],
      if (!_quiz.hasTables && question.choices.isNotEmpty) ...[
        const SizedBox(height: 16),
        _OwnAnswer(_quiz),
      ],
      if (!_quiz.hasScores && _quiz.seat.table != null) ...[
        const SizedBox(height: 16),
        _TableAnswer(_quiz),
      ],
    ];
  }

  List<Widget> _review(BuildContext context) => [
    _QuestionCard(_quiz, isOver: true),
    if (_quiz.result case final result?) ...[
      const SizedBox(height: 12),
      _Result(
        isRight: result.isRight,
        title: result.isRight
            ? context.l10n.quizPointsWon(result.points)
            : context.l10n.quizIncorrect,
      ),
    ],
    const SizedBox(height: 16),
    Text(
      context.l10n.quizWaitingNext,
      textAlign: TextAlign.center,
      style: TextStyle(color: context.crush.muted),
    ),
  ];

  List<Widget> _finished(BuildContext context) {
    final l10n = context.l10n;
    return [
      _Moment(
        ghost: 'party',
        kicker: _quiz.hasScores ? l10n.quizResults : l10n.eveningOver,
        title: _quiz.hasScores ? l10n.quizFinished : l10n.eveningThanks,
        text: _quiz.hasScores ? l10n.quizThanks : l10n.eveningThanksText,
        message: _quiz.hasScores && _quiz.seat.score > 0
            ? '${l10n.quizYourScore}: ${l10n.quizPoints(_quiz.seat.score)}'
            : null,
      ),
      if (_quiz.hasScores && _quiz.tables.isNotEmpty) ...[
        const SizedBox(height: 16),
        _Panel(child: _Standings(_quiz)),
      ],
      const SizedBox(height: 20),
      OutlinedButton(
        onPressed: () => Navigator.of(context).pushReplacement(
          MaterialPageRoute<void>(builder: (_) => EventPage(widget.eventId)),
        ),
        child: Text(l10n.backToEvent),
      ),
    ];
  }
}

/// The stage of the website's quiz (`quiz-experience.css`).
class _Stage extends StatelessWidget {
  const _Stage({required this.child});

  static const _night = Color(0xFF030712);

  final Widget child;

  @override
  Widget build(BuildContext context) => DecoratedBox(
    decoration: BoxDecoration(
      gradient: LinearGradient(
        begin: Alignment.topLeft,
        end: Alignment.bottomRight,
        colors: [_night, context.crush.canvas, _night],
      ),
    ),
    child: DecoratedBox(
      decoration: const BoxDecoration(
        gradient: RadialGradient(
          center: Alignment(-0.8, -0.9),
          radius: 1.3,
          colors: [Color(0x4D9B59B6), Color(0x009B59B6)],
        ),
      ),
      child: DecoratedBox(
        decoration: const BoxDecoration(
          gradient: RadialGradient(
            center: Alignment(0.9, -0.6),
            radius: 1.1,
            colors: [Color(0x33FF6B9D), Color(0x00FF6B9D)],
          ),
        ),
        child: SizedBox.expand(child: child),
      ),
    ),
  );
}

/// The screen below shows the last thing the phone heard.
class _Reconnecting extends StatelessWidget {
  const _Reconnecting();

  @override
  Widget build(BuildContext context) => Semantics(
    container: true,
    liveRegion: true,
    child: Container(
      width: double.infinity,
      color: context.crush.warning.withValues(alpha: 0.15),
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
      child: Text(
        context.l10n.quizReconnecting,
        textAlign: TextAlign.center,
        style: TextStyle(color: context.crush.warning),
      ),
    ),
  );
}

class _Panel extends StatelessWidget {
  const _Panel({required this.child, this.padding = const EdgeInsets.all(18)});

  final Widget child;
  final EdgeInsets padding;

  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: padding,
    decoration: BoxDecoration(
      color: context.crush.card.withValues(alpha: 0.88),
      borderRadius: BorderRadius.circular(20),
      border: Border.all(color: Colors.white.withValues(alpha: 0.1)),
    ),
    child: child,
  );
}

/// A panel that unfolds.
class _Foldable extends StatelessWidget {
  const _Foldable({
    required this.isOpen,
    required this.onTap,
    required this.header,
    required this.child,
  });

  final bool isOpen;
  final VoidCallback onTap;
  final Widget header;
  final Widget child;

  @override
  Widget build(BuildContext context) => _Panel(
    padding: EdgeInsets.zero,
    child: Column(
      children: [
        Semantics(
          button: true,
          expanded: isOpen,
          child: InkWell(
            borderRadius: BorderRadius.circular(20),
            onTap: onTap,
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Row(
                spacing: 12,
                children: [
                  Expanded(child: header),
                  Icon(
                    isOpen ? Icons.expand_less : Icons.expand_more,
                    color: context.crush.muted,
                  ),
                ],
              ),
            ),
          ),
        ),
        if (isOpen)
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
            child: child,
          ),
      ],
    ),
  );
}

/// The member's table and score. Unfolds to who else sits there.
class _Seat extends StatefulWidget {
  const _Seat(this.quiz);

  final LiveQuiz quiz;

  @override
  State<_Seat> createState() => _SeatState();
}

class _SeatState extends State<_Seat> {
  bool _isOpen = false;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final seat = widget.quiz.seat;
    return _Foldable(
      isOpen: _isOpen,
      onTap: () => setState(() => _isOpen = !_isOpen),
      header: Wrap(
        alignment: WrapAlignment.spaceBetween,
        crossAxisAlignment: WrapCrossAlignment.center,
        spacing: 12,
        runSpacing: 8,
        children: [
          Wrap(
            crossAxisAlignment: WrapCrossAlignment.center,
            spacing: 10,
            runSpacing: 6,
            children: [
              Text(
                l10n.table(seat.table!),
                style: TextStyle(
                  fontSize: 18,
                  fontWeight: FontWeight.w800,
                  color: context.crush.accent,
                ),
              ),
              if (_Role.isKnown(seat.role)) _Role(seat.role),
            ],
          ),
          if (widget.quiz.hasScores)
            Semantics(
              label: l10n.quizYourScore,
              child: Text(
                l10n.quizPoints(seat.score),
                style: const TextStyle(
                  fontSize: 17,
                  fontWeight: FontWeight.w800,
                  color: _pink,
                ),
              ),
            ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 10,
        children: [
          if (seat.role == 'anchor')
            Text(l10n.quizAnchorText)
          else if (seat.role == 'rotator')
            Text(l10n.quizRotatorText),
          if (seat.tablemates.isNotEmpty)
            Text(
              l10n.quizTablemates,
              style: TextStyle(fontSize: 13, color: context.crush.muted),
            ),
          for (final mate in seat.tablemates)
            Row(
              spacing: 12,
              children: [
                Expanded(child: Text(mate.name)),
                if (_Role.isKnown(mate.role)) _Role(mate.role),
              ],
            ),
        ],
      ),
    );
  }
}

const _pink = Color(0xFFFF6B9D);

class _Role extends StatelessWidget {
  const _Role(this.role);

  final String role;

  static bool isKnown(String role) => role == 'anchor' || role == 'rotator';

  @override
  Widget build(BuildContext context) => role == 'anchor'
      ? Pill(
          context.l10n.quizAnchor,
          icon: Icons.push_pin,
          color: const Color(0xFF93C5FD),
        )
      : Pill(
          context.l10n.quizRotator,
          icon: Icons.sync,
          color: const Color(0xFFFCD34D),
        );
}

/// A ghost and what happens now, between the questions.
class _Moment extends StatelessWidget {
  const _Moment({
    required this.ghost,
    required this.kicker,
    required this.title,
    this.message,
    this.text,
  });

  final String ghost;
  final String kicker;
  final String title;
  final String? message;
  final String? text;

  @override
  Widget build(BuildContext context) => _Panel(
    padding: const EdgeInsets.fromLTRB(20, 24, 20, 28),
    child: Semantics(
      container: true,
      liveRegion: true,
      child: Column(
        spacing: 10,
        children: [
          Image.asset(
            'assets/ghost_$ghost.png',
            height: 132,
            excludeFromSemantics: true,
          ),
          if (kicker.isNotEmpty) _Kicker(kicker),
          Text(title, textAlign: TextAlign.center, style: context.headline(26)),
          if (message != null)
            Text(
              message!,
              textAlign: TextAlign.center,
              style: const TextStyle(
                fontSize: 20,
                fontWeight: FontWeight.w700,
                color: _pink,
              ),
            ),
          if (text != null)
            Text(
              text!,
              textAlign: TextAlign.center,
              style: TextStyle(color: context.crush.muted, height: 1.4),
            ),
        ],
      ),
    ),
  );
}

class _Kicker extends StatelessWidget {
  const _Kicker(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Text(
    text.toUpperCase(),
    semanticsLabel: text,
    textAlign: TextAlign.center,
    style: TextStyle(
      fontSize: 12,
      fontWeight: FontWeight.w700,
      letterSpacing: 1.4,
      color: context.crush.muted,
    ),
  );
}

/// Which question it is and how much time is left.
class _Timer extends StatefulWidget {
  const _Timer(this.quiz, {super.key});

  final LiveQuiz quiz;

  @override
  State<_Timer> createState() => _TimerState();
}

class _TimerState extends State<_Timer> with SingleTickerProviderStateMixin {
  late final _left = AnimationController(
    vsync: this,
    duration: widget.quiz.time,
    value: widget.quiz.time == Duration.zero
        ? 0
        : widget.quiz.timeLeft.inMilliseconds / widget.quiz.time.inMilliseconds,
    // It is a clock: no faster where animations are switched off.
    animationBehavior: AnimationBehavior.preserve,
  )..reverse();

  @override
  void dispose() {
    _left.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final quiz = widget.quiz;
    final muted = TextStyle(color: context.crush.muted);
    return AnimatedBuilder(
      animation: _left,
      builder: (context, _) => Column(
        spacing: 8,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                '${quiz.questionNumber} / ${quiz.questionCount}',
                style: muted,
              ),
              Text(
                '${(_left.value * quiz.time.inSeconds).ceil()} s',
                style: const TextStyle(
                  fontWeight: FontWeight.w700,
                  fontFeatures: [FontFeature.tabularFigures()],
                ),
              ),
            ],
          ),
          ExcludeSemantics(
            child: Container(
              height: 7,
              alignment: Alignment.centerLeft,
              decoration: ShapeDecoration(
                shape: const StadiumBorder(),
                color: Colors.white.withValues(alpha: 0.09),
              ),
              child: FractionallySizedBox(
                widthFactor: _left.value,
                child: const DecoratedBox(
                  decoration: ShapeDecoration(
                    shape: StadiumBorder(),
                    gradient: LinearGradient(
                      colors: [Color(0xFF9B59B6), _pink],
                    ),
                  ),
                  child: SizedBox.expand(),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _QuestionCard extends StatelessWidget {
  const _QuestionCard(this.quiz, {this.isOver = false});

  final LiveQuiz quiz;
  final bool isOver;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final question = quiz.question;
    if (question == null) return const SizedBox.shrink();
    return _Panel(
      child: Semantics(
        container: true,
        liveRegion: true,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 12,
          children: [
            if (isOver || quiz.hasScores)
              Wrap(
                spacing: 12,
                runSpacing: 6,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  if (isOver) _Kicker(l10n.quizQuestionOver),
                  if (quiz.hasScores) Pill(l10n.quizPoints(question.points)),
                  if (quiz.hasScores && quiz.isBonus)
                    Pill(l10n.quizBonus, color: _pink, filled: true),
                ],
              ),
            _QuestionText(question.text, quiz.revealed),
          ],
        ),
      ),
    );
  }
}

/// The question, with a gap for the word to guess or, afterwards, the word.
class _QuestionText extends StatelessWidget {
  const _QuestionText(this.text, this.revealed);

  final String text;
  final List<String>? revealed;

  static final _gap = RegExp('_{3,}');

  @override
  Widget build(BuildContext context) {
    final words = revealed;
    final isRevealed = words != null && words.length > 1;
    // Text and gap in turns.
    final parts = isRevealed
        ? words
        : text.split(_gap).expand((part) => [part, '']).toList();
    if (!isRevealed) parts.removeLast();
    return Text.rich(
      TextSpan(
        children: [
          for (final (index, part) in parts.indexed)
            if (index.isEven)
              TextSpan(text: part)
            else if (isRevealed)
              TextSpan(
                text: part,
                style: TextStyle(
                  color: _pink,
                  backgroundColor: _pink.withValues(alpha: 0.18),
                ),
              )
            else
              WidgetSpan(
                alignment: PlaceholderAlignment.baseline,
                baseline: TextBaseline.alphabetic,
                child: Semantics(
                  label: context.l10n.quizGap,
                  child: Container(
                    width: 84,
                    height: 3,
                    margin: const EdgeInsets.symmetric(horizontal: 4),
                    decoration: const ShapeDecoration(
                      shape: StadiumBorder(),
                      color: _pink,
                    ),
                  ),
                ),
              ),
        ],
      ),
      style: const TextStyle(
        fontSize: 22,
        fontWeight: FontWeight.w700,
        height: 1.3,
      ),
    );
  }
}

/// One of the answers. Only to read where the table answers aloud.
class _Choice extends StatelessWidget {
  const _Choice(this.quiz, this.index, this.text);

  final LiveQuiz quiz;
  final int index;
  final String text;

  static const _colors = [
    Color(0xFFC084FC),
    _pink,
    Color(0xFF2DD4BF),
    Color(0xFFFBBF24),
  ];

  @override
  Widget build(BuildContext context) {
    final isChosen = quiz.choice == index;
    final color = switch (quiz.ownResult) {
      final result? when isChosen =>
        result.isRight ? context.crush.success : context.crush.danger,
      _ => _colors[index % _colors.length],
    };
    final shape = RoundedRectangleBorder(
      borderRadius: BorderRadius.circular(14),
      side: BorderSide(
        color: color.withValues(alpha: isChosen ? 1 : 0.35),
        width: isChosen ? 2 : 1,
      ),
    );
    final tile = Material(
      color: Color.alphaBlend(
        color.withValues(alpha: isChosen ? 0.2 : 0),
        context.crush.card.withValues(alpha: 0.84),
      ),
      shape: shape,
      child: InkWell(
        customBorder: shape,
        onTap: quiz.hasTables || quiz.hasAnswered
            ? null
            : () => quiz.chooseAnswer(index),
        child: Padding(
          padding: const EdgeInsets.all(10),
          child: Row(
            spacing: 14,
            children: [
              SizedBox.square(
                dimension: 38,
                child: DecoratedBox(
                  decoration: BoxDecoration(
                    color: color.withValues(alpha: 0.19),
                    borderRadius: BorderRadius.circular(11),
                  ),
                  child: MediaQuery.withNoTextScaling(
                    child: Center(
                      child: Text(
                        String.fromCharCode(65 + index),
                        style: TextStyle(
                          fontWeight: FontWeight.w900,
                          color: color,
                        ),
                      ),
                    ),
                  ),
                ),
              ),
              Expanded(
                child: Text(
                  text,
                  style: const TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
    return quiz.hasTables ? tile : Semantics(selected: isChosen, child: tile);
  }
}

class _Result extends StatelessWidget {
  const _Result({required this.isRight, required this.title, this.text = ''});

  final bool isRight;
  final String title;
  final String text;

  @override
  Widget build(BuildContext context) {
    final color = isRight ? context.crush.success : context.crush.danger;
    return Semantics(
      container: true,
      liveRegion: true,
      child: Container(
        width: double.infinity,
        padding: const EdgeInsets.all(18),
        decoration: BoxDecoration(
          color: color.withValues(alpha: 0.16),
          borderRadius: BorderRadius.circular(16),
        ),
        child: Column(
          spacing: 4,
          children: [
            Text(
              title,
              textAlign: TextAlign.center,
              style: TextStyle(
                fontSize: 22,
                fontWeight: FontWeight.w800,
                color: color,
              ),
            ),
            if (text.isNotEmpty) Text(text, textAlign: TextAlign.center),
          ],
        ),
      ),
    );
  }
}

/// Without tables every guest answers on the phone.
class _OwnAnswer extends StatelessWidget {
  const _OwnAnswer(this.quiz);

  final LiveQuiz quiz;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final result = quiz.ownResult;
    if (result != null) {
      return _Result(
        isRight: result.isRight,
        title: result.isRight ? l10n.quizCorrect : l10n.quizWrong,
        text: result.isRight
            ? l10n.quizPointsWon(result.points)
            : l10n.quizRightAnswer(result.answer),
      );
    }
    return FilledButton(
      onPressed: quiz.choice == null || quiz.hasAnswered || !quiz.isConnected
          ? null
          : quiz.sendChoice,
      child: Text(l10n.quizSubmit),
    );
  }
}

/// On an evening without scores the table agrees on one answer, and one phone
/// sends it.
class _TableAnswer extends StatelessWidget {
  const _TableAnswer(this.quiz);

  final LiveQuiz quiz;

  void _send(BuildContext context) {
    FocusScope.of(context).unfocus();
    quiz.sendTableAnswer();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final sent = quiz.tableAnswer;
    return _Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: 12,
        children: [
          Text(
            l10n.eveningTableAnswer,
            style: const TextStyle(fontWeight: FontWeight.w700),
          ),
          TextField(
            controller: quiz.draft,
            minLines: 3,
            maxLines: 5,
            // What the server keeps (TableAnswer.MAX_LENGTH).
            maxLength: 280,
            textCapitalization: TextCapitalization.sentences,
            decoration: InputDecoration(
              hintText: l10n.eveningTableAnswerHint,
              border: OutlineInputBorder(
                borderRadius: BorderRadius.circular(14),
              ),
            ),
          ),
          Text(
            l10n.eveningTableAnswerText,
            style: TextStyle(fontSize: 13, color: context.crush.muted),
          ),
          ValueListenableBuilder(
            valueListenable: quiz.draft,
            builder: (context, draft, _) {
              final text = draft.text.trim();
              return FilledButton(
                onPressed: !quiz.isConnected || text.isEmpty || text == sent
                    ? null
                    : () => _send(context),
                child: Text(
                  sent.isEmpty
                      ? l10n.eveningSendAnswer
                      : l10n.eveningChangeAnswer,
                ),
              );
            },
          ),
          if (sent.isNotEmpty)
            Semantics(
              container: true,
              liveRegion: true,
              child: Container(
                padding: const EdgeInsets.all(14),
                decoration: BoxDecoration(
                  color: context.crush.success.withValues(alpha: 0.14),
                  borderRadius: BorderRadius.circular(14),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  spacing: 4,
                  children: [
                    Text(
                      l10n.eveningAnswerSent,
                      style: TextStyle(
                        fontWeight: FontWeight.w700,
                        color: context.crush.success,
                      ),
                    ),
                    Text(sent),
                  ],
                ),
              ),
            ),
          if (quiz.areAnswersShown)
            Text(
              l10n.eveningAnswersShown,
              textAlign: TextAlign.center,
              style: const TextStyle(fontWeight: FontWeight.w700, color: _pink),
            ),
        ],
      ),
    );
  }
}

class _Standings extends StatelessWidget {
  const _Standings(this.quiz);

  final LiveQuiz quiz;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 10,
      children: [
        for (final (index, row) in quiz.tables.indexed)
          _row(
            context,
            rank: index + 1,
            name: l10n.table(row.table!),
            score: row.score,
            isOwn: row.table == quiz.seat.table,
          ),
        if (quiz.players.isNotEmpty) ...[
          const SizedBox(height: 4),
          Center(child: _Kicker(l10n.quizTopPlayers)),
          for (final row in quiz.players)
            _row(context, name: row.name, score: row.score),
        ],
      ],
    );
  }

  Widget _row(
    BuildContext context, {
    int? rank,
    required String name,
    required int score,
    bool isOwn = false,
  }) => Wrap(
    alignment: WrapAlignment.spaceBetween,
    spacing: 12,
    children: [
      Text.rich(
        TextSpan(
          children: [
            if (rank != null)
              TextSpan(
                text: '#$rank  ',
                style: TextStyle(
                  fontWeight: FontWeight.w800,
                  color: context.crush.accent,
                ),
              ),
            TextSpan(
              text: name,
              style: TextStyle(
                fontWeight: isOwn ? FontWeight.w800 : FontWeight.w400,
              ),
            ),
          ],
        ),
      ),
      Text(
        context.l10n.quizPoints(score),
        style: const TextStyle(fontWeight: FontWeight.w700, color: _pink),
      ),
    ],
  );
}
