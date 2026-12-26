import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../connect_widgets.dart';
import '../links.dart';
import '../profile_models.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'connect_page.dart';
import 'photos_page.dart';
import 'profile_page.dart';

Future<Loaded<CrushId>> loadCrushId(CrushApi api) =>
    api.load('/api/app/v1/id/', CrushId.fromJson);

/// Verification, the badge others see, the way into Crush Connect, and the
/// member's own data.
class CrushIdPage extends StatelessWidget {
  const CrushIdPage({super.key, this.onOpenConnect});

  /// Inside the tabs: go to the Connect tab.
  final VoidCallback? onOpenConnect;

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.tabCrushId,
    body: DataPage<CrushId>(
      load: () => loadCrushId(context.session.api),
      builder: (context, id) => ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(20),
        children: [
          for (final card in _cards(context, id)) ...[
            card,
            const SizedBox(height: 16),
          ],
        ],
      ),
    ),
  );

  List<Widget> _cards(BuildContext context, CrushId id) {
    final l10n = context.l10n;
    return [
      if (id.livePath case final path?)
        PromptCard(
          title: l10n.liveTitle,
          button: l10n.joinNow,
          onPressed: () => openPath(context, path),
        ),
      _StatusCard(id),
      if (id.founder)
        _HonourCard(Icons.verified, l10n.founder, l10n.founderText),
      if (id.premium case final premium?)
        _HonourCard(
          Icons.star,
          premium.title,
          premium.text,
          onTap: () => openPath(context, premium.path),
        ),
      if (id.connect case final unlock?)
        UnlockConnectCard(unlock, onOpenConnect: onOpenConnect),
      if (id.badge case final badge?) _BadgeCard(badge),
      if (id.checks.isNotEmpty) _ChecksCard(id.checks),
      _DataCard(id),
    ];
  }
}

class _StatusCard extends StatelessWidget {
  const _StatusCard(this.id);

  final CrushId id;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final colors = context.crush;
    final step = id.nextStep;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 16,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 12,
              children: [
                Icon(
                  id.verified ? Icons.verified_user : Icons.error_outline,
                  size: 32,
                  color: id.verified ? colors.success : colors.warning,
                ),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 4,
                    children: [
                      Text(id.title, style: context.headline(22)),
                      if (id.verifiedBy case final verifiedBy?)
                        Text(verifiedBy, style: TextStyle(color: colors.muted)),
                      if (id.phoneConfirmed case final confirmed?)
                        Text(
                          confirmed
                              ? l10n.phoneConfirmed
                              : l10n.phoneNotConfirmed,
                          style: TextStyle(color: colors.muted),
                        ),
                    ],
                  ),
                ),
              ],
            ),
            if (step != null)
              Container(
                width: double.infinity,
                padding: const EdgeInsets.all(16),
                decoration: BoxDecoration(
                  color: colors.accent.withValues(alpha: 0.1),
                  borderRadius: BorderRadius.circular(16),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  spacing: 8,
                  children: [
                    Text(
                      step.title,
                      style: const TextStyle(
                        fontSize: 17,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                    Text(step.text, style: TextStyle(color: colors.muted)),
                    FilledButton(
                      onPressed: () => openPath(context, step.path),
                      child: Text(step.button),
                    ),
                  ],
                ),
              ),
          ],
        ),
      ),
    );
  }
}

/// Something to be proud of: founder, Premium.
class _HonourCard extends StatelessWidget {
  const _HonourCard(this.icon, this.title, this.text, {this.onTap});

  final IconData icon;
  final String title;
  final String text;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Card(
    child: ListTile(
      contentPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 6),
      leading: Icon(icon, size: 32, color: context.crush.warning),
      title: Text(title, style: const TextStyle(fontWeight: FontWeight.w600)),
      subtitle: Text(text, style: TextStyle(color: context.crush.muted)),
      trailing: onTap == null ? null : const Icon(Icons.chevron_right),
      onTap: onTap,
    ),
  );
}

