import 'api.dart' show Json, listOf, maybe;
import 'booking_models.dart';
import 'home_models.dart';

/// The JSON of `crush_lu/api_member_app.py`.

class Member {
  Member.fromJson(Json json)
    : firstName = json['firstName'] as String? ?? '',
      displayName = json['displayName'] as String? ?? '',
      verificationStatus = json['verificationStatus'] as String?,
      isCoach = json['isCoach'] as bool? ?? false;

  final String firstName;
  final String displayName;

  /// Null until the member has created a profile.
  final String? verificationStatus;
  final bool isCoach;

  bool get hasUnfinishedProfile =>
      verificationStatus == null || verificationStatus == 'incomplete';
}

class BookingStatus {
  BookingStatus.fromJson(Json json)
    : code = json['code'] as String,
      tone = json['tone'] as String,
      label = json['label'] as String;

  final String code;
  final String tone;
  final String label;
}

/// A moment in Luxembourg. The server writes it with the local offset.
class EventTime {
  EventTime.parse(String text)
    : instant = DateTime.parse(text),
      // The first 19 characters are the date and the time on the clock there.
      clock = DateTime.parse('${text.substring(0, 19)}Z');

  final DateTime instant;

  /// What the clock in Luxembourg shows: for display only.
  final DateTime clock;

  bool get isPast => instant.isBefore(DateTime.now());
}

class CrushEvent {
  CrushEvent.fromJson(Json json)
    : id = json['id'] as int,
      title = json['title'] as String,
      type = json['type'] as String,
      typeLabel = json['typeLabel'] as String,
      startsAt = EventTime.parse(json['startsAt'] as String),
      endsAt = EventTime.parse(json['endsAt'] as String),
      imageUrl = json['imageUrl'] as String?,
      placeName = (json['place'] as Json)['name'] as String,
      address = (json['place'] as Json)['address'] as String?,
      price = json['price'] as String?,
      isCancelled = json['isCancelled'] as bool,
      availability = json['availability'] as String,
      spotsLeft = json['spotsLeft'] as int?,
      booking = json['booking'] == null
          ? null
          : BookingStatus.fromJson(json['booking'] as Json),
      webPath = json['webPath'] as String;

  final int id;
  final String title;
  final String type;
  final String typeLabel;
  final EventTime startsAt;
  final EventTime endsAt;
  final String? imageUrl;
  final String placeName;
  final String? address;

  /// Null for a free event.
  final String? price;
  final bool isCancelled;

  /// "open", "waitlist", "apply" (curated evening) or "closed".
  final String availability;
  final int? spotsLeft;
  final BookingStatus? booking;
  final String webPath;

  static List<CrushEvent> listFromJson(Json json) => [
    for (final item in json['items'] as List) CrushEvent.fromJson(item as Json),
  ];
}

/// A button for a checked-in member: the quiz, the lobby, ...
class EveningAction {
  EveningAction.fromJson(Json json)
    : label = json['label'] as String,
      path = json['path'] as String;

  /// Null in a copy that an older version of the app has saved.
  static List<EveningAction> listFromJson(Object? items) =>
      items == null ? const [] : listOf(items, EveningAction.fromJson);

  final String label;

  /// A page of crush.lu, which may be a screen of the app.
  final String path;
}

/// An event the member is at or was at just now.
class Evening {
  Evening.fromJson(Json json)
    : event = CrushEvent.fromJson(json['event'] as Json),
      isLive = json['isLive'] as bool,
      actions = EveningAction.listFromJson(json['actions']);

  final CrushEvent event;
  final bool isLive;
  final List<EveningAction> actions;
}

class CrushEventDetail {
  CrushEventDetail.fromJson(Json json)
    : event = CrushEvent.fromJson(json),
      description = json['description'] as String,
      minAge = json['minAge'] as int,
      maxAge = json['maxAge'] as int,
      languages = (json['languages'] as List).cast<String>(),
      shareUrl = json['shareUrl'] as String?,
      hasTicket = json['hasTicket'] as bool,
      evening = EveningAction.listFromJson(json['evening']),
      paymentStatus = maybe(json['paymentStatus'], StatusText.fromJson),
      seat = maybe(json['seat'], Seat.fromJson),
      blocked = maybe(json['blocked'], TextWithPage.fromJson);

  final CrushEvent event;
  final String description;
  final int minAge;
  final int maxAge;
  final List<String> languages;

