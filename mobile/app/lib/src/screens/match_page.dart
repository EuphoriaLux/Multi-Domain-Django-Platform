import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../chat.dart';
import '../connect_widgets.dart';
import '../links.dart';
import '../matches.dart';
import '../safety.dart';
import '../scope.dart';
import '../theme.dart';
import '../web_page.dart' show openOutside;
import '../widgets.dart';
import 'chat_page.dart';
import 'server_page.dart';

/// The chat of a match from an event.
class MatchPage extends StatefulWidget {
  const MatchPage(this.id, {super.key, this.isArranged = false});

  final int id;

  /// Opened from where the match stands: a coach still arranges it, but the
  /// two may write already.
  final bool isArranged;

  @override
  State<MatchPage> createState() => _MatchPageState();
}

class _MatchPageState extends State<MatchPage>
    with ShowsChat<MatchPage, MatchChat> {
  @override
  String get path => '/api/app/v1/matches/${widget.id}/';

  @override
  String get query => widget.isArranged ? '?chat=1' : '';

  @override
  bool get reportsRead => false;

  @override
  MatchChat parse(Json json) => MatchChat.fromJson(json);

  @override
  Widget errorPage(Object error) {
    // Either the two have a Connect chat, or a coach still arranges it.
    if (error case ApiException(:final path?)) {
      final screen = screenFor(path, signedIn: true);
      return screen is ChatPage ? screen : ServerPage(path);
    }
    return CrushScaffold(
      title: '',
      body: error is ApiException && error.status == 404
          ? Notice(title: context.l10n.chatNotFound)
          : ErrorNotice(error, onRetry: thread.open),
    );
  }

  @override
  Widget chatPage(MatchChat chat) {
    final l10n = context.l10n;
    final partner = chat.partner;
    void showDetails() => openScreen(context, _DetailsPage(widget.id));
    return CrushScaffold(
      heading: ChatHeading(
        partner,
        onTap: chat.contact == null ? null : showDetails,
      ),
      actions: [
        SafetyMenu(
          memberId: partner.id,
          name: partner.name,
          source: 'connection',
          sourceId: chat.id,
          onBlocked: () => Navigator.pop(context),
          extra: [
            (
              icon: Icons.health_and_safety_outlined,
              label: l10n.meetSafely,
              onTap: () => openPath(context, chat.safetyPath),
            ),
          ],
        ),
      ],
      body: Column(
        children: [
          if (chat.contact != null)
            Material(
              color: context.crush.bar,
              child: InkWell(
                onTap: showDetails,
                child: Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 16,
                    vertical: 12,
                  ),
                  child: Row(
                    spacing: 10,
                    children: [
                      Icon(
                        Icons.contact_page_outlined,
                        size: 20,
                        color: context.crush.accent,
                      ),
                      Expanded(child: Text(l10n.contactDetails)),
                      const Icon(Icons.chevron_right, size: 20),
                    ],
                  ),
                ),
              ),
            ),
          Expanded(
            child: ChatView(
              thread,
              maxLength: chat.maxLength,
              intro: chat.coachNote == null ? null : _CoachNote(chat),
            ),
          ),
        ],
      ),
    );
  }
}

class _CoachNote extends StatelessWidget {
  const _CoachNote(this.chat);

  final MatchChat chat;

  @override
  Widget build(BuildContext context) => StatusCard(
    title: chat.coach.isEmpty
        ? context.l10n.coachNotePlain
        : context.l10n.coachNoteFrom(chat.coach),
    text: chat.coachNote!,
  );
}

/// Who the match is, how to reach them, and what this member shares.
class _DetailsPage extends StatefulWidget {
  const _DetailsPage(this.id);

  final int id;

  @override
  State<_DetailsPage> createState() => _DetailsPageState();
}

class _DetailsPageState extends State<_DetailsPage> {
  String _name = '';
  MatchContact? _contact;
  bool _saving = false;

  String get _path => '/api/app/v1/matches/${widget.id}/';

