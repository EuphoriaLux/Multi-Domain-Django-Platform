import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../connect_models.dart';
import '../connect_widgets.dart';
import '../safety.dart';
import '../scope.dart';
import '../swipe_deck.dart';
import '../theme.dart';
import '../widgets.dart';
import 'review_page.dart';

/// Today's two members of the Connect Week.
class TodayList extends StatefulWidget {
  const TodayList({super.key, this.listKey, this.onChanged});

  final GlobalKey<DataPageState<Object?>>? listKey;
  final VoidCallback? onChanged;

  @override
  State<TodayList> createState() => _TodayListState();
}

class _TodayListState extends State<TodayList>
    with AutomaticKeepAliveClientMixin {
  late final _list = widget.listKey ?? GlobalKey<DataPageState<Object?>>();

  @override
  bool get wantKeepAlive => true;

  Future<void> _reload() async {
    widget.onChanged?.call();
    await _list.currentState?.reload();
  }

  Future<void> _push(Widget page) =>
      Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => page));

  @override
  Widget build(BuildContext context) {
    super.build(context);
    return DataPage<Object?>(
      key: _list,
      load: () => context.session.api.fetch(
        '/api/app/v1/connect/week/',
        WeekToday.parse,
      ),
      builder: (context, data) => ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        children: data == null ? _review() : _cards(data as WeekToday),
      ),
    );
  }

  List<Widget> _review() => [
    PromptCard(
      title: context.l10n.reviewReady,
      text: context.l10n.reviewReadyText,
      button: context.l10n.reviewOpen,
      onPressed: () => _push(const ReviewPage()),
    ),
  ];

  List<Widget> _cards(WeekToday week) {
    final l10n = context.l10n;
    final allDone = week.done == week.cards.length;
    return [
      Text(l10n.dayOf(week.day, week.days), style: context.headline(28)),
      const SizedBox(height: 6),
      if (week.cards.isEmpty)
        Notice(title: l10n.todayEmpty, text: l10n.todayEmptyText)
      else ...[
        Text(
          allDone
              ? l10n.todayDone
              : '${l10n.doneOf(week.done, week.cards.length)}. '
                    '${l10n.todayText}',
          style: TextStyle(color: context.crush.muted),
        ),
        const SizedBox(height: 16),
        for (final card in week.cards) ...[
          _TodayCard(card, onTap: () => _push(GuessPage(card))),
          const SizedBox(height: 16),
        ],
        if (!allDone)
          Text(
            l10n.todayExpires,
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 13, color: context.crush.muted),
          ),
      ],
      // Below: today's members come first.
      if (week.feedback case final feedback?) ...[
        const SizedBox(height: 16),
        _Feedback(
          sentiments: feedback.sentiments,
          fits: feedback.fits,
          onDone: _reload,
        ),
      ],
    ];
  }
}

class _TodayCard extends StatelessWidget {
  const _TodayCard(this.card, {required this.onTap});

