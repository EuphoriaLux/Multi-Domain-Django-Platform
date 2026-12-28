import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';

import 'api.dart' show listOf;
import 'connect_widgets.dart';
import 'files.dart' show ChosenFile;
import 'photos.dart';
import 'profile_models.dart';
import 'scope.dart';
import 'screen_models.dart' show PhotoChoiceBlock;
import 'theme.dart';
import 'widgets.dart';

/// A card for each of the member's photos, to add, change and remove it.
class OwnPhotos extends StatefulWidget {
  const OwnPhotos(this.photos, {super.key, required this.onChanged});

  final List<OwnPhoto> photos;

  /// Loads them again.
  final Future<void> Function() onChanged;

  @override
  State<OwnPhotos> createState() => _OwnPhotosState();
}

class _OwnPhotosState extends State<OwnPhotos> {
  final _busy = <int>{};

  Future<void> _change(int slot) async {
    final source = await _chooseSource(context, _linkedPhotos());
    if (!mounted) return;
    switch (source) {
      case final ImageSource source:
        await _upload(slot, source);
      case final LinkedPhoto photo:
        final api = context.session.api;
        await _send(
          slot,
          () => api.post('/api/app/v1/id/photos/$slot/import/', {
            'accountId': photo.accountId,
          }),
        );
    }
  }

  Future<List<LinkedPhoto>> _linkedPhotos() async {
    try {
      final json = await context.session.api.get(
        '/api/app/v1/id/photos/linked/',
      );
      return listOf(json['photos'], LinkedPhoto.fromJson);
    } on Exception {
      // The phone's own photos are there without them.
      return const [];
    }
  }

  Future<void> _upload(int slot, ImageSource source) async {
    final photo = await _pick(context, source);
    if (photo == null || !mounted) return;
    await _send(
      slot,
      () => context.session.api.upload(
        '/api/app/v1/id/photos/$slot/',
        'photo',
        photo.bytes,
        filename: photo.name,
      ),
    );
  }

  Future<void> _remove(int slot) async {
    final l10n = context.l10n;
    final sure = await confirm(
      context,
      title: l10n.photoRemoveQuestion,
      text: l10n.photoRemoveText,
      yes: l10n.photoRemove,
    );
    if (!sure) return;
    await _send(
      slot,
      () => context.session.api.post('/api/app/v1/id/photos/$slot/remove/'),
    );
  }

  Future<void> _send(int slot, Future<Object?> Function() action) async {
    if (!mounted) return;
    setState(() => _busy.add(slot));
    await attempt(context, action);
    await widget.onChanged();
    if (mounted) setState(() => _busy.remove(slot));
  }

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    spacing: 16,
    children: [
      for (final photo in widget.photos)
        _PhotoCard(
          photo,
          isBusy: _busy.contains(photo.slot),
          onChange: () => _change(photo.slot),
          onRemove: () => _remove(photo.slot),
        ),
    ],
  );
}

/// Asks where the photo comes from: an [ImageSource] or a [LinkedPhoto].
Future<Object?> _chooseSource(
  BuildContext context, [
  Future<List<LinkedPhoto>>? linked,
]) => showModalBottomSheet<Object>(
  context: context,
  backgroundColor: context.crush.card,
  isScrollControlled: true,
  builder: (context) => _Sources(linked),
);

Future<ChosenFile?> _pick(BuildContext context, ImageSource source) async {
  final photo = await pickPhoto(
    context,
    source,
    camera: CameraDevice.front,
    size: 2400,
  );
  if (photo == null) return null;
  return (bytes: await photo.readAsBytes(), name: photo.name);
}

/// One picture, such as that of a coach, and a button to take another one.
class PhotoChoiceView extends StatelessWidget {
  const PhotoChoiceView(this.photo, {super.key, required this.onPhoto});

  final PhotoChoiceBlock photo;

  /// Null while something is being sent.
  final ValueChanged<ChosenFile>? onPhoto;

  static const _size = 96.0;

  Future<void> _change(BuildContext context) async {
    final source = await _chooseSource(context);
    if (source is! ImageSource || !context.mounted) return;
    if (await _pick(context, source) case final chosen?) onPhoto?.call(chosen);
  }

  @override
  Widget build(BuildContext context) {
    final url = photo.url;
    return Row(
      spacing: 16,
      children: [
        ClipOval(
          child: SizedBox.square(
            dimension: _size,
            child: url == null
                ? const PhotoPlaceholder()
                : Image.network(
                    url,
                    headers: context.session.api.photoHeaders(url),
                    fit: BoxFit.cover,
                    semanticLabel: photo.text,
                    errorBuilder: (_, _, _) => const PhotoPlaceholder(),
                  ),
          ),
        ),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (url == null)
                Text(photo.text, style: TextStyle(color: context.crush.muted)),
              OutlinedButton.icon(
                onPressed: onPhoto == null ? null : () => _change(context),
                icon: const Icon(Icons.photo_camera_outlined),
                label: Text(photo.action.button),
              ),
            ],
          ),
        ),
      ],
    );
  }
}

