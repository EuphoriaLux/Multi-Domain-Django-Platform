import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:material_ui/material_ui.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_wkwebview/webview_flutter_wkwebview.dart';

import 'quiz.dart';
import 'scope.dart';
import 'theme.dart';

/// The picture, film or music of a quiz question.
class QuizMediaView extends StatelessWidget {
  const QuizMediaView(this.media, {super.key});

  final QuizMedia media;

  @override
  Widget build(BuildContext context) {
    final origin = Uri.parse(context.session.api.origin);
    final url = origin.resolve(media.url ?? '');
    final child = switch (media) {
      _ when url.scheme != origin.scheme => const _Unavailable(),
      QuizMedia(kind: 'image', isEmbed: false) => _picture(context, '$url'),
      _ => _Player(media, url),
    };
    return ClipRRect(borderRadius: BorderRadius.circular(16), child: child);
  }

  Widget _picture(BuildContext context, String url) => ConstrainedBox(
    constraints: BoxConstraints(
      maxHeight: MediaQuery.sizeOf(context).height * 0.45,
    ),
    child: Image.network(
      url,
      headers: context.session.api.photoHeaders(url),
      fit: BoxFit.contain,
      semanticLabel: media.description.isEmpty
          ? context.l10n.quizMedia
          : media.description,
      errorBuilder: (_, _, _) => const _Unavailable(),
      frameBuilder: (_, child, frame, _) => frame == null
          ? const SizedBox(
              height: 180,
              child: Center(child: CircularProgressIndicator()),
            )
          : child,
    ),
  );
}

class _Unavailable extends StatelessWidget {
  const _Unavailable();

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

/// Films and music play in a small page: the web view has the players, and
/// YouTube and the like only offer theirs there.
class _Player extends StatefulWidget {
  const _Player(this.media, this.url);

  final QuizMedia media;
  final Uri url;

  @override
  State<_Player> createState() => _PlayerState();
}

class _PlayerState extends State<_Player> {
  late final WebViewController _page =
      WebViewController.fromPlatformCreationParams(
        Platform.isIOS
            ? WebKitWebViewControllerCreationParams(
                allowsInlineMediaPlayback: true,
              )
            : const PlatformWebViewControllerCreationParams(),
      );

  @override
  void initState() {
    super.initState();
    unawaited(_open());
  }

  Future<void> _open() async {
    final origin = '${context.session.api.origin}/';
    await _page.setJavaScriptMode(JavaScriptMode.unrestricted);
    await _page.setBackgroundColor(Colors.black);
    await _page.setNavigationDelegate(
      NavigationDelegate(
        // Links in a player must not replace it.
        onNavigationRequest: (request) =>
            request.isMainFrame && request.url != origin
            ? NavigationDecision.prevent
            : NavigationDecision.navigate,
      ),
    );
    if (!mounted) return;
    // YouTube wants to know which site shows the film.
    await _page.loadHtmlString(
      playerPage(widget.media, widget.url),
      baseUrl: origin,
    );
  }

  @override
  void dispose() {
    // Android keeps playing a page that is only taken off the screen.
    unawaited(_page.loadHtmlString('<html></html>'));
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final player = WebViewWidget(controller: _page);
    return widget.media.kind == 'audio'
        ? SizedBox(height: widget.media.isEmbed ? 152 : 64, child: player)
        : AspectRatio(aspectRatio: 16 / 9, child: player);
  }
}

@visibleForTesting
String playerPage(QuizMedia media, Uri url) {
  const escape = HtmlEscape(HtmlEscapeMode.attribute);
  final source = escape.convert('$url');
  final label = escape.convert(media.description);
  final player = switch (media) {
    QuizMedia(isEmbed: true) =>
      '<iframe src="$source" title="$label" '
          'allow="encrypted-media; picture-in-picture" '
          'referrerpolicy="strict-origin-when-cross-origin"></iframe>',
    QuizMedia(kind: 'audio') =>
      '<audio src="$source" aria-label="$label" controls></audio>',
    _ =>
      '<video src="$source" aria-label="$label" controls playsinline></video>',
  };
  return '<!DOCTYPE html><html><head>'
      '<meta name="viewport" content="width=device-width, initial-scale=1">'
      '<style>html,body{margin:0;height:100%;background:#000}'
      'iframe,video,audio{display:block;border:0;width:100%;height:100%}'
      '</style></head><body>$player</body></html>';
}
