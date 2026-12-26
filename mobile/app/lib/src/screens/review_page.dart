import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../connect_models.dart';
import '../connect_widgets.dart';
import '../dates.dart';
import '../safety.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'chat_page.dart';
import 'today_page.dart' show GuessPill;

/// The 24 hours after a Connect Week: everyone from the week, one request.
class ReviewPage extends StatefulWidget {
  const ReviewPage({super.key});

  @override
  State<ReviewPage> createState() => _ReviewPageState();
}

class _ReviewPageState extends State<ReviewPage> {
  final _page = GlobalKey<DataPageState<WeekReview>>();

  Future<void> _choose(ReviewCard card) async {
    final l10n = context.l10n;
    final name = card.member.name;
    final sure = await confirm(
      context,
      title: l10n.chooseQuestion(name),
      text: l10n.chooseText,
      yes: l10n.chooseSend,
    );
    if (!sure || !mounted) return;
    final sent = await attempt(
      context,
      () => context.session.api.post(
        '/api/app/v1/connect/review/${card.id}/request/',
      ),
    );
    if (sent != null && mounted) {
      showMessage(context, sent['message'] as String);
    }
    await _page.currentState?.reload();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return CrushScaffold(
      title: l10n.reviewTitle,
      body: DataPage<WeekReview>(
        key: _page,
        load: () => context.session.api.fetch(
          '/api/app/v1/connect/review/',
          WeekReview.fromJson,
        ),
        onError: (error) => switch (error) {
          ApiException(code: 'not_open') => Notice(title: l10n.reviewClosed),
          _ => null,
        },
        builder: (context, review) => ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          children: _content(review),
        ),
      ),
    );
  }

  List<Widget> _content(WeekReview review) {
    final l10n = context.l10n;
    final sent = review.sent;
    final closesAt = review.closesAt;
    final muted = TextStyle(color: context.crush.muted);
    return [
      if (sent != null)
        _Sent(sent)
      else if (!review.open)
        PromptCard(title: l10n.reviewClosed)
      else if (review.cards.isEmpty)
        Notice(title: l10n.reviewEmpty, text: l10n.reviewEmptyText)
      else ...[
        Text(l10n.reviewText, style: muted),
        const SizedBox(height: 6),
        Text(l10n.reviewGuesses, style: muted),
        if (closesAt != null) ...[
          const SizedBox(height: 6),
          IconLine(
            Icons.schedule,
            l10n.reviewCloses(context.dayAndClock(closesAt)),
            strong: true,
          ),
        ],
      ],
      const SizedBox(height: 16),
      for (final card in review.cards) ...[
        _card(card, canChoose: review.open && sent == null, sent: sent),
        const SizedBox(height: 16),
      ],
    ];
  }

  Widget _card(ReviewCard card, {required bool canChoose, SentRequest? sent}) {
    final l10n = context.l10n;
    final member = card.member;
    final chosen = sent?.memberId == member.id;
    return Card(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PhotoGallery(member, height: 340),
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 12,
              children: [
                if (chosen || card.suggested)
                  Align(
                    alignment: Alignment.centerLeft,
                    child: chosen
                        ? Pill(l10n.requestSent, filled: true)
                        : Pill(l10n.suggested),
                  ),
                MemberFacts(
                  member,
                  menu: SafetyMenu(
                    memberId: member.id,
                    name: member.name,
                    source: 'connect_week',
                    onBlocked: () => _page.currentState?.reload(),
                  ),
                ),
                for (final (:text, :yes) in card.guesses)
                  Row(
                    spacing: 8,
                    children: [
                      Expanded(child: Text(text)),
                      if (yes != null) GuessPill(yes),
                    ],
                  ),
                if (canChoose)
                  FilledButton(
                    onPressed: () => _choose(card),
                    child: Text(l10n.choose(member.name)),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _Sent extends StatelessWidget {
  const _Sent(this.sent);

  final SentRequest sent;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final chatId = sent.chatId;
    return PromptCard(
      title: l10n.sentTo(sent.name),
      text: switch (sent.status) {
        'pending' => l10n.sentPending,
        'accepted' => l10n.sentAccepted,
        'expired' => l10n.sentExpired,
        _ => l10n.sentDeclined,
      },
      button: chatId == null ? null : l10n.openChat,
      onPressed: chatId == null
          ? null
          : () => Navigator.of(
              context,
            ).push(MaterialPageRoute<void>(builder: (_) => ChatPage(chatId))),
    );
  }
}