  /// The page of the event, with the member's own invitation code. Null from
  /// a server that is older than this app.
  final String? shareUrl;
  final bool hasTicket;
  final List<EveningAction> evening;

  /// Where an online payment stands, when that needs an explanation.
  final StatusText? paymentStatus;

  /// The member's own booking.
  final Seat? seat;

  /// Why this member cannot book.
  final TextWithPage? blocked;

  /// 18 to 99 is the form's default and says nothing about the event.
  bool get hasAgeRange => minAge > 18 || maxAge < 99;
}

class Booking {
  Booking.fromJson(Json json)
    : event = CrushEvent.fromJson(json['event'] as Json),
      hasTicket = json['hasTicket'] as bool,
      paymentState = json['paymentState'] as String?,
      matches = json['matches'] as String?,
      actions = EveningAction.listFromJson(json['actions']),
      cancel = json['cancel'] as String?;

  final CrushEvent event;
  final bool hasTicket;
  final String? paymentState;

  /// "2 mutual matches", after the event.
  final String? matches;
  final List<EveningAction> actions;

  /// The button to give the place back, as long as that is possible.
  final String? cancel;
}

class Bookings {
  Bookings.fromJson(Json json)
    : upcoming = _list(json['upcoming']),
      past = _list(json['past']),
      matchesPath = json['matchesPath'] as String?;

  final List<Booking> upcoming;
  final List<Booking> past;

  /// "My matches", once there is one.
  final String? matchesPath;

  static List<Booking> _list(Object? items) => [
    for (final item in items! as List) Booking.fromJson(item as Json),
  ];
}

class Ticket {
  Ticket.fromJson(Json json)
    : event = CrushEvent.fromJson(json['event'] as Json),
      number = json['number'] as String,
      name = json['name'] as String,
      checkinUrl = json['checkinUrl'] as String,
      checkedIn = json['checkedIn'] as bool,
      table = json['table'] as int?,
      evening = EveningAction.listFromJson(json['evening']),
      paymentDue = json['paymentDue'] as bool,
      payment = maybe(json['payment'], PaymentChoices.fromJson);

  final CrushEvent event;
  final String number;
  final String name;

  /// The signed address in the QR code; a coach scans it at the door.
  final String checkinUrl;
  final bool checkedIn;
  final int? table;
  final List<EveningAction> evening;
  final bool paymentDue;
  final PaymentChoices? payment;
}

/// Pages of the website that the app opens itself.
class WebTabs {
  WebTabs.fromJson(Json json) : dashboard = json['dashboard'] as String;

  final String dashboard;
}

class Home {
  Home.fromJson(Json json)
    : member = Member.fromJson(json['member'] as Json),
      tabs = WebTabs.fromJson(json['tabs'] as Json),
      unreadNotifications = json['unreadNotifications'] as int,
      connectBadge = json['connectBadge'] as int? ?? 0,
      coachBadge = json['coachBadge'] as int? ?? 0,
      nextBooking = json['nextBooking'] == null
          ? null
          : Booking.fromJson(json['nextBooking'] as Json),
      matchesPath = json['matchesPath'] as String?,
      evenings = listOf(json['evenings'] ?? const [], Evening.fromJson),
      // Null in a copy that an older version of the app has saved.
      cards = listOf(json['cards'] ?? const [], ActionCard.fromJson),
      connect = maybe(json['connect'], ActionCard.fromJson),
      stats = listOf(json['stats'] ?? const [], Stat.fromJson),
      coach = maybe(json['coach'], MyCoach.fromJson),
      membership = maybe(json['membership'], Membership.fromJson),
      links = listOf(json['links'] ?? const [], Link.fromJson);

  final Member member;
  final WebTabs tabs;
  final int unreadNotifications;

  /// Connect requests to answer and chats with new messages.
  final int connectBadge;

  /// Members who wait for this coach.
  final int coachBadge;
  final Booking? nextBooking;

  /// "My matches", once there is one.
  final String? matchesPath;

  /// The latest first.
  final List<Evening> evenings;

  /// What needs the member, the most important first.
  final List<ActionCard> cards;

  /// Where they stand in Crush Connect, when there is something to say.
  final ActionCard? connect;

  /// None for who has no past yet.
  final List<Stat> stats;
  final MyCoach? coach;
  final Membership? membership;

  /// Pages beside the tabs, such as the rewards.
  final List<Link> links;
}
