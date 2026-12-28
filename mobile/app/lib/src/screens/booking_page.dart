import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../booking_models.dart';
import '../dates.dart';
import '../form_view.dart';
import '../models.dart';
import '../payment.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'events_page.dart';

/// Booking a place, joining the waitlist or applying. The server decides
/// which of them it is and what it has to ask.
class BookingPage extends StatefulWidget {
  const BookingPage(this.eventId, {super.key});

  final int eventId;

  @override
  State<BookingPage> createState() => _BookingPageState();
}

class _BookingPageState extends State<BookingPage> {
  late final _path = '/api/app/v1/events/${widget.eventId}/booking/';

  final _answers = FormAnswers();

  /// The form as the server sent it back, with what is wrong in it.
  BookingForm? _corrected;
  BookingDone? _done;
  bool _isSending = false;

  final _formTop = GlobalKey();

  Future<void> _book(BookingForm form) async {
    FocusManager.instance.primaryFocus?.unfocus();
    setState(() => _isSending = true);
    final api = context.session.api;
    final answer = await attempt(
      context,
      () => api.post(_path, _answers.toJson(form.sections)),
    );
    if (!mounted) return;
    setState(() {
      _isSending = false;
      _done = maybe(answer?['done'], BookingDone.fromJson);
      _corrected = maybe(answer?['form'], BookingForm.fromJson);
    });
    final corrected = _corrected;
    if (corrected == null) return;
    showMessage(context, context.l10n.checkAnswers);
    await _answers.showMistake(corrected.sections, _formTop);
  }

  @override
  Widget build(BuildContext context) {
    final done = _done;
    return CrushScaffold(
      title: context.l10n.tabEvents,
      body: done != null
          ? _Done(widget.eventId, done)
          : DataPage<BookingForm>(
              load: () =>
                  context.session.api.fetch(_path, BookingForm.fromJson),
              builder: (context, form) => _content(context, _corrected ?? form),
            ),
    );
  }

  Widget _content(BuildContext context, BookingForm form) {
    final muted = TextStyle(color: context.crush.muted);
    final price = form.price;
    final priceNote = form.priceNote;
    final warning = form.warning;
    final error = form.error;
    return Column(
      children: [
        Expanded(
          // Not a lazy list: a question with a mistake is scrolled to, and one
          // that is far away must exist for that.
          child: SingleChildScrollView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.all(20),
            child: Column(
              key: _formTop,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 16,
              children: [
                BookingHeader(form.title, form.event),
                if (price != null)
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 2,
                    children: [
                      Text(
                        price,
                        style: const TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      if (priceNote != null) Text(priceNote, style: muted),
                    ],
                  ),
                if (form.intro.isNotEmpty) Text(form.intro, style: muted),
                if (warning != null)
                  StatusCard(
                    title: warning.title,
                    text: warning.text,
                    tone: warning.tone,
                  ),
                if (error != null) FormError(error),
                FormSections(
                  form.sections,
                  _answers,
                  onChanged: () => setState(() {}),
                ),
              ],
            ),
          ),
        ),
        ActionBar(
          children: [
            FilledButton(
              onPressed: _isSending ? null : () => _book(form),
              child: Text(form.submit),
            ),
          ],
        ),
      ],
    );
  }
}

/// What the page is about: its headline and the event.
class BookingHeader extends StatelessWidget {
  const BookingHeader(this.title, this.event, {super.key});

  final String title;
  final CrushEvent event;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 10,
    children: [
      Text(title, style: context.headline(28)),
      Text(
        event.title,
        style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600),
      ),
      IconLine(
        Icons.calendar_today_outlined,
        '${context.dayAndClock(event.startsAt)} – '
        '${context.clock(event.endsAt)}',
        strong: true,
      ),
      IconLine(Icons.place_outlined, event.placeName),
    ],
  );
}

class _Done extends StatelessWidget {
  const _Done(this.eventId, this.done);

  final int eventId;
  final BookingDone done;

  @override
  Widget build(BuildContext context) {
    final position = done.position;
    final menu = done.menu;
    final payment = done.payment;
    void backToEvent() => Navigator.pop(context);
    return ListView(
      padding: const EdgeInsets.fromLTRB(20, 32, 20, 20),
      children: [
        Icon(
          position == null ? Icons.check_circle : Icons.schedule,
          size: 64,
          color: position == null
              ? context.crush.success
              : context.crush.warning,
        ),
        const SizedBox(height: 12),
        Text(
          done.title,
          textAlign: TextAlign.center,
          style: context.headline(28),
        ),
        if (position != null) ...[
          const SizedBox(height: 8),
          Text(
            '#$position',
            textAlign: TextAlign.center,
            style: context.headline(34, color: context.crush.warning),
          ),
        ],
        const SizedBox(height: 10),
        Text(
          done.text,
          textAlign: TextAlign.center,
          style: TextStyle(color: context.crush.muted, height: 1.45),
        ),
        const SizedBox(height: 24),
        if (menu != null) ...[
          StatusCard(title: menu.title, text: '${menu.choice}\n\n${menu.text}'),
          const SizedBox(height: 16),
        ],
        if (payment != null) ...[
          PaymentOptions(eventId, payment, onChanged: backToEvent),
          const SizedBox(height: 10),
        ],
        if (done.isConfirmed) ...[
          TicketButton(eventId),
          const SizedBox(height: 10),
        ],
        OutlinedButton(
          onPressed: backToEvent,
          child: Text(context.l10n.viewDetails),
        ),
      ],
    );
  }
}
