import 'package:flutter/services.dart';
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';

import '../connect_widgets.dart';
import '../profile_models.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'profile_page.dart';

/// The member's three photos, with what a coach said about each.
class PhotosPage extends StatefulWidget {
  const PhotosPage({super.key});

  @override
  State<PhotosPage> createState() => _PhotosPageState();
}

class _PhotosPageState extends State<PhotosPage> {
  final _page = GlobalKey<DataPageState<OwnProfile>>();
  final _busy = <int>{};

  Future<void> _change(int slot) async {
    final source = await showModalBottomSheet<ImageSource>(
      context: context,
      backgroundColor: context.crush.card,
      builder: (context) => SafeArea(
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
          ],
        ),
      ),
    );
    if (source == null || !mounted) return;
    final XFile? photo;
    try {
      photo = await ImagePickerPlatform.instance.getImageFromSource(
        source: source,
        options: const ImagePickerOptions(
          // crush.lu keeps 1200 pixels; this saves the member mobile data.
          maxWidth: 2400,
          maxHeight: 2400,
          imageQuality: 90,
          preferredCameraDevice: CameraDevice.front,
          requestFullMetadata: false,
        ),
      );
    } on PlatformException catch (error) {
      if (!mounted) return;
      showMessage(
        context,
        error.code == 'camera_access_denied'
            ? context.l10n.cameraDenied
            : context.l10n.somethingWrong,
      );
      return;
    }
    if (photo == null || !mounted) return;
    final bytes = await photo.readAsBytes();
    final name = photo.name;
    await _send(
      slot,
      () => context.session.api.upload(
        '/api/app/v1/id/photos/$slot/',
        'photo',
        bytes,
        filename: name,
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
    await _page.currentState?.reload();
    if (mounted) setState(() => _busy.remove(slot));
  }

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: context.l10n.photos,
    body: DataPage<OwnProfile>(
      key: _page,
      load: () => loadProfile(context.session.api),
      builder: (context, profile) => ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(20),
        children: [
          Text(
            context.l10n.photosText,
            style: TextStyle(color: context.crush.muted),
          ),
          const SizedBox(height: 16),
          for (final photo in profile.photos) ...[
            _PhotoCard(
              photo,
              isBusy: _busy.contains(photo.slot),
              onChange: () => _change(photo.slot),
              onRemove: () => _remove(photo.slot),
            ),
            const SizedBox(height: 16),
          ],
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
