import 'dart:convert';
import 'dart:io';

import 'package:material_ui/material_ui.dart';

import 'scope.dart';
import 'screen_models.dart';
import 'web_page.dart';

/// Prints a guest's ticket at the door. RawBT, an app for Android, knows the
/// printer: it listens on the phone itself, and where it does not answer, the
/// ticket is opened with it.
Future<void> printTicket(PrintedTicket ticket) async {
  final WebSocket printer;
  try {
    printer = await WebSocket.connect('ws://127.0.0.1:40213/')
        .timeout(const Duration(milliseconds: 400));
  } on Exception {
    await openOutside(Uri.parse('rawbt:base64,${ticket.data}'));
    return;
  }
  printer.add(base64Decode(ticket.data));
  await printer.close();
}

/// Turns the printing on this phone on and off.
class TicketPrinterView extends StatelessWidget {
  const TicketPrinterView(this.printer, {super.key, required this.onTest});

  final TicketPrinterBlock printer;

  /// Null while something is being sent.
  final VoidCallback? onTest;

  @override
  Widget build(BuildContext context) {
    final settings = context.session.settings;
    return ListenableBuilder(
      listenable: settings,
      builder: (context, _) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SwitchListTile(
            contentPadding: EdgeInsets.zero,
            title: Text(settings.printsTickets ? printer.on : printer.off),
            value: settings.printsTickets,
            onChanged: settings.setPrintsTickets,
          ),
          OutlinedButton(onPressed: onTest, child: Text(printer.test.button)),
        ],
      ),
    );
  }
}
