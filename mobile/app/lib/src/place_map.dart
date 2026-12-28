import 'package:flutter_map/flutter_map.dart';
import 'package:latlong2/latlong.dart';
import 'package:material_ui/material_ui.dart';

import 'map_layers.dart';
import 'screen_models.dart';
import 'theme.dart';

/// The stations of a hunt and the teams between them. A tap says which is which.
class PlaceMapView extends StatelessWidget {
  const PlaceMapView(this.map, {super.key});

  final PlaceMapBlock map;

  /// Where a hunt without places begins: Luxembourg City.
  static const _center = LatLng(49.6116, 6.1319);

  @override
  Widget build(BuildContext context) {
    final color = context.crush.accent;
    final points = [for (final place in map.places) _pointOf(place)];
    return SizedBox(
      height: 300,
      child: ClipRRect(
        borderRadius: BorderRadius.circular(20),
        child: FlutterMap(
          options: MapOptions(
            initialCenter: _center,
            initialZoom: 13,
            initialCameraFit: points.isEmpty
                ? null
                : CameraFit.coordinates(
                    coordinates: points,
                    padding: const EdgeInsets.all(36),
                    maxZoom: 16,
                  ),
            minZoom: 3,
            maxZoom: 19,
            backgroundColor: context.crush.card,
            interactionOptions: const InteractionOptions(
              flags: InteractiveFlag.all & ~InteractiveFlag.rotate,
            ),
          ),
          children: [
            const MapTiles(),
            CircleLayer(
              circles: [
                for (final place in map.places)
                  if (place.radius > 0)
                    CircleMarker(
                      point: _pointOf(place),
                      radius: place.radius,
                      useRadiusInMeter: true,
                      color: color.withValues(alpha: 0.12),
                      borderColor: color,
                      borderStrokeWidth: 1,
                    ),
              ],
            ),
            MarkerLayer(
              markers: [
                for (final place in map.places)
                  Marker(
                    point: _pointOf(place),
                    width: 40,
                    height: 40,
                    alignment: Alignment.topCenter,
                    child: _Named(
                      place.name,
                      child: Icon(Icons.location_on, size: 40, color: color),
                    ),
                  ),
                for (final person in map.people)
                  Marker(
                    point: LatLng(person.lat, person.lng),
                    width: 26,
                    height: 26,
                    child: _Named(
                      person.name,
                      child: DecoratedBox(
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: teamColor(person.color),
                          border: Border.all(color: Colors.white, width: 3),
                          boxShadow: const [
                            BoxShadow(blurRadius: 4, color: Colors.black38),
                          ],
                        ),
                      ),
                    ),
                  ),
              ],
            ),
            const MapCredit(),
          ],
        ),
      ),
    );
  }

  static LatLng _pointOf(MapPlace place) => LatLng(place.lat, place.lng);
}

class _Named extends StatelessWidget {
  const _Named(this.name, {required this.child});

  final String name;
  final Widget child;

  @override
  Widget build(BuildContext context) =>
      Tooltip(message: name, triggerMode: TooltipTriggerMode.tap, child: child);
}
