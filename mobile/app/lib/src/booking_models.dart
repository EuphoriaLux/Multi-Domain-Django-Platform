import 'api.dart' show Json, listOf, maybe;
import 'models.dart' show CrushEvent;

/// The JSON of `crush_lu/api_member_app_booking.py`. Its texts are ready to
/// show: the server says them exactly as the website does.

/// Where a booking or a payment stands.
class StatusText {
  StatusText.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      tone = json['tone'] as String,
      check = json['check'] as String?;

  final String title;
  final String text;
  final String tone;

  /// The button that asks the payment provider again.
  final String? check;
}

/// How a held place can be paid. Each is the button's text, or null.
class PaymentChoices {
  PaymentChoices.fromJson(Json json)
    : credit = json['credit'] as String?,
      card = json['card'] as String?,
      atDoor = maybe(json['atDoor'], StatusText.fromJson);

  final String? credit;
  final String? card;

  /// While online payment is paused.
  final StatusText? atDoor;
}

/// "Are you still coming?"
class AttendanceQuestion {
  AttendanceQuestion.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      yes = json['yes'] as String,
      no = json['no'] as String;

  final String title;
  final String text;
  final String yes;
  final String no;
}

/// The member's own booking on the event page.
class Seat {
  Seat.fromJson(Json json)
    : card = maybe(json['card'], StatusText.fromJson),
      payment = maybe(json['payment'], PaymentChoices.fromJson),
      attendance = maybe(json['attendance'], AttendanceQuestion.fromJson),
      cancel = json['cancel'] as String?;

  final StatusText? card;
  final PaymentChoices? payment;
  final AttendanceQuestion? attendance;

  /// The text of the cancel button, while cancelling is possible.
  final String? cancel;
}

/// A text and the button to a page that goes with it, if there is one.
class TextWithPage {
  TextWithPage.fromJson(Json json)
    : text = json['text'] as String,
      path = json['path'] as String?,
      button = json['button'] as String?;

  final String text;
  final String? path;
  final String? button;
}

class BookingOption {
  BookingOption.fromJson(Json json)
    : value = json['value'] as String,
      label = json['label'] as String,
      price = json['price'] as String?,
      text = json['text'] as String? ?? '',
      badges = (json['badges'] as List? ?? const []).cast<String>();

  final String value;
  final String label;
  final String? price;
  final String text;
  final List<String> badges;
}

/// One question of the booking form.
class BookingField {
  BookingField.fromJson(Json json)
    : name = json['name'] as String,
      kind = json['kind'] as String,
      label = json['label'] as String,
      value = json['value'] as Object,
      error = json['error'] as String?,
      options = listOf(json['options'] ?? const [], BookingOption.fromJson),
      help = json['help'] as String? ?? '',
      hint = json['hint'] as String? ?? '',
      shownWith = json['shownWith'] as String?,
      min = json['min'] as int? ?? 0,
      max = json['max'] as int? ?? 0;

  final String name;

  /// "choice", "choices", "text", "check" or "range".
  final String kind;
  final String label;

  /// A text, a list of texts, a yes or no, or the two ends of a range. The
  /// answer goes back in the same shape.
  final Object value;
  final String? error;
  final List<BookingOption> options;
  final String help;
  final String hint;

  /// The name of the checkbox that brings this question up.
  final String? shownWith;
  final int min;
  final int max;
}

class BookingSection {
  BookingSection.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      fields = listOf(json['fields'], BookingField.fromJson);

  final String title;
  final String text;
  final List<BookingField> fields;
}

/// What the member is asked before the place is booked.
class BookingForm {
  BookingForm.fromJson(Json json)
    : event = CrushEvent.fromJson(json['event'] as Json),
      title = json['title'] as String,
      price = json['price'] as String?,
      priceNote = json['priceNote'] as String?,
      intro = json['intro'] as String,
      warning = maybe(json['warning'], StatusText.fromJson),
      sections = listOf(json['sections'], BookingSection.fromJson),
      error = json['error'] as String?,
      submit = json['submit'] as String;

  final CrushEvent event;
  final String title;
  final String? price;
  final String? priceNote;
  final String intro;
  final StatusText? warning;
  final List<BookingSection> sections;
  final String? error;
  final String submit;

  Iterable<BookingField> get fields =>
      sections.expand((section) => section.fields);
}

/// What the member booked.
class BookingDone {
  BookingDone.fromJson(Json json)
    : isConfirmed = json['status'] == 'confirmed',
      title = json['title'] as String,
      text = json['text'] as String,
      position = json['position'] as int?,
      menu = maybe(json['menu'], MenuChoice.fromJson),
      payment = maybe(json['payment'], PaymentChoices.fromJson);

  final bool isConfirmed;
  final String title;
  final String text;

  /// The place on the waitlist.
  final int? position;
  final MenuChoice? menu;
  final PaymentChoices? payment;
}

class MenuChoice {
  MenuChoice.fromJson(Json json)
    : title = json['title'] as String,
      choice = json['choice'] as String,
      text = json['text'] as String;

  final String title;
  final String choice;
  final String text;
}

/// What cancelling means for the member's money.
class CancelTerms {
  CancelTerms.fromJson(Json json)
    : event = CrushEvent.fromJson(json['event'] as Json),
      title = json['title'] as String,
      moneyTitle = json['moneyTitle'] as String,
      money = json['money'] as String,
      note = json['note'] as String?,
      policy = maybe(json['policy'], TextWithPage.fromJson),
      question = json['question'] as String,
      yes = json['yes'] as String,
      no = json['no'] as String,
      outcome = json['outcome'] as String;

  final CrushEvent event;
  final String title;
  final String moneyTitle;
  final String money;
  final String? note;
  final TextWithPage? policy;
  final String question;
  final String yes;
  final String no;

  /// Goes back with the answer: the server only cancels on these terms.
  final String outcome;
}
