import 'package:material_ui/material_ui.dart';

import '../links.dart';
import '../server_view.dart';
import '../web_page.dart';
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

  void _replaceWith(Widget page) =>
      Navigator.of(context)
          .pushReplacement(MaterialPageRoute<void>(builder: (_) => page));

  void _goOn(String path) => isHome(path)
      ? goHome(Navigator.of(context))
      : _replaceWith(pageFor(path, signedIn: true));

  @override
  Widget build(BuildContext context) => CrushScaffold(
    title: _title,
    body: ServerView(
      widget.path,
      onTitle: (title) => setState(() => _title = title),
      onMoved: _goOn,
      onNoScreen: () => _replaceWith(WebPage(widget.path)),
    ),
  );
}
