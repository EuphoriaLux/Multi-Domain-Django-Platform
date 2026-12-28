import 'dart:async';

import 'package:material_ui/material_ui.dart';
import 'package:video_player/video_player.dart';

import 'dates.dart';
import 'scope.dart';
import 'theme.dart';

/// A picture from the server, as wide as the page allows.
class PictureView extends StatelessWidget {
  const PictureView(this.url, {super.key, required this.label});

  final String url;

  /// What it shows, for who can't see it.
  final String label;

  @override
  Widget build(BuildContext context) => ConstrainedBox(
    constraints: BoxConstraints(
      maxHeight: MediaQuery.sizeOf(context).height * 0.6,
    ),
    child: Image.network(
      url,
      headers: context.session.api.photoHeaders(url),
      fit: BoxFit.contain,
      semanticLabel: label.isEmpty ? null : label,
      errorBuilder: (_, _, _) => const MediaUnavailable(),
      frameBuilder: (_, child, frame, _) =>
          frame == null ? const _Loading() : child,
    ),
  );
}

class _Loading extends StatelessWidget {
  const _Loading();

  @override
  Widget build(BuildContext context) => const SizedBox(
    height: 180,
    child: Center(child: CircularProgressIndicator()),
  );
}

class MediaUnavailable extends StatelessWidget {
  const MediaUnavailable({super.key});

  @override
  Widget build(BuildContext context) => Container(
    height: 96,
    color: context.crush.card,
    alignment: Alignment.center,
    child: Text(
      context.l10n.quizMediaUnavailable,
      style: TextStyle(color: context.crush.muted),
    ),
  );
}

/// Plays a film or a recording of crush.lu.
class MediaPlayer extends StatefulWidget {
  const MediaPlayer(
    this.url, {
    super.key,
    required this.isFilm,
    required this.label,
    this.waits = false,
  });

  final String url;
  final bool isFilm;

  /// Asks for the file only when it is played: there are many on this screen.
  final bool waits;

  /// What it is, for who can't see it.
  final String label;

  @override
  State<MediaPlayer> createState() => _MediaPlayerState();
}

class _MediaPlayerState extends State<MediaPlayer> {
  late final _player = VideoPlayerController.networkUrl(
    Uri.parse(widget.url),
    httpHeaders: context.session.api.photoHeaders(widget.url),
  );
  late bool _isOpening = !widget.waits;
  bool _hasFailed = false;

  @override
  void initState() {
    super.initState();
    if (_isOpening) unawaited(_open());
  }

  Future<void> _open() async {
    try {
      await _player.initialize();
    } on Object {
      // The platform's own errors have no common type.
      if (mounted) setState(() => _hasFailed = true);
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    // Another screen is in front of this one now.
    if (!(ModalRoute.isCurrentOf(context) ?? true) && _player.value.isPlaying) {
      unawaited(_player.pause());
    }
  }

  @override
  void dispose() {
    unawaited(_player.dispose());
    super.dispose();
  }

  Future<void> _openAndPlay() async {
    setState(() => _isOpening = true);
    await _open();
    if (mounted && !_hasFailed) await _player.play();
  }

  void _playOrPause() {
    final state = _player.value;
    if (!_isOpening) {
      _openAndPlay();
    } else if (state.isPlaying) {
      _player.pause();
    } else {
      if (state.isCompleted) _player.seekTo(Duration.zero);
      _player.play();
    }
  }

  @override
  Widget build(BuildContext context) => ValueListenableBuilder(
    valueListenable: _player,
    builder: (context, state, _) {
      if (_hasFailed || state.hasError) return const MediaUnavailable();
      return ColoredBox(
        color: context.crush.card,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (widget.isFilm) _film(state),
            _controls(context, state),
          ],
        ),
      );
    },
  );

  Widget _film(VideoPlayerValue state) => ConstrainedBox(
    constraints: BoxConstraints(
      maxHeight: MediaQuery.sizeOf(context).height * 0.6,
    ),
    child: ColoredBox(
      color: Colors.black,
      child: Center(
        heightFactor: 1,
        child: AspectRatio(
          aspectRatio: state.isInitialized ? state.aspectRatio : 16 / 9,
          child: state.isInitialized
              ? GestureDetector(
                  excludeFromSemantics: true,
                  onTap: _playOrPause,
                  child: VideoPlayer(_player),
                )
              : Center(
                  child: _isOpening
                      ? const CircularProgressIndicator(color: Colors.white)
                      : null,
                ),
        ),
      ),
    ),
  );

  Widget _controls(BuildContext context, VideoPlayerValue state) {
    final l10n = context.l10n;
    final length = state.duration.inMilliseconds.toDouble();
    final now = state.position.inMilliseconds.toDouble().clamp(0.0, length);
    return Semantics(
      container: true,
      label: widget.label,
      child: Row(
        children: [
          IconButton(
            tooltip: state.isPlaying ? l10n.pauseMedia : l10n.playMedia,
            onPressed: state.isInitialized || !_isOpening ? _playOrPause : null,
            icon: Icon(state.isPlaying ? Icons.pause : Icons.play_arrow),
          ),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.end,
              children: [
                Slider(
                  max: length > 0 ? length : 1,
                  value: now,
                  label: countdown(state.position.inSeconds),
                  semanticFormatterCallback: (_) =>
                      countdown(state.position.inSeconds),
                  onChanged: length > 0
                      ? (value) => _player.seekTo(
                          Duration(milliseconds: value.round()),
                        )
                      : null,
                ),
                ExcludeSemantics(
                  child: Text(
                    '${countdown(state.position.inSeconds)} / '
                    '${countdown(state.duration.inSeconds)}',
                    style: TextStyle(fontSize: 13, color: context.crush.muted),
                  ),
                ),
                const SizedBox(height: 8),
              ],
            ),
          ),
          const SizedBox(width: 16),
        ],
      ),
    );
  }
}