/// The steps to Crush Connect. Only the next one has a button.
class UnlockConnectCard extends StatelessWidget {
  const UnlockConnectCard(this.unlock, {super.key, this.onOpenConnect});

  final ConnectUnlock unlock;
  final VoidCallback? onOpenConnect;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final colors = context.crush;
    final steps = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 14,
      children: [for (final part in unlock.parts) ..._part(context, part)],
    );
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 14,
          children: [
            Row(
              spacing: 8,
              children: [
                Icon(
                  unlock.complete ? Icons.check_circle : Icons.lock_outline,
                  color: unlock.complete ? colors.success : colors.accent,
                ),
                Expanded(
                  child: Text(
                    unlock.complete ? l10n.unlocked : l10n.unlockTitle,
                    style: context.headline(22),
                  ),
                ),
                Pill(l10n.pickedOf(unlock.done, unlock.total)),
              ],
            ),
            if (!unlock.complete) ...[
              Text(l10n.unlockText, style: TextStyle(color: colors.muted)),
              LinearProgressIndicator(
                value: unlock.done / unlock.total,
                minHeight: 8,
                borderRadius: BorderRadius.circular(4),
                backgroundColor: colors.border,
                semanticsLabel: l10n.unlockTitle,
              ),
            ],
            if (unlock.trust case final trust?)
              Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                spacing: 4,
                children: [
                  IconLine(Icons.verified_outlined, trust.title, strong: true),
                  Text(
                    trust.text,
                    style: TextStyle(fontSize: 13, color: colors.muted),
                  ),
                ],
              ),
            if (unlock.complete) ...[
              FilledButton(
                onPressed:
                    onOpenConnect ??
                    () => Navigator.of(context).push(
                      MaterialPageRoute<void>(
                        builder: (_) => const ConnectPage(),
                      ),
                    ),
                child: Text(l10n.openConnect),
              ),
              Theme(
                data: Theme.of(context)
                    .copyWith(dividerColor: Colors.transparent),
                child: ExpansionTile(
                  tilePadding: EdgeInsets.zero,
                  title: Text(l10n.showSteps),
                  children: [steps],
                ),
              ),
            ] else
              steps,
          ],
        ),
      ),
    );
  }

  List<Widget> _part(BuildContext context, UnlockPart part) => [
    Text(part.title, style: const TextStyle(fontWeight: FontWeight.w600)),
    for (final step in part.steps) _UnlockStepRow(step),
    IconLine(
      part.reached ? Icons.flag : Icons.flag_outlined,
      part.milestone,
      strong: part.reached,
    ),
  ];
}

class _UnlockStepRow extends StatelessWidget {
  const _UnlockStepRow(this.step);

  final UnlockStep step;

  @override
  Widget build(BuildContext context) {
    final colors = context.crush;
    final action = step.action;
    final isLater = !step.complete && action == null;
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 10,
      children: [
        Icon(
          step.complete
              ? Icons.check_circle
              : isLater
              ? Icons.radio_button_unchecked
              : Icons.arrow_circle_right_outlined,
          size: 22,
          color: step.complete
              ? colors.success
              : isLater
              ? colors.muted
              : colors.accent,
        ),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            spacing: 6,
            children: [
              Text(
                step.title,
                style: TextStyle(
                  fontWeight: isLater ? FontWeight.w400 : FontWeight.w600,
                  color: isLater ? colors.muted : null,
                ),
              ),
              if (step.text.isNotEmpty)
                Text(
                  step.text,
                  style: TextStyle(fontSize: 13, color: colors.muted),
                ),
              if (action != null)
                FilledButton(
                  onPressed: () => openPath(context, action.path),
                  child: Text(action.button),
                ),
            ],
          ),
        ),
      ],
    );
  }
}

class _BadgeCard extends StatelessWidget {
  const _BadgeCard(this.badge);

  final PublicBadge badge;

