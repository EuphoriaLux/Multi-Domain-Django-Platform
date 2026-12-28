import 'dart:math';

import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../connect_models.dart';
import '../connect_widgets.dart';
import '../dates.dart';
import '../links.dart';
import '../matches.dart';
import '../safety.dart';
import '../scope.dart';
import '../swipe_deck.dart';
import '../theme.dart';
import '../widgets.dart';
import 'matches_page.dart';

/// After an event: yes or no to everyone who was there.
class DeckPage extends StatefulWidget {
  const DeckPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<DeckPage> createState() => _DeckPageState();
}

class _DeckPageState extends State<DeckPage> {
  final _page = GlobalKey<DataPageState<Deck>>();

  /// Answered on this phone. crush.lu may still list them for a moment.
  final _answered = <int>{};

  String get _path => '/api/app/v1/events/${widget.eventId}/deck/';

  Future<void> _reload() async => _page.currentState?.reload();

  Future<void> _answer(ConnectMember member, bool liked) async {
    setState(() => _answered.add(member.id));
    final answer = await attempt(
      context,
      () => context.session.api.post('${_path}swipe/', {
        'member': member.id,
        'liked': liked,
      }),
    );
    if (!mounted) return;
    if (answer == null) {
      // It did not count, so the card comes back.
      setState(() => _answered.remove(member.id));
      await _reload();
    } else if (maybe(answer['match'], EventMatch.fromJson) case final match?) {
      final sayHi = await showDialog<bool>(
        context: context,
        builder: (_) => _MatchDialog(match.member),
      );
      if (!mounted) return;
      if (sayHi ?? false) await openPath(context, match.path);
      await _reload();
    }
  }

