import 'package:material_ui/material_ui.dart';

import 'connect_models.dart';
import 'dates.dart';
import 'scope.dart';
import 'theme.dart';
import 'widgets.dart';

/// Another member's photo. crush.lu checks on every request whether this
/// member may still see it.
class MemberPhotoView extends StatelessWidget {
  const MemberPhotoView(
    this.photo, {
    super.key,
    this.label,
    this.small = false,
    this.fit = BoxFit.cover,
    this.width = 1080,
  });

  final MemberPhoto? photo;
  final String? label;

  /// A round picture in a list rather than a large one.
  final bool small;
  final BoxFit fit;

  /// The pixels kept in memory, across.
  final int width;

  @override
  Widget build(BuildContext context) {
    final photo = this.photo;
    final placeholder = ColoredBox(
      color: context.crush.accent.withValues(alpha: 0.12),
      child: Center(
        child: Icon(
          Icons.person,
          size: small ? 24 : 72,
          color: context.crush.accent.withValues(alpha: 0.5),
        ),
      ),
    );
    if (photo == null) return placeholder;
    final focus = photo.focus;
    return Image.network(
      photo.url,
      headers: context.session.api.photoHeaders(photo.url),
      cacheWidth: small ? 160 : width,
      fit: fit,
      // A face is usually in the upper half.
      alignment: focus == null
          ? const Alignment(0, -0.4)
          : Alignment(focus.x / 50 - 1, focus.y / 50 - 1),
      semanticLabel: label,
      errorBuilder: (_, _, _) => placeholder,
      frameBuilder: (_, child, frame, _) => frame == null ? placeholder : child,
    );
  }
}

/// The empty place of a photo the member can add.
class PhotoPlaceholder extends StatelessWidget {
  const PhotoPlaceholder({super.key});

  @override
  Widget build(BuildContext context) => ColoredBox(
    color: context.crush.accent.withValues(alpha: 0.08),
    child: Center(
      child: Icon(
        Icons.add_a_photo_outlined,
        size: 32,
        color: context.crush.accent,
      ),
    ),
  );
}

class MemberAvatar extends StatelessWidget {
  const MemberAvatar(this.photo, {super.key, this.size = 48});

  final MemberPhoto? photo;
  final double size;

  @override
  Widget build(BuildContext context) => ClipOval(
    child: SizedBox.square(
      dimension: size,
      child: MemberPhotoView(photo, small: true),
    ),
  );
}

/// The photos side by side; a tap shows one full screen.
class PhotoGallery extends StatefulWidget {
  const PhotoGallery(this.member, {super.key, required this.height});

  final ConnectMember member;
  final double height;

  @override
  State<PhotoGallery> createState() => _PhotoGalleryState();
}

class _PhotoGalleryState extends State<PhotoGallery> {
  int _index = 0;

  @override
  Widget build(BuildContext context) {
    final member = widget.member;
    final photos = member.photos;
    return SizedBox(
      height: widget.height,
      child: Stack(
        fit: StackFit.expand,
        children: [
          if (photos.isEmpty)
            const MemberPhotoView(null)
          else
            PageView(
              onPageChanged: (index) => setState(() => _index = index),
              children: [
                for (final (index, photo) in photos.indexed)
                  GestureDetector(
                    onTap: () => openPhotos(context, member, index),
                    child: MemberPhotoView(
                      photo,
                      label: context.l10n.photoOf(member.name),
                    ),
                  ),
              ],
            ),
          if (photos.length > 1)
            Positioned(
              left: 0,
              right: 0,
              bottom: 10,
              child: IgnorePointer(child: _Dots(photos.length, _index)),
            ),
        ],
      ),
    );
  }
}

class _Dots extends StatelessWidget {
  const _Dots(this.count, this.current);

  final int count;
  final int current;

  @override
  Widget build(BuildContext context) => Row(
    mainAxisAlignment: MainAxisAlignment.center,
    spacing: 6,
    children: [
      for (var i = 0; i < count; i++)
        Container(
          width: 8,
          height: 8,
          decoration: BoxDecoration(
            shape: BoxShape.circle,
            color: Colors.white.withValues(alpha: i == current ? 1 : 0.5),
            boxShadow: const [BoxShadow(color: Colors.black45, blurRadius: 3)],
          ),
        ),
    ],
  );
}

Future<void> openPhotos(
  BuildContext context,
  ConnectMember member, [
  int index = 0,
]) => Navigator.of(context).push(
  MaterialPageRoute<void>(
    fullscreenDialog: true,
    builder: (_) => _PhotoViewer(member, index),
  ),
);

