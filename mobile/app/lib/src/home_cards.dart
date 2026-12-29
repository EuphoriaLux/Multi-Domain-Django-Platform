import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'api.dart' show CrushApi, Json;
import 'files.dart' show ChosenFile;
import 'home_models.dart';
import 'links.dart';
import 'models.dart' show Home;
import 'scope.dart';
import 'theme.dart';
import 'outside.dart';
import 'widgets.dart';

/// The cards of the start page below the next event.

/// Does what a button says. The server's answer when it sent something, with
/// the [answers] of a form; null when it did not, or when that failed.
Future<Json?> runAction(
  BuildContext context,
  CardAction action, {
  Json? answers,
}) async {
  if (action.question case final question?) {
    final isSure = await confirm(
      context,
      title: question.title,
      text: question.text,
      yes: question.yes,
    );
    if (!isSure || !context.mounted) return null;
  }
  if (action.path case final path?) {
    await (action.isInBrowser ? openInBrowser : openPath)(context, path);
    return null;
  }
  if (action.copy case final words?) {
    await Clipboard.setData(ClipboardData(text: words));
    if (context.mounted) showMessage(context, context.l10n.copied);
    return null;
  }
  final session = context.session;
  final answer = await attempt(
    context,
    () => _send(session.api, action.send!, {...action.data, ...?answers}),
  );
  if (answer?['otherMember'] == true) await session.becomeOther();
  if (answer?['message'] case final String message when context.mounted) {
    showMessage(context, message);
  }
  return answer;
}

/// A file among the answers needs another kind of request.
Future<Json> _send(CrushApi api, String path, Json answers) {
  for (final MapEntry(key: name, value: file) in answers.entries) {
    if (file is! ChosenFile) continue;
    return api.upload(
      path,
      name,
      file.bytes,
      filename: file.name,
      answers: {...answers}..remove(name),
    );
  }
  return api.post(path, answers);
}

/// A button that the server describes.
class ActionButton extends StatelessWidget {
  const ActionButton(
    this.action, {
    super.key,
    required this.isMain,
    required this.onPressed,
  });

  final CardAction action;

  /// When the server does not say how it looks.
  final bool isMain;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    final label = Text(action.button, textAlign: TextAlign.center);
    final icon = action.isInBrowser ? const Icon(Icons.open_in_new) : null;
    return switch (action.look ?? (isMain ? 'main' : 'second')) {
      'main' => FilledButton.icon(
        onPressed: onPressed,
        icon: icon,
        label: label,
      ),
      'quiet' => TextButton.icon(
        onPressed: onPressed,
        icon: icon,
        label: label,
      ),
      'danger' => TextButton(
        style: TextButton.styleFrom(foregroundColor: context.crush.danger),
        onPressed: onPressed,
        child: label,
      ),
      _ => OutlinedButton.icon(onPressed: onPressed, icon: icon, label: label),
    };
  }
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
    await runAction(context, action);
    // Whatever came of it, the page may be another one now.
    if (action.send != null) await widget.onDone();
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
          ActionButton(
            action,
            isMain: index == 0,
            onPressed: _isBusy ? null : () => _run(action),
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
            CoachHead(coach),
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

/// Photo, name and languages of a coach.
class CoachHead extends StatelessWidget {
  const CoachHead(this.coach, {super.key});

  final Coach coach;

  @override
  Widget build(BuildContext context) {
    final muted = TextStyle(color: context.crush.muted);
    return Row(
      spacing: 14,
      children: [
        CoachPhoto(coach.photoUrl),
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
              if (coach.skills.isNotEmpty) Text(coach.skills, style: muted),
              if (coach.languages.isNotEmpty)
                Text(
                  context.l10n.speaks(coach.languages.join(' · ')),
                  style: muted,
                ),
            ],
          ),
        ),
      ],
    );
  }
}

class CoachPhoto extends StatelessWidget {
  const CoachPhoto(this.url, {super.key});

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

  Future<void> _share(BuildContext button) => share(
    button,
    '${widget.membership.shareText}\n${widget.membership.shareUrl}',
  );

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
            if (membership.badge case final badge?)
              Align(
                alignment: AlignmentDirectional.centerStart,
                child: Pill(badge, icon: Icons.favorite),
              ),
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

/// The names the server uses in `api_member_app_screens.link`.
const _icons = {
  'block': Icons.block,
  'calendar': Icons.calendar_today_outlined,
  'chart': Icons.bar_chart,
  'chat': Icons.chat_bubble_outline,
  'coach': Icons.school_outlined,
  'edit': Icons.edit_outlined,
  'gift': Icons.card_giftcard,
  'heart': Icons.favorite_border,
  'lock': Icons.lock_outline,
  'mail': Icons.mail_outline,
  'pause': Icons.pause_circle_outline,
  'people': Icons.people_outline,
  'person': Icons.person_outline,
  'phone': Icons.phone_outlined,
  'photo': Icons.photo_outlined,
  'question': Icons.help_outline,
  'settings': Icons.settings_outlined,
  'star': Icons.star_outline,
  'unread': Icons.mark_chat_unread_outlined,
  'verified': Icons.verified_user_outlined,
};

/// Lines that lead somewhere.
class LinksCard extends StatelessWidget {
  const LinksCard(this.links, {super.key});

  final List<Link> links;

  @override
  Widget build(BuildContext context) => Card(
    child: Column(
      children: [
        for (final link in links)
          LinkTile(
            _icons[link.icon] ?? Icons.arrow_circle_right_outlined,
            link.title,
            text: link.text,
            onTap: () => openPath(context, link.path),
          ),
      ],
    ),
  );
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
  if (home.links.isNotEmpty) LinksCard(home.links),
];
