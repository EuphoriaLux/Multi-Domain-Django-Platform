import 'package:file_selector_platform_interface/file_selector_platform_interface.dart';
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'form_models.dart';
import 'scope.dart';
import 'theme.dart';
import 'widgets.dart';

/// A file that is ready to be sent, among the answers to the server's questions.
typedef ChosenFile = ({Uint8List bytes, String name});

/// The question for a file of the phone.
class FileField extends StatelessWidget {
  const FileField(
    this.field, {
    super.key,
    required this.value,
    required this.onChanged,
  });

  final FormQuestion field;

  /// Null before the member has chosen one.
  final ChosenFile? value;
  final ValueChanged<Object> onChanged;

  /// How iPhones name the kinds of files.
  static const _appleTypes = {
    'image': 'public.image',
    'video': 'public.movie',
    'audio': 'public.audio',
  };

  Future<void> _choose(BuildContext context) async {
    try {
      final file = await FileSelectorPlatform.instance.openFile(
        acceptedTypeGroups: [
          XTypeGroup(
            mimeTypes: [for (final type in field.types) '$type/*'],
            uniformTypeIdentifiers: [
              for (final type in field.types) ?_appleTypes[type],
            ],
          ),
        ],
      );
      if (file == null) return;
      // Before it is read: a film may be larger than the phone's memory.
      if (await file.length() > field.max) {
        if (context.mounted) showMessage(context, field.tooLarge);
        return;
      }
      onChanged((bytes: await file.readAsBytes(), name: file.name));
    } on PlatformException {
      if (context.mounted) showMessage(context, context.l10n.somethingWrong);
    }
  }

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    spacing: 8,
    children: [
      if (value case final file?) ...[
        ClipRRect(
          borderRadius: BorderRadius.circular(16),
          child: Image.memory(
            file.bytes,
            height: 160,
            fit: BoxFit.contain,
            excludeFromSemantics: true,
            // A film or a recording has no preview.
            errorBuilder: (_, _, _) => const SizedBox.shrink(),
          ),
        ),
        Row(
          children: [
            Expanded(
              child: Text(
                '${file.name} · ${_size(file.bytes.length)}',
                style: TextStyle(color: context.crush.muted),
              ),
            ),
            IconButton(
              tooltip: MaterialLocalizations.of(context).deleteButtonTooltip,
              onPressed: () => onChanged(''),
              icon: const Icon(Icons.close),
            ),
          ],
        ),
      ],
      OutlinedButton.icon(
        onPressed: () => _choose(context),
        icon: const Icon(Icons.upload_outlined),
        label: Text(field.label),
      ),
    ],
  );

  static String _size(int bytes) => bytes < 1024 * 1024
      ? '${(bytes / 1024).ceil()} KB'
      : '${(bytes / (1024 * 1024)).toStringAsFixed(1)} MB';
}
