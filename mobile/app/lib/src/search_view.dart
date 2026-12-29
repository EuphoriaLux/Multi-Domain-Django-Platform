import 'package:material_ui/material_ui.dart';

import 'screen_models.dart';
import 'theme.dart';

/// A long list with a field that looks through it on the phone, so that a name
/// is found at once, also while the network is slow.
class SearchView extends StatefulWidget {
  const SearchView(this.search, {super.key, required this.builder});

  final SearchBlock search;

  /// Draws an item.
  final Widget Function(Block block) builder;

  @override
  State<SearchView> createState() => _SearchViewState();
}

class _SearchViewState extends State<SearchView> {
  var _words = const <String>[];
  bool _onlyOpen = false;

  void _look(String text) =>
      setState(() => _words = text.toLowerCase().split(RegExp(r'\s+')));

  @override
  Widget build(BuildContext context) {
    final search = widget.search;
    final found = [
      for (final item in search.items)
        if ((item.isOpen || !_onlyOpen) && _words.every(item.words.contains))
          item.block,
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 12,
      children: [
        TextField(
          onChanged: _look,
          autocorrect: false,
          textInputAction: TextInputAction.search,
          decoration: InputDecoration(
            prefixIcon: const Icon(Icons.search),
            labelText: search.hint,
          ),
        ),
        CheckboxListTile(
          contentPadding: EdgeInsets.zero,
          controlAffinity: ListTileControlAffinity.leading,
          title: Text(search.only),
          value: _onlyOpen,
          onChanged: (isOn) => setState(() => _onlyOpen = isOn ?? false),
        ),
        for (final block in found) widget.builder(block),
        if (found.isEmpty)
          Text(search.nothing, style: TextStyle(color: context.crush.muted)),
      ],
    );
  }
}
