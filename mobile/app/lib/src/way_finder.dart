import 'package:flutter_map/flutter_map.dart';
import 'package:intl/intl.dart';
import 'package:latlong2/latlong.dart';
import 'package:material_ui/material_ui.dart';

import 'guide.dart';
import 'hunt.dart';
import 'scope.dart';
import 'theme.dart';
import 'web_page.dart';
import 'widgets.dart';

String guideDistance(BuildContext context, int metres) => metres < 1000
    ? context.l10n.guideMetres(metres)
    : context.l10n.guideKilometres(
        NumberFormat(
          '0.0',
          Localizations.localeOf(context).languageCode,
        ).format(metres / 1000),
      );

/// Switches the location on, then shows how far the station is and where.
class WayFinder extends StatelessWidget {
  const WayFinder(this.guide, {super.key, required this.showsWay});

  final Guide guide;

  /// False when the hunt gives no distance and no direction.
  final bool showsWay;

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: ListenableBuilder(
        listenable: guide,
        builder: (context, _) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 14,
          children: guide.isOn ? _way(context) : _offer(context),
        ),
      ),
    ),
  );

  List<Widget> _offer(BuildContext context) {
    final l10n = context.l10n;
    final problem = switch (guide.state) {
      GuideState.denied => l10n.guideDenied,
      GuideState.blocked => l10n.guideBlocked,
      GuideState.disabled => l10n.guideDisabled,
      _ => null,
    };
    final needsSettings =
        guide.state == GuideState.blocked || guide.state == GuideState.disabled;
    return [
      Text(
        showsWay ? l10n.huntReach : l10n.huntReachHidden,
        style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
      ),
      FilledButton.icon(
        onPressed: guide.turnOn,
        icon: const Icon(Icons.explore_outlined),
        label: Text(
          showsWay ? l10n.guideOn : l10n.guideOnHidden,
          textAlign: TextAlign.center,
        ),
      ),
      if (problem != null)
        Semantics(
          liveRegion: true,
          child: Text(problem, style: TextStyle(color: context.crush.warning)),
        ),
      if (needsSettings)
        OutlinedButton(
          onPressed: guide.openSettings,
          child: Text(l10n.openSettings),
        ),
      Text(
        l10n.guideText,
        style: TextStyle(
          fontSize: 13,
          height: 1.45,
          color: context.crush.muted,
        ),
      ),
    ];
  }

  List<Widget> _way(BuildContext context) {
    final l10n = context.l10n;
    final distance = guide.distance;
    final muted = TextStyle(fontSize: 13, color: context.crush.muted);
    final accuracy = guide.position?.accuracy.round();
    final status = switch (guide.state) {
      GuideState.weak => l10n.guideWeak,
      GuideState.lost => l10n.guideLost,
      GuideState.searching => l10n.guideSearching,
      _ => null,
    };
    return [
      if (showsWay) ...[
        MergeSemantics(
          child: Column(
            children: [
              Text(
                distance == null ? '…' : guideDistance(context, distance),
                style: context
                    .headline(48)
                    .copyWith(
                      fontFeatures: const [FontFeature.tabularFigures()],
                    ),
              ),
              Text(l10n.guideToGo, style: muted),
            ],
          ),
        ),
        Center(
          child: Compass(heading: guide.heading, bearing: guide.bearing),
        ),
        if (guide.heading == null)
          Text(l10n.guideNorthUp, textAlign: TextAlign.center, style: muted),
      ] else
        Text(l10n.huntReachHidden, textAlign: TextAlign.center),
      if (status != null)
        Semantics(
          liveRegion: true,
          child: Text(
            status,
            textAlign: TextAlign.center,
            style: TextStyle(color: context.crush.warning),
          ),
        )
      else if (accuracy != null)
        Text(
          l10n.guideAccuracy(accuracy),
          textAlign: TextAlign.center,
          style: muted,
        ),
      if (showsWay)
        Text(l10n.guideStraight, textAlign: TextAlign.center, style: muted),
      TextButton(onPressed: guide.turnOff, child: Text(l10n.guideOff)),
    ];
  }
}

/// A dial that turns with the phone, with an arrow to the station. Without a
/// [heading] north is up.
class Compass extends StatefulWidget {
  const Compass({super.key, required this.heading, required this.bearing});

  final double? heading;
  final double? bearing;

  @override
  State<Compass> createState() => _CompassState();
}

class _CompassState extends State<Compass> {
  /// In full turns and never set back to 0, or 359° to 1° would turn the
  /// long way round.
  late double _dial = -(widget.heading ?? 0) / 360;
  late double _arrow = _arrowNow;