  Future<Loaded<MatchChat>> _load() async {
    final chat = await context.session.api.fetch(_path, MatchChat.fromJson);
    if (mounted) {
      setState(() {
        _name = chat.value.partner.name;
        _contact = chat.value.contact;
      });
    }
    return chat;
  }

  Future<void> _share({required bool email, required bool? phone}) async {
    setState(() => _saving = true);
    final answer = await attempt(
      context,
      () => context.session.api.post('${_path}contact/', {
        'email': email,
        'phone': phone ?? false,
      }),
    );
    if (!mounted) return;
    setState(() {
      _saving = false;
      if (answer != null) _contact = MatchContact.fromJson(answer);
    });
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: _name,
    body: DataPage<MatchChat>(load: _load, builder: _content),
  );

  Widget _content(BuildContext context, MatchChat chat) {
    final l10n = context.l10n;
    final partner = chat.partner;
    final contact = _contact ?? chat.contact!;
    return ListView(
      physics: const AlwaysScrollableScrollPhysics(),
      children: [
        if (partner.photos.isNotEmpty) PhotoGallery(partner, height: 340),
        Padding(
          padding: const EdgeInsets.all(20),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            spacing: 20,
            children: [
              MemberFacts(partner),
              if (chat.coachNote != null) _CoachNote(chat),
              _section(l10n.contactOf(partner.name), [
                _ContactTile(
                  Icons.mail_outline,
                  label: l10n.email,
                  value: contact.email,
                  note: contact.emailNote,
                  onTap: () =>
                      openOutside(Uri(scheme: 'mailto', path: contact.email)),
                ),
                _ContactTile(
                  Icons.phone_outlined,
                  label: l10n.phone,
                  value: contact.phone,
                  note: contact.phoneNote,
                  onTap: () => openOutside(
                    Uri(
                      scheme: 'tel',
                      path: contact.phone!.replaceAll(RegExp(r'[^\d+]'), ''),
                    ),
                  ),
                ),
                if (contact.whatsapp case final number?)
                  LinkTile(
                    Icons.chat_outlined,
                    'WhatsApp',
                    onTap: () => openOutside(
                      Uri.https(
                        'wa.me',
                        '/${number.replaceAll(RegExp(r'\D'), '')}',
                      ),
                    ),
                  ),
              ]),
              _section(l10n.yourContact, [
                SwitchListTile(
                  title: Text(l10n.shareEmail(partner.name)),
                  value: contact.sharesEmail,
                  onChanged: _saving
                      ? null
                      : (value) =>
                            _share(email: value, phone: contact.sharesPhone),
                ),
                if (contact.sharesPhone case final sharesPhone?)
                  SwitchListTile(
                    title: Text(l10n.sharePhone(partner.name)),
                    value: sharesPhone,
                    onChanged: _saving
                        ? null
                        : (value) =>
                              _share(email: contact.sharesEmail, phone: value),
                  ),
              ]),
              if (chat.joinConnectPath case final path?)
                PromptCard(
                  title: l10n.joinConnect,
                  text: l10n.joinConnectText,
                  button: l10n.joinConnect,
                  onPressed: () => openPath(context, path),
                ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _section(String title, List<Widget> rows) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 10,
    children: [
      Text(
        title,
        style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w600),
      ),
      Card(child: Column(children: rows)),
    ],
  );
}

/// An address or number to tap, or why there is none.
class _ContactTile extends StatelessWidget {
  const _ContactTile(
    this.icon, {
    required this.label,
    required this.value,
    required this.note,
    required this.onTap,
  });

  final IconData icon;
  final String label;
  final String? value;
  final String? note;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => value == null
      ? ListTile(
          leading: Icon(icon, color: context.crush.muted),
          title: Text(label),
          subtitle: Text(
            note ?? '',
            style: TextStyle(color: context.crush.muted),
          ),
        )
      : LinkTile(icon, value!, text: label, onTap: onTap);
}
