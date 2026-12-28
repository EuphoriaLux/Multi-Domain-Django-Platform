import 'package:flutter/services.dart';
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';
import 'package:material_ui/material_ui.dart';

import 'scope.dart';
import 'widgets.dart';

/// A photo that is ready to be sent.
typedef ChosenPhoto = ({Uint8List bytes, String name});

/// A photo from the camera or the phone's pictures, at most [size] pixels wide
/// and high: crush.lu keeps 1200, and this saves the member mobile data. Null
/// when the member changed their mind, or when it did not work and a message
/// says why.
Future<XFile?> pickPhoto(
  BuildContext context,
  ImageSource source, {
  required CameraDevice camera,
  required double size,
}) async {
  try {
    return await ImagePickerPlatform.instance.getImageFromSource(
      source: source,
      options: ImagePickerOptions(
        maxWidth: size,
        maxHeight: size,
        imageQuality: 90,
        preferredCameraDevice: camera,
        requestFullMetadata: false,
      ),
    );
  } on PlatformException catch (error) {
    if (!context.mounted) return null;
    showMessage(
      context,
      error.code == 'camera_access_denied'
          ? context.l10n.cameraDenied
          : context.l10n.somethingWrong,
    );
    return null;
  }
}