  double get _arrowNow => ((widget.bearing ?? 0) - (widget.heading ?? 0)) / 360;

  static double _nearest(double from, double to) =>
      to + (from - to).roundToDouble();

  @override
  void didUpdateWidget(Compass old) {
    super.didUpdateWidget(old);
    _dial = _nearest(_dial, -(widget.heading ?? 0) / 360);
    _arrow = _nearest(_arrow, _arrowNow);
  }

  @override
  Widget build(BuildContext context) {
    final color = context.crush.accent;
    final [north, east, south, west] = context.l10n.compassPoints.split(' ');
    const turn = Duration(milliseconds: 200);
    Widget letter(String text, Alignment at, {bool isNorth = false}) => Align(
      alignment: at,
      child: Text(
        text,
        style: TextStyle(
          fontWeight: isNorth ? FontWeight.w800 : FontWeight.w500,
          color: isNorth ? context.crush.danger : context.crush.muted,
        ),
      ),
    );
    return ExcludeSemantics(
      child: MediaQuery.withNoTextScaling(
        child: SizedBox.square(
          dimension: 168,
          child: Stack(
            alignment: Alignment.center,
            children: [
              AnimatedRotation(
                turns: _dial,
                duration: turn,
                child: Container(
                  padding: const EdgeInsets.all(8),
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: color.withValues(alpha: 0.07),
                    border: Border.all(
                      color: color.withValues(alpha: 0.35),
                      width: 2,
                    ),
                  ),
                  child: Stack(
                    children: [
                      letter(north, Alignment.topCenter, isNorth: true),
                      letter(east, Alignment.centerRight),
                      letter(south, Alignment.bottomCenter),
                      letter(west, Alignment.centerLeft),
                    ],
                  ),
                ),
              ),
              if (widget.bearing != null)
                AnimatedRotation(
                  turns: _arrow,
                  duration: turn,
                  child: Icon(Icons.navigation, size: 84, color: color),
                ),
            ],
          ),
        ),
      ),
    );
  }
}

/// The way on a map: the stations behind the team, the one to reach, and where
/// the phone is.
class HuntMapView extends StatefulWidget {
  const HuntMapView(this.map, this.guide, {super.key, this.onLarge});

  final HuntMap map;
  final Guide guide;

  /// Opens the map over the whole screen.
  final VoidCallback? onLarge;

  /// Tests have no network.
  @visibleForTesting
  static TileProvider Function()? tiles;

  @override
  State<HuntMapView> createState() => _HuntMapViewState();
}

class _HuntMapViewState extends State<HuntMapView> {
  final _controller = MapController();
  bool _hasMoved = false;
  bool _isReady = false;

  LatLng get _target => _point(widget.map.target);

  static LatLng _point(Place place) => LatLng(place.lat, place.lng);

  LatLng? get _self {
    final position = widget.guide.position;
    return position == null
        ? null
        : LatLng(position.latitude, position.longitude);
  }

  @override
  void initState() {
    super.initState();
    widget.guide.addListener(_showBoth);
  }

  @override
  void dispose() {
    widget.guide.removeListener(_showBoth);
    _controller.dispose();
    super.dispose();
  }

  /// The first position brings both ends of the way into view. After that the
  /// map is the member's to move.
  void _showBoth() {
    if (!mounted) return;
    final self = _self;
    if (self != null && !_hasMoved && _isReady) {
      _hasMoved = true;
      _controller.fitCamera(_fit(self));
    }
  }

