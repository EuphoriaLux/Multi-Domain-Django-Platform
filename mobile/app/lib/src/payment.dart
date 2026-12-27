import 'dart:async';

import 'package:material_ui/material_ui.dart';
import 'package:url_launcher/url_launcher.dart';

import 'booking_models.dart';
import 'scope.dart';
import 'web_page.dart';
import 'widgets.dart';

String _eventApi(int eventId) => '/api/app/v1/events/$eventId';

/// Asks the payment provider whether the money has arrived and says what it
/// answered.
Future<void> checkPayment(BuildContext context, int eventId) async {
  final session = context.session;
  final answer = await attempt(
    context,
    () => session.api.post('${_eventApi(eventId)}/payment-check/'),
  );
  if (answer?['message'] case final String message when context.mounted) {
    showMessage(context, message);
  }
}

/// The ways to pay for a held place.
///
/// Paying happens on a page: the payment provider's, in the phone's browser,
/// or crush.lu's own. When the member is back from the browser, this asks
/// whether the payment arrived.
class PaymentOptions extends StatefulWidget {
  const PaymentOptions(
    this.eventId,
    this.choices, {
    super.key,
    required this.onChanged,
  });

  final int eventId;
  final PaymentChoices choices;

  /// Something about the payment may be different now.
  final VoidCallback onChanged;

  @override
  State<PaymentOptions> createState() => _PaymentOptionsState();
}

class _PaymentOptionsState extends State<PaymentOptions> {
  late final AppLifecycleListener _lifecycle;
  bool _isBusy = false;

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(onShow: _backInTheApp);
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    super.dispose();
  }

  Future<void> _backInTheApp() async {
    final openPayments = context.session.openPayments;
    if (_isBusy || !openPayments.contains(widget.eventId)) return;
    setState(() => _isBusy = true);
    await checkPayment(context, widget.eventId);
    // Not earlier: the link back from the payment page arrives meanwhile, and
    // the app must still know that it belongs to this payment.
    openPayments.remove(widget.eventId);
    if (!mounted) return;
    setState(() => _isBusy = false);
    widget.onChanged();
  }

  Future<void> _pay(String method) async {
    setState(() => _isBusy = true);
    await _openPayment(method);
    if (mounted) setState(() => _isBusy = false);
  }

  Future<void> _openPayment(String method) async {
    final session = context.session;
    final answer = await attempt(
      context,
      () => session.api.post('${_eventApi(widget.eventId)}/pay/', {
        'payment_method': method,
      }),
    );
    if (!mounted) return;
    if (answer?['message'] case final String message) {
      showMessage(context, message);
    }
    final url = answer?['url'];
    // Refused, or nothing left to pay: the event says what is true now.
    if (url is! String) return widget.onChanged();
    if (url.startsWith('${session.api.origin}/')) {
      await openWebPage(context, url.substring(session.api.origin.length));
      return;
    }
    session.openPayments.add(widget.eventId);
    final isOpen = await _openBrowser(Uri.parse(url));
    if (!isOpen && mounted) {
      session.openPayments.remove(widget.eventId);
      showMessage(context, context.l10n.somethingWrong);
    }
  }

  static Future<bool> _openBrowser(Uri url) async {
    try {
      return await launchUrl(url, mode: LaunchMode.externalApplication);
    } on Exception {
      return false;
    }
  }

  @override
  Widget build(BuildContext context) {
    final choices = widget.choices;
    final credit = choices.credit;
    final card = choices.card;
    final atDoor = choices.atDoor;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: 10,
      children: [
        if (credit != null)
          FilledButton(
            onPressed: _isBusy ? null : () => _pay('credit'),
            child: Text(credit, textAlign: TextAlign.center),
          ),
        if (card != null)
          credit == null
              ? FilledButton(
                  onPressed: _isBusy ? null : () => _pay('card'),
                  child: Text(card, textAlign: TextAlign.center),
                )
              : OutlinedButton(
                  onPressed: _isBusy ? null : () => _pay('card'),
                  child: Text(card, textAlign: TextAlign.center),
                ),
        if (atDoor != null) ...[
          Text(
            atDoor.title,
            style: const TextStyle(fontWeight: FontWeight.w700),
          ),
          Text(atDoor.text),
        ],
      ],
    );
  }
}
