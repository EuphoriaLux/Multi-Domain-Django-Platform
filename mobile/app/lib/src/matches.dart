import 'api.dart' show Json, listOf, maybe;
import 'connect_models.dart';
import 'models.dart' show EventTime;

/// The JSON of `crush_lu/api_member_app_matches.py`.

/// A match whose chat is open.
class EventMatch {
  EventMatch.fromJson(Json json)
    : id = json['id'] as int,
      member = ConnectMember.fromJson(json['member'] as Json),
      path = json['path'] as String;

  final int id;
  final ConnectMember member;

  /// Its chat: here, or in Crush Connect when both are members there.
  final String path;
}

/// The people who were at an event, to say yes or no to.
class Deck {
  Deck.fromJson(Json json)
    : title = json['title'] as String,
      closesAt = json['closesAt'] == null
          ? null
          : EventTime.parse(json['closesAt'] as String),
      total = json['total'] as int,
      cards = listOf(json['cards'], ConnectMember.fromJson),
      matches = listOf(json['matches'], EventMatch.fromJson);

  final String title;
  final EventTime? closesAt;
  final int total;

  /// Not answered yet.
  final List<ConnectMember> cards;
  final List<EventMatch> matches;
}

/// One line of "My matches".
class MatchRow extends EventMatch {
  MatchRow.fromJson(super.json)
    : event = json['event'] as String,
      note = json['note'] as String?,
      status = json['status'] as String?,
      lastText = maybe(json['lastMessage'], (last) => last['text'] as String),
      lastIsMine =
          maybe(json['lastMessage'], (m) => m['mine'] as bool) ?? false,
      lastAt = maybe(
        json['lastMessage'],
        (last) => DateTime.parse(last['sentAt'] as String),
      ),
      super.fromJson();

  final String event;

  /// What the other member wrote with their request.
  final String? note;

  /// Where a coach is with it. Null once the two can write to each other.
  final String? status;
  final String? lastText;
  final bool lastIsMine;
  final DateTime? lastAt;
}

class MatchList {
  MatchList.fromJson(Json json)
    : received = listOf(json['received'], MatchRow.fromJson),
      active = listOf(json['active'], MatchRow.fromJson),
      sent = listOf(json['sent'], MatchRow.fromJson),
      peopleMet = maybe(json['peopleMet'], (met) => met['count'] as int) ?? 0,
      peoplePath = maybe(json['peopleMet'], (met) => met['path'] as String);

  final List<MatchRow> received;
  final List<MatchRow> active;
  final List<MatchRow> sent;

  /// People both sides confirmed to have met.
  final int peopleMet;
  final String? peoplePath;

  bool get isEmpty => received.isEmpty && active.isEmpty && sent.isEmpty;
}

/// What the other member shares, or why it is missing, and what this one does.
class MatchContact {
  MatchContact.fromJson(Json json)
    : email = json['email'] as String?,
      emailNote = json['emailNote'] as String?,
      phone = json['phone'] as String?,
      phoneNote = json['phoneNote'] as String?,
      whatsapp = json['whatsapp'] as String?,
      sharesEmail = json['sharesEmail'] as bool,
      sharesPhone = json['sharesPhone'] as bool?;

  final String? email;
  final String? emailNote;
  final String? phone;
  final String? phoneNote;
  final String? whatsapp;
  final bool sharesEmail;

  /// Null without a phone number to share.
  final bool? sharesPhone;
}

/// The chat of two members who said yes to each other after an event.
class MatchChat extends ChatPageData {
  MatchChat.fromJson(super.json)
    : id = json['id'] as int,
      event = json['event'] as String,
      partner = ConnectMember.fromJson(json['partner'] as Json),
      contact = maybe(json['contact'], MatchContact.fromJson),
      coach = maybe(json['coachNote'], (note) => note['coach'] as String) ?? '',
      coachNote = maybe(json['coachNote'], (note) => note['text'] as String),
      joinConnectPath = json['joinConnectPath'] as String?,
      maxLength = json['maxLength'] as int,
      safetyPath = json['safetyPath'] as String,
      super.fromJson();

  final int id;
  final String event;
  final ConnectMember partner;

  /// Null while a coach still arranges the match.
  final MatchContact? contact;

  /// The coach who introduced the two.
  final String coach;
  final String? coachNote;
  final String? joinConnectPath;
  final int maxLength;
  final String safetyPath;
}
