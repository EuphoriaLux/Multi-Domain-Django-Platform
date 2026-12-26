import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../autosave.dart';
import '../connect_widgets.dart';
import '../links.dart';
import '../profile_models.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart';
import '../widgets.dart';
import 'identity_page.dart';
import 'photos_page.dart';

const profilePath = '/api/app/v1/id/profile/';

/// Without a copy on the phone: it holds the phone number and the birth date.
Future<Loaded<OwnProfile>> loadProfile(CrushApi api) =>
    api.fetch(profilePath, OwnProfile.fromJson);

Widget sectionPage(String? section) => switch (section) {
  'photos' => const PhotosPage(),
  'event_identity' => const IdentityPage(),
  'contact' => const ContactPage(),
  'privacy' => const PrivacyPage(),
  _ => const ProfilePage(),
};

/// The member's own profile and the way to each part of it.
class ProfilePage extends StatelessWidget {
  const ProfilePage({super.key});

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.myProfile,
    body: DataPage<OwnProfile>(
      load: () => loadProfile(context.session.api),
      builder: _content,
    ),
  );

  Widget _content(BuildContext context, OwnProfile profile) {
    final l10n = context.l10n;
    void open(String section) => openScreen(context, sectionPage(section));
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        if (profile.missing.isNotEmpty) ...[
          PromptCard(
            title: l10n.missingTitle,
            text: l10n.missingText,
            child: Column(
              children: [
                for (final item in profile.missing)
                  LinkTile(
                    Icons.error_outline,
                    item.label,
                    onTap: () => open(item.section),
                  ),
              ],
            ),
          ),
          const SizedBox(height: 16),
        ],
        Row(
          spacing: 10,
          children: [
            for (final photo in profile.photos)
              Expanded(child: _Thumbnail(photo, onTap: () => open('photos'))),
          ],
        ),
        const SizedBox(height: 16),
        Card(
          child: Column(
            children: [
              LinkTile(
                Icons.photo_library_outlined,
                l10n.photos,
                text: l10n.photosText,
                onTap: () => open('photos'),
              ),
              if (profile.identity case final identity?)
                LinkTile(
                  Icons.auto_awesome_outlined,
                  l10n.identity,
                  text: _interests(identity) ?? l10n.identityText,
                  onTap: () => open('event_identity'),
                ),
              if (profile.contact case final contact?)
                LinkTile(
                  Icons.place_outlined,
                  l10n.contact,
                  text: [
                    contact.phone,
                    ?contact.regionLabel(contact.region),
                  ].where((part) => part.isNotEmpty).join(' · '),
                  onTap: () => open('contact'),
                ),
              if (profile.privacy != null)
                LinkTile(
                  Icons.visibility_outlined,
                  l10n.privacy,
                  text: l10n.privacyText,
                  onTap: () => open('privacy'),
                ),
            ],
          ),
        ),
      ],
    );
  }

  static String? _interests(EventIdentity identity) {
    final chosen = [
      for (final option in identity.interestOptions)
        if (identity.interests.contains(option.value)) option.label,
    ];
    return chosen.isEmpty ? null : chosen.join(', ');
  }
}

class _Thumbnail extends StatelessWidget {
  const _Thumbnail(this.photo, {required this.onTap});