/// Where a photo can come from.
class _Sources extends StatelessWidget {
  const _Sources(this.linked);

  final Future<List<LinkedPhoto>>? linked;

  static ImageProvider _imageAt(Uri url) => switch (url.data) {
    final data? => MemoryImage(data.contentAsBytes()),
    null => NetworkImage('$url'),
  };

  @override
  Widget build(BuildContext context) => SafeArea(
    child: SingleChildScrollView(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          LinkTile(
            Icons.photo_library_outlined,
            context.l10n.photoPick,
            onTap: () => Navigator.pop(context, ImageSource.gallery),
          ),
          LinkTile(
            Icons.photo_camera_outlined,
            context.l10n.photoTake,
            onTap: () => Navigator.pop(context, ImageSource.camera),
          ),
          FutureBuilder(
            future: linked,
            builder: (context, linked) => Column(
              children: [
                for (final photo in linked.data ?? const <LinkedPhoto>[])
                  ListTile(
                    leading: CircleAvatar(
                      foregroundImage: _imageAt(photo.url),
                      onForegroundImageError: (_, _) {},
                      child: const Icon(Icons.person_outline),
                    ),
                    title: Text(context.l10n.photoFrom(photo.name)),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.pop(context, photo),
                  ),
              ],
            ),
          ),
        ],
      ),
    ),
  );
}

class _PhotoCard extends StatelessWidget {
  const _PhotoCard(
    this.photo, {
    required this.isBusy,
    required this.onChange,
    required this.onRemove,
  });

  final OwnPhoto photo;
  final bool isBusy;
  final VoidCallback onChange;
  final VoidCallback onRemove;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final colors = context.crush;
    final isMain = photo.slot == 1;
    final label = isMain ? l10n.mainPhoto : l10n.photoNumber(photo.slot);
    final hasPhoto = photo.photo != null;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 12,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 16,
              children: [
                ClipRRect(
                  borderRadius: BorderRadius.circular(16),
                  child: SizedBox(
                    width: 132,
                    height: 176,
                    child: Stack(
                      fit: StackFit.expand,
                      children: [
                        if (hasPhoto)
                          MemberPhotoView(photo.photo, label: label)
                        else
                          const PhotoPlaceholder(),
                        if (isBusy)
                          const ColoredBox(
                            color: Colors.black45,
                            child: Center(
                              child: CircularProgressIndicator(
                                color: Colors.white,
                              ),
                            ),
                          ),
                      ],
                    ),
                  ),
                ),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 10,
                    children: [
                      Row(
                        spacing: 6,
                        children: [
                          if (isMain)
                            Icon(Icons.star, size: 20, color: colors.warning),
                          Expanded(
                            child: Text(
                              label,
                              style: const TextStyle(
                                fontSize: 17,
                                fontWeight: FontWeight.w600,
                              ),
                            ),
                          ),
                        ],
                      ),
                      if (hasPhoto) ...[
                        OutlinedButton(
                          onPressed: isBusy ? null : onChange,
                          child: Text(l10n.photoChange),
                        ),
                        TextButton(
                          style: TextButton.styleFrom(
                            foregroundColor: colors.danger,
                          ),
                          onPressed: isBusy ? null : onRemove,
                          child: Text(l10n.photoRemove),
                        ),
                      ] else
                        FilledButton(
                          onPressed: isBusy ? null : onChange,
                          child: Text(l10n.photoAdd),
                        ),
                      if (isBusy)
                        Semantics(
                          liveRegion: true,
                          child: Text(
                            l10n.photoUploading,
                            style: TextStyle(fontSize: 13, color: colors.muted),
                          ),
                        ),
                    ],
                  ),
                ),
              ],
            ),
            if (photo.review case final review?) _ReviewNote(review),
          ],
        ),
      ),
    );
  }
}

class _ReviewNote extends StatelessWidget {
  const _ReviewNote(this.review);

  final PhotoReview review;

  @override
  Widget build(BuildContext context) {
    final color = review.replace ? context.crush.warning : context.crush.accent;
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.1),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 4,
        children: [
          Text(
            review.title,
            style: TextStyle(fontWeight: FontWeight.w600, color: color),
          ),
          Text(review.text),
          if (review.note.isNotEmpty)
            Text(
              review.note,
              style: TextStyle(fontSize: 13, color: context.crush.muted),
            ),
        ],
      ),
    );
  }
}