  final WeekCard card;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final member = card.member;
    return Card(
      child: InkWell(
        onTap: onTap,
        child: SizedBox(
          height: 320,
          child: Stack(
            fit: StackFit.expand,
            children: [
              MemberPhotoView(
                member.photos.firstOrNull,
                label: context.l10n.photoOf(member.name),
              ),
              const DecoratedBox(
                decoration: BoxDecoration(
                  gradient: LinearGradient(
                    begin: Alignment(0, 0.3),
                    end: Alignment.bottomCenter,
                    colors: [Colors.transparent, Colors.black87],
                  ),
                ),
              ),
              Positioned(
                left: 16,
                right: 16,
                bottom: 14,
                child: Row(
                  spacing: 8,
                  children: [
                    Expanded(
                      child: Text(
                        [member.name, ?member.ageRange].join(', '),
                        style: context.headline(26, color: Colors.white),
                      ),
                    ),
                    Pill(
                      card.done ? context.l10n.cardDone : context.l10n.cardToDo,
                      icon: card.done ? Icons.check : null,
                      color: card.done
                          ? const Color(0xFF166534)
                          : const Color(0xFF8E44AD),
                      filled: true,
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// One member: photos, and three questions to swipe.
class GuessPage extends StatefulWidget {
  const GuessPage(this.card, {super.key});

  final WeekCard card;

  @override
  State<GuessPage> createState() => _GuessPageState();
}

class _GuessPageState extends State<GuessPage> {
  final _guesses = <bool>[];
  bool _saving = false;

  Future<void> _save() async {
    setState(() => _saving = true);
    final card = widget.card;
    final saved = await attempt(
      context,
      () => context.session.api.post(
        '/api/app/v1/connect/week/cards/${card.id}/answer/',
        {
          'answers': {
            for (final (index, question) in card.questions.indexed)
              '${question.id}': _guesses[index],
          },
        },
      ),
    );
    if (!mounted) return;
    setState(() => _saving = false);
    if (saved == null) return;
    showMessage(context, saved['message'] as String);
    Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) {
    final member = widget.card.member;
    return CrushScaffold(
      title: member.name,
      body: ListView(
        children: [
          PhotoGallery(
            member,
            height: MediaQuery.sizeOf(context).height * 0.42,
          ),
          Padding(
            padding: const EdgeInsets.all(20),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                MemberFacts(
                  member,
                  menu: SafetyMenu(
                    memberId: member.id,
                    name: member.name,
                    source: 'connect_week',
                    onBlocked: () => Navigator.pop(context),
                  ),
                ),
                const SizedBox(height: 20),
                ..._questions(),
              ],
            ),
          ),
        ],
      ),
    );
  }

  List<Widget> _questions() {
    final l10n = context.l10n;
    final muted = TextStyle(color: context.crush.muted);
    final name = widget.card.member.name;
    final questions = widget.card.questions;
    if (widget.card.done) return [Text(l10n.guessDone(name), style: muted)];
    if (questions.isEmpty) return [Text(l10n.noQuestions, style: muted)];

    final current = _guesses.length;
    if (current < questions.length) {
      return [
        Text(
          l10n.guessTitle(name),
          style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
        ),
        const SizedBox(height: 4),
        Text(l10n.guessHow, style: muted),
        const SizedBox(height: 16),
        SwipeCard(
          question: questions[current].text,
          next: questions.elementAtOrNull(current + 1)?.text,
          onAnswer: (yes) => setState(() => _guesses.add(yes)),
        ),
        const SizedBox(height: 8),
        Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            TextButton(
              onPressed: current == 0
                  ? null
                  : () => setState(_guesses.removeLast),
              child: Text(l10n.back),
            ),
            Text('${current + 1}/${questions.length}', style: muted),
          ],
        ),
      ];
    }
    return [
      Text(l10n.guessCheck, style: context.headline(22)),
      const SizedBox(height: 4),
      Text(l10n.guessCheckText, style: muted),
      const SizedBox(height: 12),
      Card(
        child: Column(
          children: [
            for (final (index, question) in questions.indexed)
              ListTile(
                title: Text(question.text),
                trailing: GuessPill(_guesses[index]),
                onTap: () => setState(() => _guesses[index] = !_guesses[index]),
              ),
          ],
        ),
      ),
      const SizedBox(height: 16),
      FilledButton(
        onPressed: _saving ? null : _save,
        child: Text(l10n.guessSave),
      ),
      const SizedBox(height: 12),
      Text(
        l10n.guessPrivate,
        textAlign: TextAlign.center,
        style: muted.copyWith(fontSize: 13),
      ),
    ];
  }
}

class GuessPill extends StatelessWidget {
  const GuessPill(this.yes, {super.key});

  final bool yes;

  @override
  Widget build(BuildContext context) => Pill(
    yes ? context.l10n.yes : context.l10n.no,
    color: yes ? context.crush.success : context.crush.danger,
  );
}

/// "How was your Connect Week?", once, about the week before.
class _Feedback extends StatefulWidget {
  const _Feedback({
    required this.sentiments,
    required this.fits,
    required this.onDone,
  });

  final List<Choice> sentiments;
  final List<Choice> fits;
  final VoidCallback onDone;

  @override
  State<_Feedback> createState() => _FeedbackState();
}

class _FeedbackState extends State<_Feedback> {
  final _comment = TextEditingController();
  String? _sentiment;
  String? _fit;

  @override
  void dispose() {
    _comment.dispose();
    super.dispose();
  }

  Future<void> _send(Json answer) async {
    final sent = await attempt(
      context,
      () => context.session.api.post(
        '/api/app/v1/connect/week/feedback/',
        answer,
      ),
    );
    if (sent == null || !mounted) return;
    if (answer['action'] == null) {
      showMessage(context, context.l10n.feedbackThanks);
    }
    widget.onDone();
  }

  Widget _choices(
    List<Choice> choices,
    String? selected,
    ValueChanged<String> onSelected,
  ) => Wrap(
    spacing: 8,
    runSpacing: 4,
    children: [
      for (final choice in choices)
        ChoiceChip(
          label: Text(choice.label),
          selected: choice.value == selected,
          onSelected: (_) => onSelected(choice.value),
        ),
    ],
  );

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final sentiment = _sentiment;
    return PromptCard(
      title: l10n.feedbackTitle,
      text: l10n.feedbackText,
      button: sentiment == null ? null : l10n.feedbackSend,
      onPressed: () => _send({
        'sentiment': sentiment,
        'match_quality': _fit ?? '',
        'comment': _comment.text,
      }),
      later: l10n.feedbackNever,
      onLater: () => _send({'action': 'dismiss'}),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 10,
        children: [
          _choices(
            widget.sentiments,
            sentiment,
            (value) => setState(() => _sentiment = value),
          ),
          // The rest only once the first answer is given.
          if (sentiment != null) ...[
            Text(l10n.feedbackFit),
            _choices(
              widget.fits,
              _fit,
              (value) => setState(() => _fit = value),
            ),
            TextField(
              controller: _comment,
              maxLength: 1000,
              decoration: InputDecoration(
                labelText: l10n.feedbackMore,
                border: const OutlineInputBorder(),
                counterText: '',
              ),
            ),
          ],
        ],
      ),
    );
  }
}