  Widget? _errorPage(Object error) => switch (error) {
    ApiException(code: 'closed', :final message?) => Notice(
      title: message,
      actions: [
        FilledButton(
          onPressed: () => openScreen(context, const MatchesPage()),
          child: Text(context.l10n.myMatches),
        ),
      ],
    ),
    ApiException(status: 404) => Notice(title: context.l10n.deckNotThere),
    _ => null,
  };

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.deckTitle,
    body: DataPage<Deck>(
      key: _page,
      load: () => context.session.api.fetch(_path, Deck.fromJson),
      onError: _errorPage,
      builder: (context, deck) => LayoutBuilder(
        builder: (context, size) => _content(context, deck, size),
      ),
    ),
  );

  Widget _content(BuildContext context, Deck deck, BoxConstraints size) {
    final l10n = context.l10n;
    final left = [
      for (final member in deck.cards)
        if (!_answered.contains(member.id)) member,
    ];
    final muted = TextStyle(color: context.crush.muted);
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.fromLTRB(20, 16, 20, 32),
      children: [
        Text(
          deck.title,
          textAlign: TextAlign.center,
          style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
        ),
        const SizedBox(height: 4),
        Text(
          [
            if (deck.total > 0)
              l10n.deckProgress(deck.total - left.length, deck.total),
            if (deck.closesAt case final closesAt?)
              l10n.deckUntil(context.dayAndClock(closesAt)),
          ].join('\n'),
          textAlign: TextAlign.center,
          style: muted.copyWith(height: 1.4),
        ),
        const SizedBox(height: 14),
        if (left.isEmpty)
          Notice(
            title: deck.total > 0 ? l10n.deckDone : l10n.deckEmpty,
            text: deck.total > 0 ? l10n.deckDoneText : l10n.deckEmptyText,
          )
        else
          _cards(context, left, size),
        const SizedBox(height: 28),
        Text(l10n.deckMatches, style: context.headline(20)),
        const SizedBox(height: 10),
        if (deck.matches.isEmpty)
          Text(l10n.deckNoMatches, style: muted)
        else
          Card(
            child: Column(
              children: [
                for (final match in deck.matches)
                  MatchTile(
                    match.member,
                    text: l10n.openChat,
                    onTap: () => openPath(context, match.path),
                  ),
              ],
            ),
          ),
        const SizedBox(height: 20),
        StatusCard(title: l10n.deckHow, text: l10n.deckHowText),
      ],
    );
  }

  Widget _cards(
    BuildContext context,
    List<ConnectMember> left,
    BoxConstraints size,
  ) {
    final l10n = context.l10n;
    final member = left.first;
    // Card and buttons fit on the screen, and the texts on the card.
    final height = max(
      min(size.maxHeight * 0.62, size.maxWidth * 1.3),
      MediaQuery.textScalerOf(context).scale(320),
    );
    return SwipeStack(
      height: height,
      front: (lean) => _PersonCard(
        member,
        height: height,
        lean: lean,
        menu: SafetyMenu(
          memberId: member.id,
          name: member.name,
          source: 'profile',
          onBlocked: _reload,
        ),
      ),
      next: left.length < 2 ? null : _PersonCard(left[1], height: height),
      onAnswer: (liked) => _answer(member, liked),
      layout: (cards, answer) => Column(
        spacing: 14,
        children: [
          cards,
          Row(
            mainAxisAlignment: MainAxisAlignment.center,
            spacing: 36,
            children: [
              _RoundButton(
                Icons.close,
                label: l10n.passName(member.name),
                color: context.crush.muted,
                onPressed: () => answer(false),
              ),
              _RoundButton(
                Icons.favorite,
                label: l10n.likeName(member.name),
                color: context.crush.button,
                filled: true,
                onPressed: () => answer(true),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// Photo, name and what they like to be asked about.
class _PersonCard extends StatelessWidget {
  const _PersonCard(
    this.member, {
    required this.height,
    this.lean = 0,
    this.menu,
  });

  final ConnectMember member;
  final double height;
  final double lean;
  final Widget? menu;

  /// For the texts: on a photo they are light in both themes.
  static final _onPhoto = crushTheme(Brightness.dark);

  @override
  Widget build(BuildContext context) {
    const shade = Colors.black;
    return Container(
      height: height,
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        color: context.crush.card,
        borderRadius: BorderRadius.circular(22),
        boxShadow: const [
          BoxShadow(
            color: Colors.black26,
            blurRadius: 14,
            offset: Offset(0, 4),
          ),
        ],
      ),
      child: Stack(
        fit: StackFit.expand,
        children: [
          GestureDetector(
            onTap: member.photos.isEmpty
                ? null
                : () => openPhotos(context, member),
            child: MemberPhotoView(
              member.photos.firstOrNull,
              label: context.l10n.photoOf(member.name),
            ),
          ),
          Align(
            alignment: Alignment.bottomCenter,
            child: IgnorePointer(
              ignoring: member.badge == null,
              child: Container(
                width: double.infinity,
                padding: const EdgeInsets.fromLTRB(18, 48, 18, 18),
                decoration: BoxDecoration(
                  gradient: LinearGradient(
                    begin: Alignment.topCenter,
                    end: Alignment.bottomCenter,
                    stops: const [0, 0.35, 1],
                    colors: [
                      shade.withValues(alpha: 0),
                      shade.withValues(alpha: 0.55),
                      shade.withValues(alpha: 0.85),
                    ],
                  ),
                ),
                child: Theme(
                  data: _onPhoto,
                  child: Builder(builder: _facts),
                ),
              ),
            ),
          ),
          if (lean != 0)
            Positioned(
              top: 24,
              left: lean > 0 ? 20 : null,
              right: lean < 0 ? 20 : null,
              child: Opacity(
                opacity: lean.abs(),
                child: _Stamp(
                  lean > 0 ? context.l10n.like : context.l10n.pass,
                  color: lean > 0
                      ? CrushColors.dark.success
                      : CrushColors.dark.danger,
                  angle: lean > 0 ? -0.2 : 0.2,
                ),
              ),
            ),
          if (menu case final menu?)
            Positioned(
              top: 8,
              right: 8,
              child: DecoratedBox(
                decoration: ShapeDecoration(
                  shape: const CircleBorder(),
                  color: shade.withValues(alpha: 0.4),
                ),
                child: IconTheme.merge(
                  data: const IconThemeData(color: Colors.white),
                  child: menu,
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _facts(BuildContext context) => Column(
    mainAxisSize: MainAxisSize.min,
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 8,
    children: [
      Text(
        [member.name, ?member.ageRange].join(', '),
        maxLines: 2,
        overflow: TextOverflow.ellipsis,
        style: context.headline(26).copyWith(color: Colors.white),
      ),
      if (member.badge case final badge?) BadgePill(badge),
      if (member.city case final city?)
        Row(
          spacing: 4,
          children: [
            const Icon(Icons.place_outlined, size: 16, color: Colors.white),
            Flexible(
              child: Text(city, style: const TextStyle(color: Colors.white)),
            ),
          ],
        ),
      if (member.interests.isNotEmpty)
        InterestPills(member, color: Colors.white),
    ],
  );
}

class _Stamp extends StatelessWidget {
  const _Stamp(this.text, {required this.color, required this.angle});

  final String text;
  final Color color;
  final double angle;

  @override
  Widget build(BuildContext context) => ExcludeSemantics(
    child: Transform.rotate(
      angle: angle,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
        decoration: BoxDecoration(
          color: Colors.black54,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: color, width: 3),
        ),
        child: Text(
          text.toUpperCase(),
          style: TextStyle(
            fontSize: 22,
            fontWeight: FontWeight.w800,
            color: color,
          ),
        ),
      ),
    ),
  );
}

class _RoundButton extends StatelessWidget {
  const _RoundButton(
    this.icon, {
    required this.label,
    required this.color,
    this.filled = false,
    required this.onPressed,
  });

  final IconData icon;
  final String label;
  final Color color;
  final bool filled;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) => IconButton(
    tooltip: label,
    onPressed: onPressed,
    iconSize: 32,
    style: IconButton.styleFrom(
      fixedSize: const Size.square(66),
      backgroundColor: filled ? color : context.crush.card,
      foregroundColor: filled ? Colors.white : color,
      side: filled ? null : BorderSide(color: color, width: 1.5),
    ),
    icon: Icon(icon),
  );
}

class _MatchDialog extends StatelessWidget {
  const _MatchDialog(this.member);

  final ConnectMember member;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return Dialog(
      backgroundColor: context.crush.card,
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(28),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          spacing: 14,
          children: [
            Container(
              padding: const EdgeInsets.all(4),
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                gradient: context.crush.brandGradient,
              ),
              child: MemberAvatar(member.photos.firstOrNull, size: 120),
            ),
            Text(
              l10n.itsAMatch,
              textAlign: TextAlign.center,
              style: context.headline(30),
            ),
            Text(l10n.itsAMatchText(member.name), textAlign: TextAlign.center),
            const SizedBox(height: 4),
            FilledButton.icon(
              onPressed: () => Navigator.pop(context, true),
              icon: const Icon(Icons.waving_hand_outlined),
              label: Text(l10n.sayHi),
            ),
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(l10n.keepGoing),
            ),
          ],
        ),
      ),
    );
  }
}