  @override
  Widget build(BuildContext context) {
    final colors = context.crush;
    final action = badge.action;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 10,
          children: [
            Text(context.l10n.badgeTitle, style: context.headline(20)),
            if (badge.shown case final shown?)
              Wrap(
                spacing: 6,
                runSpacing: 6,
                children: [
                  BadgePill(shown),
                  for (final more in shown.more)
                    Pill(more, color: colors.success),
                ],
              ),
            Text(badge.text),
            Text(
              context.l10n.badgePrivacy,
              style: TextStyle(fontSize: 13, color: colors.muted),
            ),
            if (action != null)
              TextButton(
                style: TextButton.styleFrom(padding: EdgeInsets.zero),
                onPressed: () => openPath(context, action.path),
                child: Text(action.button),
              ),
          ],
        ),
      ),
    );
  }
}

class _ChecksCard extends StatelessWidget {
  const _ChecksCard(this.checks);

  final List<IdCheck> checks;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final colors = context.crush;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 16,
          children: [
            Text(l10n.checksTitle, style: context.headline(20)),
            Text(l10n.checksText, style: TextStyle(color: colors.muted)),
            for (final check in checks)
              Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                spacing: 12,
                children: [
                  Icon(
                    switch (check.key) {
                      'luxid' => Icons.shield_outlined,
                      'voice' => Icons.phone_outlined,
                      'video' => Icons.videocam_outlined,
                      _ => Icons.emoji_events_outlined,
                    },
                    color: !check.complete
                        ? colors.muted
                        : check.key == 'met'
                        ? colors.warning
                        : colors.accent,
                  ),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      spacing: 4,
                      children: [
                        Text(
                          check.title,
                          style: const TextStyle(fontWeight: FontWeight.w600),
                        ),
                        Text(
                          check.complete ? l10n.checkDone : l10n.checkOpen,
                          style: TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                            color: check.complete
                                ? colors.success
                                : colors.muted,
                          ),
                        ),
                        if (check.text.isNotEmpty)
                          Text(
                            check.text,
                            style: TextStyle(fontSize: 13, color: colors.muted),
                          ),
                        if (check.action case final action?)
                          TextButton(
                            style: TextButton.styleFrom(
                              padding: EdgeInsets.zero,
                            ),
                            onPressed: () => openPath(context, action.path),
                            child: Text(action.button),
                          ),
                      ],
                    ),
                  ),
                ],
              ),
          ],
        ),
      ),
    );
  }
}

/// The member's own data. What the app has no screen for opens as a page.
class _DataCard extends StatelessWidget {
  const _DataCard(this.id);

  final CrushId id;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final photosOnly = id.editable == 'photos';
    return Card(
      child: Column(
        children: [
          LinkTile(
            Icons.account_circle_outlined,
            l10n.myProfile,
            text: photosOnly ? l10n.editPhotos : l10n.myProfileText,
            onTap: () => switch (id.editable) {
              'all' => openScreen(context, const ProfilePage()),
              'photos' => openScreen(context, const PhotosPage()),
              _ => openPath(context, id.profilePath),
            },
          ),
          if (id.connectProfilePath case final path?)
            LinkTile(
              Icons.auto_awesome_outlined,
              l10n.connectProfile,
              text: l10n.connectProfileText,
              onTap: () => openPath(context, path),
            ),
          if (id.editable == 'all')
            LinkTile(
              Icons.visibility_outlined,
              l10n.privacy,
              text: l10n.privacyText,
              onTap: () => openScreen(context, const PrivacyPage()),
            ),
          LinkTile(
            Icons.shield_outlined,
            l10n.myData,
            text: l10n.myDataText,
            onTap: () => openPath(context, id.dataPath),
          ),
          LinkTile(
            Icons.settings_outlined,
            l10n.account,
            text: l10n.accountText,
            onTap: () => openPath(context, id.accountPath),
          ),
        ],
      ),
    );
  }
}
