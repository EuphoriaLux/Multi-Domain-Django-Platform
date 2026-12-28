import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:geolocator_android/geolocator_android.dart';
import 'package:geolocator_apple/geolocator_apple.dart';
import 'package:geolocator_platform_interface/geolocator_platform_interface.dart';

import 'api.dart';

/// The native half in `HuntSensors.kt` and `HuntSensors.swift`.
const _phone = MethodChannel('lu.crush.app/hunt');

/// Where the top of the phone points, in degrees from north. The screen stays
/// on while someone listens: a locked phone finds no station.
const _headings = EventChannel('lu.crush.app/heading');

/// The sound and the buzz when a team has arrived.
Future<void> playArrival() async {
  unawaited(HapticFeedback.vibrate());
  try {
    await _phone.invokeMethod<void>('arrived', 'assets/arrived.mp3');
  } on PlatformException {
    // The screen says it too.
  }
}

enum GuideState {
  /// The member has not turned it on, or has turned it off.
  off,

  /// On, but this phone does not know yet where it is.
  searching,

  on,

  /// The position is too vague for crush.lu.
  weak,

  /// There was a position, but nothing new for a while.
  lost,

  /// The member said no.
  denied,

  /// Only the phone's settings can allow it now.
  blocked,

  /// Location is off for the whole phone.
  disabled,
}

/// Leads the member to a station. The phone sends crush.lu where it is and
/// gets back how far it is and in which direction, or that the team is there.
///
/// Nothing is sent before the member has turned it on, after they turned it
/// off, without a station to reach, or while the app is not on the screen. Once
/// on it stays on for the stations after this one.
class Guide extends ChangeNotifier {
  Guide(
    this.api,
    int eventId, {
    required this.onArrived,
    required this.onOutdated,
  }) : _path = '/api/app/v1/events/$eventId/cache/position/';

  final CrushApi api;
  final String _path;
  final VoidCallback onArrived;

  /// crush.lu wants no positions for this station any more.
  final VoidCallback onOutdated;

  GuideState get state => _state;
  GuideState _state = GuideState.off;

  bool get isOn => _isOn;
  bool _isOn = false;

  /// In metres, from crush.lu.
  int? get distance => _distance;
  int? _distance;

  /// Where the station is, in degrees from north.
  double? get bearing => _bearing;
  double? _bearing;

  /// Where the phone points, or while it has no compass, where it moves to.
  double? get heading => _heading;
  double? _heading;
  bool _hasCompass = false;

  Position? get position => _position;
  Position? _position;

  int? _station;
  bool _isPaused = false;

  /// Counts the ways, so that what belongs to an earlier one is recognised.
  int _way = 0;
  StreamSubscription<Position>? _positions;
  StreamSubscription<Object?>? _compass;
  Timer? _watchdog;
  bool _isSending = false;

  /// While it runs, positions stay on the phone.
  Timer? _rest;

  static const _pause = Duration(seconds: 3);
  static const _backoff = Duration(seconds: 15);
  static const _silence = Duration(seconds: 25);

  /// The station to reach, or null when there is none now.
  void leadTo(int? station) {
    if (station == _station) return;
    _stop();
    _station = station;
    _distance = _bearing = null;
    if (_isOn) _start();
  }

  Future<void> turnOn() async {
    final phone = GeolocatorPlatform.instance;
    final LocationPermission permission;
    try {
      if (!await phone.isLocationServiceEnabled()) {
        return _show(GuideState.disabled);
      }
      final known = await phone.checkPermission();
      permission = known == LocationPermission.denied
          ? await phone.requestPermission()
          : known;
    } on Exception {
      // Two questions at once, or no activity to ask from.
      return _show(GuideState.denied);
    }
    switch (permission) {
      case LocationPermission.whileInUse || LocationPermission.always:
        _isOn = true;
        _show(GuideState.searching);
        _start();
      case LocationPermission.deniedForever:
        _show(GuideState.blocked);
      case LocationPermission.denied || LocationPermission.unableToDetermine:
        _show(GuideState.denied);
    }
  }

