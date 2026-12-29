import 'api.dart' show Json, listOf, maybe;
import 'models.dart' show EventTime;

/// The JSON of `crush_lu/api_member_app_connect.py`.

EventTime? _time(Object? text) =>
    text == null ? null : EventTime.parse(text as String);

/// A step or a link that is a page of the website.
class ConnectStep {
  ConnectStep.fromJson(Json json)
    : title = json['title'] as String? ?? '',
      text = json['text'] as String? ?? '',
      button = json['button'] as String? ?? '',
      path = json['path'] as String;

  final String title;
  final String text;
  final String button;
  final String path;
}

/// What the Connect tab starts with.
class ConnectHome {
  ConnectHome.fromJson(Json json)
    : paused = json['paused'] as bool,
      visible = json['visible'] as bool,
      requests = json['requests'] as int,
      chats = json['chats'] as int,
      unreadChats = json['unreadChats'] as int,
      week = maybe(json['week'], WeekProgress.fromJson),
      photoStep = maybe(json['photoStep'], ConnectStep.fromJson),
      nextStep = maybe(json['nextStep'], ConnectStep.fromJson),
      verification = maybe(json['verification'], ConnectStep.fromJson),
      coachCall = maybe(json['coachCall'], (call) => call['path'] as String),
      coach = maybe<String?>(
        json['coachCall'],
        (call) => call['coach'] as String?,
      ),
      coachNote = json['coachNote'] as String?,
      coachPick = maybe(json['coachPick'], (pick) => pick['path'] as String),
      coachPickAccepted =
          maybe(json['coachPick'], (pick) => pick['accepted'] as bool) ?? false,
      lobby = maybe(json['lobby'], ConnectStep.fromJson),
      lobbyIsRecap =
          maybe(json['lobby'], (lobby) => lobby['recap'] as bool) ?? false,
      peopleMetPath = maybe(
        json['peopleMet'],
        (people) => people['path'] as String,
      ),
      mixPath = json['mixPath'] as String,
      profilePath = json['profilePath'] as String,
      pausePath = json['pausePath'] as String?;

  final bool paused;
  final bool visible;
  final int requests;
  final int chats;
  final int unreadChats;

  /// Null without access to Connect Week: then only requests and chats.
  final WeekProgress? week;

  /// The photo that has to be settled before today's cards.
  final ConnectStep? photoStep;

  /// The next open step of "Unlock Crush Connect".
  final ConnectStep? nextStep;
  final ConnectStep? verification;
  final String? coachCall;
  final String? coach;
  final String? coachNote;
  final String? coachPick;
  final bool coachPickAccepted;
  final ConnectStep? lobby;
  final bool lobbyIsRecap;
  final String? peopleMetPath;
  final String mixPath;
  final String profilePath;
  final String? pausePath;

  int get badge => requests + unreadChats;
}

class WeekProgress {
  WeekProgress.fromJson(Json json)
    : reviewOpen = json['reviewOpen'] as bool,
      step = json['step'] as int?,
      next = json['next'] as String?,
      nextAt = _time(json['nextAt']),
      day = json['day'] as int?,
      days = json['days'] as int,
      done = json['done'] as int,
      total = json['total'] as int;

  final bool reviewOpen;

  /// 1 discover, 2 review, 3 request, 4 chat, 5 coffee.
  final int? step;

  /// What happens at [nextAt]: the review "opens" or "closes", or "waiting"
  /// for an answer ends.
  final String? next;
  final EventTime? nextAt;
  final int? day;
  final int days;
  final int done;
  final int total;
}

class MemberPhoto {
  MemberPhoto.fromJson(Json json)
    : url = json['url'] as String,
      focus = json['focus'] == null
          ? null
          : (
              x: ((json['focus'] as List)[0] as num).toDouble(),
              y: ((json['focus'] as List)[1] as num).toDouble(),
            );

  final String url;

  /// Per cent from the left and the top that must stay visible.
  final ({double x, double y})? focus;
}

class MemberBadge {
  MemberBadge.fromJson(Json json)
    : kind = json['kind'] as String,
      label = json['label'] as String,
      text = json['text'] as String,
      more = (json['more'] as List).cast<String>();

