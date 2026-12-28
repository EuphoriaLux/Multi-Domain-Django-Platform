import 'package:material_ui/material_ui.dart';

import '../links.dart';
import '../outside.dart';
import '../server_view.dart';
import '../widgets.dart';

/// A screen that the server describes. [path] is its address on the website.
class ServerPage extends StatefulWidget {
  const ServerPage(this.path, {super.key});

  final String path;

  @override
  State<ServerPage> createState() => _ServerPageState();
}

class _ServerPageState extends State<ServerPage> {
  String _title = '';

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: _title,
    body: ServerView(
      widget.path,
      onTitle: (title) => setState(() => _title = title),
      onMoved: (path) => replaceWithPath(context, path),
      onNoScreen: _openWebsite,
    ),
  );

  /// The phone's browser has the page. This one was only on the way there.
  void _openWebsite() {
    final navigator = Navigator.of(context)..pop();
    openInBrowser(navigator.context, widget.path);
  }
}