  void turnOff() {
    _isOn = false;
    _stop();
    _distance = _bearing = null;
    _position = null;
    _show(GuideState.off);
  }

  Future<void> openSettings() async {
    final phone = GeolocatorPlatform.instance;
    await (_state == GuideState.disabled
        ? phone.openLocationSettings()
        : phone.openAppSettings());
  }

  void pause() {
    _isPaused = true;
    _stop();
  }

  void resume() {
    _isPaused = false;
    if (_isOn) _start();
  }

  bool _isDisposed = false;

  @override
  void dispose() {
    _isDisposed = true;
    _rest?.cancel();
    _stop();
    super.dispose();
  }

  void _show(GuideState state) {
    if (_isDisposed) return;
    _state = state;
    notifyListeners();
  }

  void _start() {
    if (_station == null || _isPaused || _isDisposed || _positions != null) {
      return;
    }
    final way = ++_way;
    _show(GuideState.searching);
    _listen(way);
    _compass = _headings.receiveBroadcastStream().listen((heading) {
      _hasCompass = true;
      _heading = (heading! as num).toDouble();
      notifyListeners();
    }, onError: (_) {});
  }

  void _listen(int way) {
    _positions?.cancel();
    _positions = GeolocatorPlatform.instance
        .getPositionStream(locationSettings: _settings)
        .listen(
          (position) => _onPosition(way, position),
          onError: (Object error) => _onError(way, error),
        );
    _watch(way);
  }

  /// Some phones stop telling without a word. Asking again helps.
  void _watch(int way) {
    _watchdog?.cancel();
    _watchdog = Timer(_silence, () {
      _show(GuideState.lost);
      _listen(way);
    });
  }

  static LocationSettings get _settings => Platform.isIOS
      ? AppleSettings(
          accuracy: LocationAccuracy.best,
          activityType: ActivityType.fitness,
          allowBackgroundLocationUpdates: false,
        )
      : AndroidSettings(
          accuracy: LocationAccuracy.best,
          intervalDuration: const Duration(seconds: 1),
        );

  void _stop() {
    _way++;
    _positions?.cancel();
    _compass?.cancel();
    _watchdog?.cancel();
    _positions = _compass = _watchdog = null;
    _isSending = false;
  }

  void _onError(int way, Object error) {
    if (way != _way) return;
    switch (error) {
      case PermissionDeniedException():
        _isOn = false;
        _stop();
        _show(GuideState.denied);
      case LocationServiceDisabledException():
        _isOn = false;
        _stop();
        _show(GuideState.disabled);
      default:
        // The watchdog asks again.
        _show(GuideState.lost);
    }
  }

  void _onPosition(int way, Position position) {
    if (way != _way) return;
    _watch(way);
    _position = position;
    if (!_hasCompass && position.hasHeading && position.speed > 1) {
      _heading = position.heading;
    }
    notifyListeners();
    _send(way, position);
  }

  Future<void> _send(int way, Position position) async {
    if (_isSending || (_rest?.isActive ?? false)) return;
    _isSending = true;
    _rest = Timer(_pause, () {});
    final Json answer;
    try {
      answer = await api.post(_path, {
        'lat': position.latitude,
        'lng': position.longitude,
        'accuracy': position.accuracy,
        'station_id': _station,
      });
    } on ApiException catch (error) {
      if (way != _way) return;
      _isSending = false;
      if (error.status == 429) {
        _rest?.cancel();
        _rest = Timer(_backoff, () {});
      } else {
        onOutdated();
      }
      return;
    } on OfflineException {
      if (way != _way) return;
      _isSending = false;
      _show(GuideState.lost);
      return;
    }
    if (way != _way) return;
    _isSending = false;
    if (answer['arrived'] == true || answer['unlocked'] == true) {
      onArrived();
      return;
    }
    if (answer['accepted'] != true) return _show(GuideState.weak);
    _distance = (answer['distance_m'] as num?)?.round();
    _bearing = (answer['bearing'] as num?)?.toDouble();
    _show(GuideState.on);
  }
}
