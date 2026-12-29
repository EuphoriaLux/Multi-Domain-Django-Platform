import 'package:material_ui/material_ui.dart';

import '../app_settings.dart';
import '../links.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';

/// "Account" on the website, with what belongs to this phone: the language, the
/// appearance and signing out. The server describes the rest
/// (`crush_lu/api_member_app_screens_account.py`).
class AccountPage extends StatelessWidget {
  const AccountPage({super.key});

  Future<void> _setLanguage(BuildContext context, String language) async {
    final session = context.session;
    await session.settings.setLanguage(language);
    if (!context.mounted) return;
    // Emails and alerts come in it as well.
    await attempt(
      context,
      () => session.api.post('/api/app/v1/language/', {'language': language}),
    );
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final session = context.session;
    final settings = session.settings;
    final language = Localizations.localeOf(context).languageCode;
    void open(String part) =>
        openPath(context, '/$language/id/account/?sub=$part');
    return CrushScaffold(
      title: l10n.account,
      body: ListView(
        padding: const EdgeInsets.all(20),
        children: [
          Card(
            child: Column(
              children: [
                LinkTile(
                  Icons.settings_outlined,
                  l10n.accountSettings,
                  text: l10n.accountSettingsText,
                  onTap: () => open('settings'),
                ),
                LinkTile(
                  Icons.notifications_outlined,
                  l10n.notifications,
                  text: l10n.notificationSettingsText,
                  onTap: () => open('notifications'),
                ),
                LinkTile(
                  Icons.help_outline,
                  l10n.support,
                  text: l10n.supportText,
                  onTap: () => openPath(context, '/$language/support/'),
                ),
              ],
            ),
          ),
          const SizedBox(height: 16),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(20),
              child: ListenableBuilder(
                listenable: settings,
                builder: (context, _) => Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  spacing: 20,
                  children: [
                    _Choice(
                      l10n.language,
                      AppSettings.languages,
                      chosen: language,
                      onChosen: (code) => _setLanguage(context, code),
                    ),
                    _Choice(
                      l10n.appearance,
                      {
                        ThemeMode.system: l10n.appearancePhone,
                        ThemeMode.light: l10n.appearanceLight,
                        ThemeMode.dark: l10n.appearanceDark,
                      },
                      chosen: settings.theme,
                      onChosen: settings.setTheme,
                    ),
                  ],
                ),
              ),
            ),
          ),
          const SizedBox(height: 16),
          Card(
            child: Column(
              children: [
                LinkTile(
                  Icons.logout,
                  l10n.signOut,
                  text: l10n.signOutHere,
                  onTap: () => askToSignOut(context),
                ),
                LinkTile(
                  Icons.warning_amber_outlined,
                  l10n.dangerZone,
                  text: l10n.dangerZoneText,
                  onTap: () => open('danger'),
                ),
              ],
            ),
          ),
          const SizedBox(height: 16),
          Text(
            l10n.appVersion(session.appVersion),
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 13, color: context.crush.muted),
          ),
        ],
      ),
    );
  }
}

Future<void> askToSignOut(BuildContext context) async {
  final l10n = context.l10n;
  final session = context.session;
  final isSure = await confirm(
    context,
    title: l10n.signOutQuestion,
    text: l10n.signOutText,
    yes: l10n.signOut,
  );
  if (isSure) await session.signOut();
}

/// One of a few, each to be seen.
class _Choice<T> extends StatelessWidget {
  const _Choice(
    this.title,
    this.options, {
    required this.chosen,
    required this.onChosen,
  });

  final String title;
  final Map<T, String> options;
  final T chosen;
  final ValueChanged<T> onChosen;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 8,
    children: [
      Text(title, style: const TextStyle(fontWeight: FontWeight.w600)),
      Wrap(
        spacing: 8,
        runSpacing: 4,
        children: [
          for (final MapEntry(key: value, value: label) in options.entries)
            ChoiceChip(
              label: Text(label),
              selected: value == chosen,
              onSelected: (_) => onChosen(value),
            ),
        ],
      ),
    ],
  );
}