  final String kind;
  final String label;
  final String text;
  final List<String> more;
}

/// Another member, as far as Connect shows them.
class ConnectMember {
  ConnectMember.fromJson(Json json)
    : id = json['id'] as int,
      name = json['name'] as String,
      ageRange = json['ageRange'] as String?,
      photos = listOf(json['photos'], MemberPhoto.fromJson),
      photoReviewed = json['photoReviewed'] as bool? ?? false,
      badge = maybe(json['badge'], MemberBadge.fromJson),
      languages = (json['languages'] as List? ?? const []).cast<String>(),
      interests = (json['interests'] as List? ?? const []).cast<String>(),
      askMeAbout = (json['askMeAbout'] as List? ?? const []).cast<String>(),
      city = json['city'] as String?,
      vibe = json['vibe'] as String?;

  final int id;
  final String name;

  /// Or the age, for who shows it.
  final String? ageRange;
  final List<MemberPhoto> photos;
  final bool photoReviewed;
  final MemberBadge? badge;
  final List<String> languages;
  final List<String> interests;

  /// Those of [interests] they like to be asked about.
  final List<String> askMeAbout;
  final String? city;
  final String? vibe;
}

class WeekQuestion {
  WeekQuestion.fromJson(Json json)
    : id = json['id'] as int,
      text = json['text'] as String;

  final int id;
  final String text;
}

class WeekCard {
  WeekCard.fromJson(Json json)
    : id = json['id'] as int,
      done = json['done'] as bool,
      member = ConnectMember.fromJson(json['member'] as Json),
      questions = listOf(json['questions'], WeekQuestion.fromJson);

  final int id;
  final bool done;
  final ConnectMember member;
  final List<WeekQuestion> questions;
}

class Choice {
  Choice.fromJson(Json json)
    : value = json['value'] as String,
      label = json['label'] as String;

  final String value;
  final String label;

  static List<Choice> listFromJson(Json json) =>
      listOf(json['items'], Choice.fromJson);
}

/// Today's cards. Null when the five days are over and the review is open.
class WeekToday {
  WeekToday.fromJson(Json json)
    : day = json['day'] as int,
      days = json['days'] as int,
      cards = listOf(json['cards'], WeekCard.fromJson),
      feedback = maybe(
        json['feedback'],
        (feedback) => (
          sentiments: listOf(feedback['sentiments'], Choice.fromJson),
          fits: listOf(feedback['fits'], Choice.fromJson),
        ),
      );

  static WeekToday? parse(Json json) =>
      json['reviewOpen'] == true ? null : WeekToday.fromJson(json);

  final int day;
  final int days;
  final List<WeekCard> cards;

  /// The question about the week before, until it is answered.
  final ({List<Choice> sentiments, List<Choice> fits})? feedback;

  int get done => cards.where((card) => card.done).length;
}

class ReviewCard {
  ReviewCard.fromJson(Json json)
    : id = json['id'] as int,
      member = ConnectMember.fromJson(json['member'] as Json),
      suggested = json['suggested'] as bool,
      guesses = listOf(
        json['guesses'],
        (guess) =>
            (text: guess['text'] as String, yes: guess['guess'] as bool?),
      );

  final int id;
  final ConnectMember member;
  final bool suggested;
  final List<({String text, bool? yes})> guesses;
}

class SentRequest {
  SentRequest.fromJson(Json json)
    : memberId = json['memberId'] as int,
      name = json['name'] as String,
      status = json['status'] as String,
      chatId = json['chatId'] as int?;

  final int memberId;
  final String name;

  /// "pending", "accepted", "declined" or "expired".
  final String status;
  final int? chatId;
}

class WeekReview {
  WeekReview.fromJson(Json json)
    : open = json['open'] as bool,
      closesAt = _time(json['closesAt']),
      sent = maybe(json['sent'], SentRequest.fromJson),
      cards = listOf(json['cards'], ReviewCard.fromJson);

  final bool open;
  final EventTime? closesAt;
  final SentRequest? sent;
  final List<ReviewCard> cards;
}

class ConnectRequest {
  ConnectRequest.fromJson(Json json)
    : id = json['id'] as int,
      member = ConnectMember.fromJson(json['member'] as Json),
      answerUntil = _time(json['answerUntil']);

