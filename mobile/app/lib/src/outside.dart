import 'package:material_ui/material_ui.dart';
import 'package:share_plus/share_plus.dart';
import 'package:url_launcher/url_launcher.dart';

import 'scope.dart';
import 'widgets.dart';

/// Opens another site, a phone number or an email address. Returns whether an
/// app of this phone took it.
Future<bool> openOutside(Uri uri) async {
  try {
    return await launchUrl(uri, mode: LaunchMode.externalApplication);
  } on Exception {
    return false;
  }
}

/// Offers [text] to the phone's other apps, from the [button] that was tapped.
Future<void> share(BuildContext button, String text) async {
  // Where the sheet points to on an iPad.
  final box = button.findRenderObject()! as RenderBox;
  await SharePlus.instance.share(
    ShareParams(
      text: text,
      sharePositionOrigin: box.localToGlobal(Offset.zero) & box.size,
    ),
  );
}

/// Opens a crush.lu page in the phone's browser, signed in as this member: what
/// begins there can also end there. Returns whether it is open, and says so when
/// it is not.
Future<bool> openInBrowser(BuildContext context, String path) async {
  final session = context.session;
  final isOpen = await attempt(
    context,
    () async => openOutside(await session.signedInPage(path)),
  );
  if (isOpen == false && context.mounted) {
    showMessage(context, context.l10n.somethingWrong);
  }
  return isOpen ?? false;
}

/// In the place of a page that the app has no screen for.
class WebsiteNotice extends StatelessWidget {
  const WebsiteNotice(this.path, {super.key});

  final String path;

  @override
  Widget build(BuildContext context) => Notice(
    icon: Icons.public,
    title: context.l10n.onlyOnWebsite,
    actions: [
      FilledButton(
        onPressed: () => openInBrowser(context, path),
        child: Text(context.l10n.openInBrowser),
      ),
    ],
  );
}
