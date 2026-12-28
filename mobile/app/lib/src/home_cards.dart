import 'package:material_ui/material_ui.dart';
import 'package:share_plus/share_plus.dart';

import 'home_models.dart';
import 'links.dart';
import 'models.dart' show Home;
import 'scope.dart';
import 'theme.dart';
import 'web_page.dart';
import 'widgets.dart';

/// The cards of the start page below the next event.

/// Does what a button of the start page says. [onDone] when something was sent.
Future<void> runAction(
  BuildContext context,
  CardAction action, {
  Future<void> Function()? onDone,
}) async {
  if (action.path case final path?) return openPath(context, path);
  final api = context.session.api;
  final answer = await attempt(context, () => api.post(action.send!));
  if (answer?['message'] case final String message when context.mounted) {
    showMessage(context, message);
  }
  await onDone?.call();
}

/// Something that needs the member.
class ActionCardView extends StatefulWidget {
  const ActionCardView(this.card, {super.key, required this.onDone});

  final ActionCard card;
  final Future<void> Function() onDone;

  @override
  State<ActionCardView> createState() => _ActionCardViewState();
}

class _ActionCardViewState extends State<ActionCardView> {
  bool _isBusy = false;

  Future<void> _run(CardAction action) async {
    setState(() => _isBusy = true);
    await runAction(context, action, onDone: widget.onDone);
    if (mounted) setState(() => _isBusy = false);
  }

  @override
  Widget build(BuildContext context) {
    final card = widget.card;
    return StatusCard(
      title: card.title,
      text: card.text,
      tone: card.tone,
      children: [
        for (final (index, action) in card.actions.indexed)
          if (index == 0)
            FilledButton(
              onPressed: _isBusy ? null : () => _run(action),
              child: Text(action.button, textAlign: TextAlign.center),
            )
          else
            OutlinedButton(
              onPressed: _isBusy ? null : () => _run(action),
              child: Text(action.button, textAlign: TextAlign.center),
            ),
      ],
    );
  }
}

/// How many events and matches, each the way to its page.
class StatsRow extends StatelessWidget {
  const StatsRow(this.stats, {super.key});

  final List<Stat> stats;

  @override
  Widget build(BuildContext context) => Card(
    child: IntrinsicHeight(
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final stat in stats)
            Expanded(
              child: InkWell(
                onTap: () => openPath(context, stat.path),
                child: Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 6,
                    vertical: 14,
                  ),
                  child: Column(
                    children: [
                      Text(
                        '${stat.count}',
                        style: const TextStyle(
                          fontSize: 24,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      Text(
                        stat.label,
                        textAlign: TextAlign.center,
                        style: TextStyle(
                          fontSize: 12,
                          color: context.crush.muted,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
        ],
      ),
    ),
  );
}

/// Who the member can turn to.
class CoachCard extends StatelessWidget {
  const CoachCard(this.coach, {super.key});

  final MyCoach coach;

  @override
  Widget build(BuildContext context) {
    final muted = TextStyle(color: context.crush.muted);
    final whatsapp = coach.whatsapp;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 12,
          children: [
            Text(coach.title, style: context.headline(22)),
            Row(
              spacing: 14,
              children: [
                _CoachPhoto(coach.photoUrl),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 2,
                    children: [
                      Text(
                        coach.name,
                        style: const TextStyle(
                          fontSize: 17,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                      if (coach.languages.isNotEmpty)
                        Text(
                          context.l10n.speaks(coach.languages.join(' · ')),
                          style: muted,
                        ),
                    ],
                  ),
                ),
              ],
            ),
            if (coach.bio.isNotEmpty) Text(coach.bio),
            Text(coach.text, style: muted),
            FilledButton.icon(
              onPressed: () =>
                  openOutside(Uri(scheme: 'mailto', path: coach.email)),
              icon: const Icon(Icons.mail_outline),
              label: Text(coach.contact),
            ),
            if (whatsapp != null) ...[
              OutlinedButton(
                onPressed: () => openOutside(Uri.parse(whatsapp.url)),
                child: Text(whatsapp.button, textAlign: TextAlign.center),
              ),
              Text(whatsapp.text, style: muted),
            ],
            TextButton(
              onPressed: () => runAction(context, coach.change),
              child: Text(coach.change.button, textAlign: TextAlign.center),
            ),
          ],
        ),
      ),
    );
  }
}

class _CoachPhoto extends StatelessWidget {
  const _CoachPhoto(this.url);

  static const _size = 64.0;

  final String? url;

  @override
  Widget build(BuildContext context) {
    final url = this.url;
    final placeholder = ColoredBox(
      color: context.crush.accent.withValues(alpha: 0.12),
      child: Icon(Icons.person, size: 36, color: context.crush.accent),
    );
    return ClipOval(
      child: SizedBox.square(
        dimension: _size,
        child: url == null
            ? placeholder
            : Image.network(
                url,
                headers: context.session.api.photoHeaders(url),
                fit: BoxFit.cover,
                excludeFromSemantics: true,
                errorBuilder: (_, _, _) => placeholder,
              ),
      ),
    );
  }
}

/// The member's card for the phone's wallet, and their link to invite friends.
class MembershipCard extends StatefulWidget {
  const MembershipCard(this.membership, {super.key});

  final Membership membership;

  @override
  State<MembershipCard> createState() => _MembershipCardState();
}

class _MembershipCardState extends State<MembershipCard> {
  bool _isBusy = false;

  Future<void> _addToGoogleWallet(CardAction wallet) async {
    setState(() => _isBusy = true);
    final api = context.session.api;
    final answer = await attempt(context, () => api.post(wallet.send!));
    if (answer?['url'] case final String url) await openOutside(Uri.parse(url));
    if (mounted) setState(() => _isBusy = false);
  }

  Future<void> _share(BuildContext button) async {
    final membership = widget.membership;
    // Where the sheet points to on an iPad.
    final box = button.findRenderObject()! as RenderBox;
    await SharePlus.instance.share(
      ShareParams(
        text: '${membership.shareText}\n${membership.shareUrl}',
        sharePositionOrigin: box.localToGlobal(Offset.zero) & box.size,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final membership = widget.membership;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 12,
          children: [
            Text(membership.title, style: context.headline(22)),
            Text(membership.text, style: TextStyle(color: context.crush.muted)),
            if (membership.wallet case final wallet?)
              FilledButton.icon(
                onPressed: _isBusy ? null : () => _addToGoogleWallet(wallet),
                icon: const Icon(Icons.account_balance_wallet_outlined),
                label: Text(wallet.button),
              ),
            if (membership.applePass case final pass?)
              FilledButton.icon(
                onPressed: () => runAction(context, pass),
                icon: const Icon(Icons.account_balance_wallet_outlined),
                label: Text(pass.button),
              ),
            Builder(
              builder: (context) => OutlinedButton.icon(
                onPressed: () => _share(context),
                icon: const Icon(Icons.share_outlined),
                label: Text(membership.shareButton),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// Where the member stands: Crush Connect, the numbers, the coach, the card.
List<Widget> standingCards(
  Home home, {
  required Future<void> Function() onDone,
}) => [
  if (home.connect case final connect?) ActionCardView(connect, onDone: onDone),
  if (home.stats.isNotEmpty) StatsRow(home.stats),
  if (home.coach case final coach?) CoachCard(coach),
  if (home.membership case final membership?) MembershipCard(membership),
];
