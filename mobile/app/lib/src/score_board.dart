import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'api.dart' show Json;
import 'screen_models.dart';
import 'theme.dart';

/// Right or wrong for each table of a quiz: `scoreTable` in `quiz-live.js`.
///
/// Several hosts may score at once. [messages] are those of the quiz's WebSocket,
/// which also tell that another host has tapped the last table.
class ScoreBoard extends StatefulWidget {
  const ScoreBoard(
    this.board, {
    super.key,
    required this.messages,
    required this.onSend,
  });

  final ScoresBlock board;
  final Stream<Json> messages;

  /// Answers whether it has arrived.
  final Future<bool> Function(Json answers) onSend;

  @override
  State<ScoreBoard> createState() => _ScoreBoardState();
}

class _ScoreBoardState extends State<ScoreBoard> {
  /// What this host has tapped, for the question that is asked now.
  final _choices = <int, bool>{};

  /// The last table waits a moment before everybody sees the result.
  _Hold? _hold;
  Timer? _tick;
  late final StreamSubscription<Json> _messages;

  @override
  void initState() {
    super.initState();
    _messages = widget.messages.listen(_onMessage);
  }

  @override
  void didUpdateWidget(ScoreBoard oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.board.questionId != oldWidget.board.questionId) {
      _choices.clear();
      _drop();
    }
    // Another host was faster.
    if (_hold case final hold? when _table(hold.table)?.isScored ?? true) {
      _drop();
    }
  }

  @override
  void dispose() {
    _messages.cancel();
    _tick?.cancel();
    super.dispose();
  }

  ScoredTable? _table(int id) =>
      widget.board.tables.where((table) => table.id == id).firstOrNull;

  bool _isOpen(ScoredTable table) =>
      !table.isScored && !_choices.containsKey(table.id);

  void _tap(ScoredTable table, bool isCorrect) {
    if (table.id == _hold?.table || _choices[table.id] == isCorrect) return;
    final isLast =
        _isOpen(table) && widget.board.tables.where(_isOpen).length == 1;
    if (!isLast) {
      unawaited(_score(table.id, isCorrect));
      return;
    }
    // While another table is held, this one is not the last.
    if (_hold != null) return;
    _start(_Hold(table.id, isCorrect));
    _tell('hold_score', _hold!);
  }

  Future<void> _score(int table, bool isCorrect) async {
    final before = _choices[table];
    setState(() => _choices[table] = isCorrect);
    final hasArrived = await widget.onSend({
      'table_id': table,
      'is_correct': isCorrect,
    });
    if (hasArrived || !mounted) return;
    setState(() {
      if (before == null) {
        _choices.remove(table);
      } else {
        _choices[table] = before;
      }
    });
  }

  void _start(_Hold hold) {
    setState(() => _hold = hold);
    _tick = Timer.periodic(const Duration(seconds: 1), (_) {
      setState(() => hold.seconds--);
      if (hold.isRemote) {
        // The score comes from the other host. Without one the table is free.
        if (hold.seconds <= -3) setState(_drop);
      } else if (hold.seconds <= 0) {
        _drop();
        unawaited(_score(hold.table, hold.isCorrect));
      }
    });
  }

  void _drop() {
    _tick?.cancel();
    _hold = null;
  }

  void _undo() {
    _tell('cancel_hold', _hold!);
    setState(_drop);
  }

  void _tell(String action, _Hold hold) => unawaited(
    widget.onSend({
      'action': action,
      'table_id': hold.table,
      'is_correct': hold.isCorrect,
      'seconds': hold.seconds,
    }),
  );

  void _onMessage(Json message) {
    if (message['type'] != 'quiz.score_hold') return;
    final data = message['data'] as Json;
    if (data['question_id'] != widget.board.questionId) return;
    final id = data['table_id'] as int;
    if (data['active'] != true) {
      if (_hold?.table == id) setState(_drop);
      return;
    }
    final table = _table(id);
    // An own one comes back too.
    if (_hold != null || table == null || !_isOpen(table)) return;
    _start(
      _Hold(
        id,
        data['is_correct'] as bool,
        seconds: data['seconds'] as int,
        isRemote: true,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final board = widget.board;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 12,
          children: [
            Text(board.title, style: context.headline(20)),
            Text(board.text, style: TextStyle(color: context.crush.muted)),
            if (_hold case final hold?)
              Container(
                padding: const EdgeInsets.fromLTRB(16, 8, 8, 8),
                decoration: BoxDecoration(
                  color: context.crush.warning.withValues(alpha: 0.15),
                  borderRadius: BorderRadius.circular(12),
                ),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        board.held.replaceFirst(
                          '{n}',
                          '${hold.seconds < 0 ? 0 : hold.seconds}',
                        ),
                        style: const TextStyle(fontWeight: FontWeight.w600),
                      ),
                    ),
                    FilledButton(onPressed: _undo, child: Text(board.undo)),
                  ],
                ),
              ),
            for (final table in board.tables) _row(table),
          ],
        ),
      ),
    );
  }

  Widget _row(ScoredTable table) {
    final hold = _hold?.table == table.id ? _hold : null;
    final chosen = table.isCorrect ?? hold?.isCorrect ?? _choices[table.id];
    return Row(
      spacing: 10,
      children: [
        SizedBox(
          width: 44,
          child: Text(
            table.title,
            style: const TextStyle(fontWeight: FontWeight.w700),
          ),
        ),
        for (final isCorrect in const [true, false])
          Expanded(
            child: _Mark(
              isCorrect: isCorrect,
              label: isCorrect ? table.yes : table.no,
              isChosen: chosen == isCorrect,
              // Scored, but by whom and how is not known here.
              isFaint: chosen == null && table.isScored,
              onTap: table.isCorrect != null || hold != null
                  ? null
                  : () => _tap(table, isCorrect),
            ),
          ),
      ],
    );
  }
}

class _Hold {
  _Hold(this.table, this.isCorrect, {this.seconds = 3, this.isRemote = false});

  final int table;
  final bool isCorrect;

  /// Another host holds it, and will send the score.
  final bool isRemote;
  int seconds;
}

class _Mark extends StatelessWidget {
  const _Mark({
    required this.isCorrect,
    required this.label,
    required this.isChosen,
    required this.isFaint,
    required this.onTap,
  });

  final bool isCorrect;
  final String label;
  final bool isChosen;
  final bool isFaint;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.crush;
    final color = isCorrect ? colors.success : colors.danger;
    return Semantics(
      button: true,
      selected: isChosen,
      label: label,
      excludeSemantics: true,
      onTap: onTap,
      child: Opacity(
        opacity: isFaint ? 0.5 : 1,
        child: Material(
          color: isChosen ? color : color.withValues(alpha: 0.12),
          borderRadius: BorderRadius.circular(12),
          child: InkWell(
            onTap: onTap,
            borderRadius: BorderRadius.circular(12),
            child: SizedBox(
              height: 52,
              child: Icon(
                isCorrect ? Icons.check : Icons.close,
                color: isChosen ? Theme.of(context).colorScheme.surface : color,
              ),
            ),
          ),
        ),
      ),
    );
  }
}