  CameraFit _fit(LatLng self) => CameraFit.coordinates(
    coordinates: [self, _target],
    padding: const EdgeInsets.all(48),
    maxZoom: 18,
  );

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final color = context.crush.accent;
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final self = _self;
    return Stack(
      children: [
        FlutterMap(
          mapController: _controller,
          options: MapOptions(
            initialCenter: _target,
            initialZoom: 16,
            initialCameraFit: self == null ? null : _fit(self),
            minZoom: 3,
            maxZoom: 19,
            backgroundColor: context.crush.card,
            interactionOptions: const InteractionOptions(
              flags: InteractiveFlag.all & ~InteractiveFlag.rotate,
            ),
            onMapReady: () {
              _isReady = true;
              _hasMoved = self != null;
            },
            onPositionChanged: (_, byHand) => _hasMoved |= byHand,
          ),
          children: [
            TileLayer(
              urlTemplate: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
              userAgentPackageName: 'lu.crush.app',
              tileBuilder: isDark ? darkModeTileBuilder : null,
              tileProvider: HuntMapView.tiles?.call(),
            ),
            CircleLayer(
              circles: [
                CircleMarker(
                  point: _target,
                  radius: widget.map.radius.toDouble(),
                  useRadiusInMeter: true,
                  color: color.withValues(alpha: 0.18),
                  borderColor: color,
                  borderStrokeWidth: 2,
                ),
              ],
            ),
            if (widget.map.trail.isNotEmpty)
              PolylineLayer(
                polylines: [
                  Polyline(
                    points: [
                      for (final place in widget.map.trail) _point(place),
                      _target,
                    ],
                    strokeWidth: 3,
                    color: color.withValues(alpha: 0.6),
                    pattern: const StrokePattern.dotted(),
                  ),
                ],
              ),
            MarkerLayer(
              markers: [
                for (final place in widget.map.trail)
                  Marker(
                    point: _point(place),
                    width: 26,
                    height: 26,
                    child: Icon(
                      Icons.check_circle,
                      size: 26,
                      color: context.crush.success,
                    ),
                  ),
                Marker(
                  point: _target,
                  width: 44,
                  height: 44,
                  alignment: Alignment.topCenter,
                  child: Icon(
                    Icons.location_on,
                    size: 44,
                    color: color,
                    semanticLabel: l10n.mapStation,
                  ),
                ),
              ],
            ),
            ListenableBuilder(
              listenable: widget.guide,
              builder: (context, _) => switch (_self) {
                final self? => _Self(self, widget.guide),
                null => const SizedBox.shrink(),
              },
            ),
            SimpleAttributionLayer.singleLink(
              text: '© OpenStreetMap contributors',
              backgroundColor: context.crush.card.withValues(alpha: 0.85),
              foregroundColor: context.crush.text,
              textStyle: const TextStyle(fontSize: 11),
              onTap: () => openOutside(
                Uri.parse('https://www.openstreetmap.org/copyright'),
              ),
            ),
          ],
        ),
        PositionedDirectional(
          top: 8,
          end: 8,
          child: ListenableBuilder(
            listenable: widget.guide,
            builder: (context, _) => Column(
              spacing: 8,
              children: [
                if (widget.onLarge != null)
                  IconButton.filledTonal(
                    onPressed: widget.onLarge,
                    icon: const Icon(Icons.fullscreen),
                    tooltip: l10n.mapLarge,
                  ),
                if (_self case final self?)
                  IconButton.filledTonal(
                    onPressed: () => _controller.move(self, 17),
                    icon: const Icon(Icons.my_location),
                    tooltip: l10n.mapMe,
                  ),
              ],
            ),
          ),
        ),
      ],
    );
  }
}

/// Where the phone is, how sure it is of that, and where it points.
class _Self extends StatelessWidget {
  const _Self(this.point, this.guide);

  final LatLng point;
  final Guide guide;

  static const _blue = Color(0xFF2563EB);

  @override
  Widget build(BuildContext context) {
    final heading = guide.heading;
    return Stack(
      children: [
        CircleLayer(
          circles: [
            CircleMarker(
              point: point,
              radius: guide.position!.accuracy,
              useRadiusInMeter: true,
              color: _blue.withValues(alpha: 0.12),
            ),
          ],
        ),
        MarkerLayer(
          markers: [
            Marker(
              point: point,
              width: 30,
              height: 30,
              child: Semantics(
                label: context.l10n.mapYou,
                child: Transform.rotate(
                  angle: degToRadian(heading ?? 0),
                  child: DecoratedBox(
                    decoration: const BoxDecoration(
                      color: Colors.white,
                      shape: BoxShape.circle,
                      boxShadow: [
                        BoxShadow(blurRadius: 4, color: Colors.black38),
                      ],
                    ),
                    child: Icon(
                      heading == null ? Icons.circle : Icons.navigation,
                      size: 20,
                      color: _blue,
                    ),
                  ),
                ),
              ),
            ),
          ],
        ),
      ],
    );
  }
}

/// The map over the whole screen, with the distance below it.
class LargeMapPage extends StatelessWidget {
  const LargeMapPage(this.name, this.map, this.guide, {super.key});

  final String name;
  final HuntMap map;
  final Guide guide;

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: name,
    body: Column(
      children: [
        Expanded(child: HuntMapView(map, guide)),
        ListenableBuilder(
          listenable: guide,
          builder: (context, _) => switch (guide.distance) {
            final distance? => SafeArea(
              top: false,
              child: Padding(
                padding: const EdgeInsets.all(14),
                child: Text(
                  '${guideDistance(context, distance)} '
                  '${context.l10n.guideToGo}',
                  style: context.headline(24),
                ),
              ),
            ),
            null => const SizedBox.shrink(),
          },
        ),
      ],
    ),
  );
}
