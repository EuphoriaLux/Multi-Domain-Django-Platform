import 'package:material_ui/material_ui.dart';

import '../own_photos.dart';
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
          OwnPhotos(
            profile.photos,
            onChanged: () async => _page.currentState?.reload(),
          ),
        ],
      ),
    ),
  );
}