class _PhotoViewer extends StatelessWidget {
  const _PhotoViewer(this.member, this.index);

  final ConnectMember member;
  final int index;

  @override
  Widget build(BuildContext context) => Scaffold(
    backgroundColor: Colors.black,
    appBar: AppBar(
      backgroundColor: Colors.black,
      foregroundColor: Colors.white,
      title: Text(member.name),
    ),
    body: PageView(
      controller: PageController(initialPage: index),
      children: [
        for (final photo in member.photos)
          InteractiveViewer(
            maxScale: 4,
            child: MemberPhotoView(
              photo,
              fit: BoxFit.contain,
              label: context.l10n.photoOf(member.name),
            ),
          ),
      ],
    ),
  );
}

/// Name, age range, what a coach checked, languages and interests.
class MemberFacts extends StatelessWidget {
  const MemberFacts(this.member, {super.key, this.menu});

  final ConnectMember member;
  final Widget? menu;

  @override
  Widget build(BuildContext context) {
    final ageRange = member.ageRange;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 8,
      children: [
        Row(
          children: [
            Expanded(
              child: Text(
                [member.name, ?ageRange].join(', '),
                style: context.headline(24),
              ),
            ),
            ?menu,
          ],
        ),
        if (member.badge != null || member.photoReviewed)
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: [
              if (member.badge case final badge?) BadgePill(badge),
              if (member.photoReviewed)
                Pill(context.l10n.photoReviewed, color: context.crush.muted),
            ],
          ),
        if (member.city case final city?) IconLine(Icons.place_outlined, city),
        if (member.languages.isNotEmpty)
          IconLine(Icons.translate, member.languages.join(', ')),
        if (member.vibe case final vibe?)
          IconLine(Icons.music_note_outlined, vibe),
        if (member.interests.isNotEmpty) InterestPills(member),
      ],
    );
  }
}

/// A star marks what they like to be asked about.
class InterestPills extends StatelessWidget {
  const InterestPills(this.member, {super.key, this.color});

  final ConnectMember member;
  final Color? color;

  @override
  Widget build(BuildContext context) => Wrap(
    spacing: 6,
    runSpacing: 6,
    children: [
      for (final item in member.interests)
        Pill(
          item,
          icon: member.askMeAbout.contains(item) ? Icons.star_outline : null,
          color: color,
        ),
    ],
  );
}

/// How crush.lu knows this member is real. A tap explains it.
class BadgePill extends StatelessWidget {
  const BadgePill(this.badge, {super.key});

  final MemberBadge badge;

  @override
  Widget build(BuildContext context) => InkWell(
    customBorder: const StadiumBorder(),
    onTap: () => showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(badge.label),
        content: Text([badge.text, ...badge.more].join('\n\n')),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: Text(context.l10n.close),
          ),
        ],
      ),
    ),
    child: Pill(
      badge.label,
      icon: Icons.verified_outlined,
      // Gold for a meeting in person, as on the website.
      color: badge.kind == 'met'
          ? context.crush.warning
          : context.crush.success,
    ),
  );
}

/// The five steps of a Connect Week, and what comes next.
class WeekSteps extends StatelessWidget {
  const WeekSteps(this.week, {super.key});

  final WeekProgress week;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final step = week.step ?? 0;
    final next = week.nextAt;
    final text = next == null
        ? null
        : switch (week.next) {
            'opens' => l10n.reviewOpens(context.day(next)),
            'closes' => l10n.reviewCloses(context.dayAndClock(next)),
            'waiting' => l10n.waitingUntil(context.dayAndClock(next)),
            _ => null,
          };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 8,
      children: [
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 4,
          children: [
            for (final (index, label) in [
              l10n.stepDiscover,
              l10n.stepReview,
              l10n.stepRequest,
              l10n.stepChat,
              l10n.stepCoffee,
            ].indexed)
              Expanded(
                child: Column(
                  spacing: 4,
                  children: [
                    Container(
                      height: 6,
                      decoration: ShapeDecoration(
                        shape: const StadiumBorder(),
                        color: index < step
                            ? context.crush.accent
                            : context.crush.border,
                      ),
                    ),
                    Text(
                      label,
                      textAlign: TextAlign.center,
                      style: TextStyle(
                        fontSize: 11,
                        fontWeight: index == step - 1
                            ? FontWeight.w700
                            : FontWeight.w400,
                        color: index == step - 1
                            ? context.crush.accent
                            : context.crush.muted,
                      ),
                    ),
                  ],
                ),
              ),
          ],
        ),
        if (text != null)
          Text(
            text,
            style: TextStyle(fontSize: 13, color: context.crush.accent),
          ),
      ],
    );
  }
}