  final OwnPhoto photo;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final label = photo.slot == 1
        ? l10n.mainPhoto
        : l10n.photoNumber(photo.slot);
    return Semantics(
      button: true,
      label: [
        label,
        if (photo.photo == null) l10n.photoAdd,
        ?photo.review?.title,
      ].join(', '),
      excludeSemantics: true,
      child: GestureDetector(
        onTap: onTap,
        child: ClipRRect(
          borderRadius: BorderRadius.circular(16),
          child: AspectRatio(
            aspectRatio: 3 / 4,
            child: Stack(
              fit: StackFit.expand,
              children: [
                if (photo.photo == null)
                  const PhotoPlaceholder()
                else
                  MemberPhotoView(photo.photo),
                if (photo.review?.replace ?? false)
                  Align(
                    alignment: Alignment.topRight,
                    child: Padding(
                      padding: const EdgeInsets.all(6),
                      child: DecoratedBox(
                        decoration: ShapeDecoration(
                          shape: const CircleBorder(),
                          color: context.crush.card,
                        ),
                        child: Icon(Icons.error, color: context.crush.warning),
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// A part of the profile that saves itself while the member changes it.
class ProfileSection<T> extends StatelessWidget {
  const ProfileSection({
    super.key,
    required this.title,
    required this.section,
    required this.part,
    required this.builder,
  });

  final String title;

  /// The section's name in `crush_lu/api_member_app_id.py`.
  final String section;
  final T? Function(OwnProfile) part;
  final Widget Function(
    BuildContext context,
    T value,
    void Function(Json changes) change,
  )
  builder;

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: title,
    body: DataPage<OwnProfile>(
      load: () => loadProfile(context.session.api),
      builder: (context, profile) => switch (part(profile)) {
        final value? => _Saving(
          section: section,
          child: (context, change) => builder(context, value, change),
        ),
        // Not verified yet: the server would refuse any change.
        null => Notice(title: title, text: context.l10n.photosOnlyText),
      },
    ),
  );
}

class _Saving extends StatefulWidget {
  const _Saving({required this.section, required this.child});

  final String section;
  final Widget Function(BuildContext, void Function(Json changes)) child;

  @override
  State<_Saving> createState() => _SavingState();
}

class _SavingState extends State<_Saving> {
  late final Autosave _autosave;

  @override
  void initState() {
    super.initState();
    final api = context.session.api;
    final path = '$profilePath${widget.section}/';
    _autosave = Autosave((changes) => api.post(path, changes));
  }

  @override
  void dispose() {
    _autosave.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Column(
    children: [
      SaveStatus(_autosave),
      Expanded(child: widget.child(context, _autosave.change)),
    ],
  );
}

/// Phone number and region. Birth date and gender can only be read.
class ContactPage extends StatelessWidget {
  const ContactPage({super.key});

  @override
  Widget build(BuildContext context) => ProfileSection<ContactDetails>(
    title: context.l10n.contact,
    section: 'contact',
    part: (profile) => profile.contact,
    builder: (_, contact, change) => _ContactForm(contact, change),
  );
}

class _ContactForm extends StatefulWidget {
  const _ContactForm(this.contact, this.change);

  final ContactDetails contact;
  final void Function(Json changes) change;

  @override
  State<_ContactForm> createState() => _ContactFormState();
}

class _ContactFormState extends State<_ContactForm> {
  late String _region = widget.contact.region;

  Future<void> _pickRegion() async {
    final region = await showModalBottomSheet<String>(
      context: context,
      isScrollControlled: true,
      backgroundColor: context.crush.card,
      builder: (context) => _RegionSheet(widget.contact.regions, _region),
    );
    if (region == null || region == _region || !mounted) return;
    setState(() => _region = region);
    widget.change({'region': region});
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final contact = widget.contact;
    final muted = TextStyle(fontSize: 13, color: context.crush.muted);
    Widget locked(IconData icon, String label, String value) => ListTile(
      leading: Icon(icon, color: context.crush.accent),
      title: Text(label, style: muted),
      subtitle: Text(
        value.isEmpty ? '–' : value,
        style: TextStyle(fontSize: 16, color: context.crush.text),
      ),
      trailing: Icon(Icons.lock_outline, size: 20, color: context.crush.muted),
    );
    Widget note(String text) => Padding(
      padding: const EdgeInsets.fromLTRB(20, 4, 20, 16),
      child: Text(text, style: muted),
    );
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        Card(
          child: LinkTile(
            Icons.place_outlined,
            l10n.region,
            text: contact.regionLabel(_region) ?? l10n.regionPick,
            onTap: _pickRegion,
          ),
        ),
        const SizedBox(height: 16),
        Card(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (contact.phoneConfirmed) ...[
                locked(Icons.phone_outlined, l10n.phoneNumber, contact.phone),
                note(l10n.phoneLocked),
              ] else
                LinkTile(
                  Icons.phone_outlined,
                  l10n.phoneVerify,
                  text: contact.phone,
                  onTap: () => openWebPage(context, contact.path),
                ),
            ],
          ),
        ),
        const SizedBox(height: 16),
        Card(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              locked(Icons.cake_outlined, l10n.birthDate, contact.birthDate),
              locked(Icons.person_outline, l10n.gender, contact.gender),
              note(l10n.detailsLocked),
            ],
          ),
        ),
      ],
    );
  }
}

class _RegionSheet extends StatelessWidget {
  const _RegionSheet(this.regions, this.current);

  final List<OptionGroup> regions;
  final String current;

  @override
  Widget build(BuildContext context) => DraggableScrollableSheet(
    expand: false,
    initialChildSize: 0.7,
    maxChildSize: 0.9,
    builder: (context, controller) => ListView(
      controller: controller,
      padding: const EdgeInsets.symmetric(vertical: 16),
      children: [
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16),
          child: Text(context.l10n.regionPick, style: context.headline(22)),
        ),
        for (final group in regions) ...[
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
            child: Text(
              group.label,
              style: TextStyle(
                fontWeight: FontWeight.w600,
                color: context.crush.muted,
              ),
            ),
          ),
          for (final option in group.options)
            ListTile(
              title: Text(option.label),
              selected: option.value == current,
              selectedColor: context.crush.accent,
              trailing: option.value == current
                  ? Icon(Icons.check, color: context.crush.accent)
                  : null,
              onTap: () => Navigator.pop(context, option.value as String),
            ),
        ],
      ],
    ),
  );
}

/// What other members can see: the full name and the exact age.
class PrivacyPage extends StatelessWidget {
  const PrivacyPage({super.key});

  @override
  Widget build(BuildContext context) =>
      ProfileSection<({bool fullName, bool exactAge})>(
        title: context.l10n.privacy,
        section: 'privacy',
        part: (profile) => profile.privacy,
        builder: (_, privacy, change) => _PrivacyForm(privacy, change),
      );
}

class _PrivacyForm extends StatefulWidget {
  const _PrivacyForm(this.privacy, this.change);

  final ({bool fullName, bool exactAge}) privacy;
  final void Function(Json changes) change;

  @override
  State<_PrivacyForm> createState() => _PrivacyFormState();
}

class _PrivacyFormState extends State<_PrivacyForm> {
  late bool _fullName = widget.privacy.fullName;
  late bool _exactAge = widget.privacy.exactAge;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    Widget toggle(
      String title,
      String text,
      bool value,
      ValueChanged<bool> onChanged,
    ) => SwitchListTile(
      contentPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 6),
      title: Text(title),
      subtitle: Text(text, style: TextStyle(color: context.crush.muted)),
      value: value,
      onChanged: onChanged,
    );
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(20),
      children: [
        Card(
          child: Column(
            children: [
              toggle(l10n.fullName, l10n.fullNameText, _fullName, (value) {
                setState(() => _fullName = value);
                widget.change({'fullName': value});
              }),
              toggle(l10n.exactAge, l10n.exactAgeText, _exactAge, (value) {
                setState(() => _exactAge = value);
                widget.change({'exactAge': value});
              }),
            ],
          ),
        ),
      ],
    );
  }
}
