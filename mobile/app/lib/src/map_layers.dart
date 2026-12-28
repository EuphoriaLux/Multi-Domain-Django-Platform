import 'package:flutter_map/flutter_map.dart';
import 'package:material_ui/material_ui.dart';

import 'theme.dart';
import 'web_page.dart';

/// What every map of the app is made of.

/// The streets, darker in the dark theme.
class MapTiles extends StatelessWidget {
  const MapTiles({super.key});

  /// Tests have no network.
  @visibleForTesting
  static TileProvider Function()? provider;

  @override
  Widget build(BuildContext context) => TileLayer(
    urlTemplate: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    userAgentPackageName: 'lu.crush.app',
    tileBuilder: Theme.of(context).brightness == Brightness.dark
        ? darkModeTileBuilder
        : null,
    tileProvider: provider?.call(),
  );
}

/// Who drew the streets. OpenStreetMap asks for it on every map.
class MapCredit extends StatelessWidget {
  const MapCredit({super.key});

  @override
  Widget build(BuildContext context) => SimpleAttributionLayer.singleLink(
    text: '© OpenStreetMap contributors',
    backgroundColor: context.crush.card.withValues(alpha: 0.85),
    foregroundColor: context.crush.text,
    textStyle: const TextStyle(fontSize: 11),
    onTap: () =>
        openOutside(Uri.parse('https://www.openstreetmap.org/copyright')),
  );
}
