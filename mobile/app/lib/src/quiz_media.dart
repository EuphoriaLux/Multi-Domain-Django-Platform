import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:material_ui/material_ui.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_wkwebview/webview_flutter_wkwebview.dart';

import 'media_view.dart';
import 'quiz.dart';
import 'scope.dart';

/// The picture, film or music of a quiz question.
class QuizMediaView extends StatelessWidget {
  const QuizMediaView(this.media, {super.key});

  final QuizMedia media;

  @override
  Widget build(BuildContext context) {
    final origin = Uri.parse(context.session.api.origin);
    final url = origin.resolve(media.url ?? '');
    final label = media.description.isEmpty
        ? context.l10n.quizMedia
        : media.description;
    final child = switch (media) {
      _ when url.scheme != origin.scheme => const MediaUnavailable(),
      QuizMedia(isEmbed: true) => _Embed(media, url),
      QuizMedia(kind: 'image') => PictureView('$url', label: label),
      _ => MediaPlayer('$url', isFilm: media.kind != 'audio', label: label),
    };
    return ClipRRect(borderRadius: BorderRadius.circular(16), child: child);
  }
}

/// YouTube and the like only offer their players on a page.
class _Embed extends StatefulWidget {
  const _Embed(this.media, this.url);

  final QuizMedia media;
  final Uri url;

  @override
  State<_Embed> createState() => _EmbedState();
}

class _EmbedState extends State<_Embed> {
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
        ? SizedBox(height: 152, child: player)
        : AspectRatio(aspectRatio: 16 / 9, child: player);
  }
}

@visibleForTesting
String playerPage(QuizMedia media, Uri url) {
  const escape = HtmlEscape(HtmlEscapeMode.attribute);
  return '<!DOCTYPE html><html><head>'
      '<meta name="viewport" content="width=device-width, initial-scale=1">'
      '<style>html,body{margin:0;height:100%;background:#000}'
      'iframe{display:block;border:0;width:100%;height:100%}'
      '</style></head><body>'
      '<iframe src="${escape.convert('$url')}" '
      'title="${escape.convert(media.description)}" '
      'allow="encrypted-media; picture-in-picture" '
      'referrerpolicy="strict-origin-when-cross-origin"></iframe>'
      '</body></html>';
}