  final int id;
  final ConnectMember member;
  final EventTime? answerUntil;

  static List<ConnectRequest> listFromJson(Json json) =>
      listOf(json['items'], ConnectRequest.fromJson);
}

class ChatSummary {
  ChatSummary.fromJson(Json json)
    : id = json['id'] as int,
      name = json['name'] as String,
      photo = maybe(json['photo'], MemberPhoto.fromJson),
      status = json['status'] as String,
      closesAt = _time(json['closesAt']),
      unread = json['unread'] as int,
      lastText = maybe(
        json['lastMessage'],
        (message) => message['text'] as String,
      ),
      lastIsMine =
          maybe(json['lastMessage'], (message) => message['mine'] as bool) ??
          false,
      lastAt = maybe(
        json['lastMessage'],
        (message) => DateTime.parse(message['sentAt'] as String),
      );

  final int id;
  final String name;
  final MemberPhoto? photo;

  /// "open", "meeting_scheduled", "meeting_confirmed", "expired" or "closed".
  final String status;

  /// Null once the chat has ended.
  final EventTime? closesAt;
  final int unread;
  final String? lastText;
  final bool lastIsMine;
  final DateTime? lastAt;

  static List<ChatSummary> listFromJson(Json json) =>
      listOf(json['items'], ChatSummary.fromJson);
}

class ChatMessage {
  ChatMessage.fromJson(Json json)
    : id = json['id'] as int,
      text = json['text'] as String,
      mine = json['mine'] as bool,
      sentAt = DateTime.parse(json['sent_at'] as String),
      coach = json['coach'] as String?;

  final int id;
  final String text;
  final bool mine;

  /// The name of the coach who wrote it, in the chat of an event match.
  final String? coach;
  final DateTime sentAt;
}

/// Where the two want to meet.
class CoffeePlan {
  CoffeePlan.fromJson(Json json)
    : status = json['status'] as String,
      mine = json['mine'] as bool,
      venueId = json['venueId'] as int?,
      place = json['place'] as String,
      city = json['city'] as String,
      address = json['address'] as String,
      date = DateTime.parse(json['date'] as String),
      time = json['time'] as String,
      confirmedByMe = json['confirmedByMe'] as bool;

  /// "proposed", "accepted" or "confirmed_by_both".
  final String status;

  /// Suggested by this member; the other one agrees.
  final bool mine;
  final int? venueId;
  final String place;
  final String city;
  final String address;
  final DateTime date;

  /// As typed: "18:30" or "evening".
  final String time;
  final bool confirmedByMe;
}

class Venue {
  Venue.fromJson(Json json)
    : id = json['id'] as int,
      name = json['name'] as String,
      city = json['city'] as String,
      address = json['address'] as String;

  final int id;
  final String name;
  final String city;
  final String address;
}

/// A page of messages, and whether the chat is still open.
class ChatPageData {
  ChatPageData.fromJson(Json json)
    : isOpen = json['is_open'] as bool,
      closesLabel = json['closes_label'] as String? ?? '',
      messages = listOf(json['messages'], ChatMessage.fromJson),
      plan = maybe(json['plan'], CoffeePlan.fromJson),
      hasOlder = json['has_older'] as bool? ?? false,
      hasMore = json['has_more'] as bool? ?? false;

  final bool isOpen;

  /// "Closes Sat 15:18"
  final String closesLabel;
  final List<ChatMessage> messages;
  final CoffeePlan? plan;
  final bool hasOlder;
  final bool hasMore;
}

class ConnectChat extends ChatPageData {
  ConnectChat.fromJson(super.json)
    : id = json['id'] as int,
      status = json['status'] as String,
      partner = ConnectMember.fromJson(json['partner'] as Json),
      venues = listOf(json['venues'], Venue.fromJson),
      today = DateTime.parse(json['today'] as String),
      maxLength = json['maxLength'] as int,
      safetyPath = json['safetyPath'] as String,
      super.fromJson();

  final int id;
  final String status;
  final ConnectMember partner;
  final List<Venue> venues;

  /// Today in Luxembourg, the first day for a plan.
  final DateTime today;
  final int maxLength;
  final String safetyPath;
}
