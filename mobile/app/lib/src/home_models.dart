import 'api.dart' show Json, listOf, maybe;

/// The JSON of `crush_lu/api_member_app_home.py`.

/// A button that the server describes.
class CardAction {
  CardAction.fromJson(Json json)
    : button = json['button'] as String,
      path = json['path'] as String?,
      send = json['send'] as String?,
      copy = json['copy'] as String?,
      data = json['data'] as Json? ?? const {},
      look = json['look'] as String?,
      isInstead = json['instead'] as bool? ?? false,
      isInBrowser = json['browser'] as bool? ?? false,
      question = maybe(json['question'], ActionQuestion.fromJson);

  final String button;

  /// The crush.lu page it opens, which may be a screen of the app ...
  final String? path;

  /// ... or the address of the API that does it, with what goes along.
  final String? send;
  final Json data;

  /// ... or the words it puts on the clipboard.
  final String? copy;

  /// "main", "second", "quiet" or "danger". Null: the first of several is the
  /// main one.
  final String? look;

  /// [path] takes the place of this screen, so that Back does not lead here.
  final bool isInstead;

  /// [path] is always the page itself, in the phone's browser.
  final bool isInBrowser;

  /// Asked before anything happens.
  final ActionQuestion? question;
}

class ActionQuestion {
  ActionQuestion.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      yes = json['yes'] as String;

  final String title;
  final String text;
  final String yes;
}

/// Something that needs the member, with what they can do about it.
class ActionCard {
  ActionCard.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      tone = json['tone'] as String,
      actions = listOf(json['actions'], CardAction.fromJson);

  final String title;
  final String text;
  final String tone;
  final List<CardAction> actions;
}

/// A line that leads somewhere.
class Link {
  Link.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String?,
      path = json['path'] as String,
      icon = json['icon'] as String?;

  final String title;
  final String? text;
  final String path;
  final String? icon;
}

/// "3 Attended", and the way to them.
class Stat {
  Stat.fromJson(Json json)
    : count = json['count'] as int,
      label = json['label'] as String,
      path = json['path'] as String;

  final int count;
  final String label;
  final String path;
}

/// Who a coach is.
class Coach {
  Coach.fromJson(Json json)
    : name = json['name'] as String,
      photoUrl = json['photoUrl'] as String?,
      languages = (json['languages'] as List).cast<String>(),
      skills = json['skills'] as String? ?? '',
      bio = json['bio'] as String;

  final String name;
  final String? photoUrl;
  final List<String> languages;
  final String skills;
  final String bio;
}

class MyCoach extends Coach {
  MyCoach.fromJson(super.json)
    : title = json['title'] as String,
      text = json['text'] as String,
      contact = json['contact'] as String,
      email = json['email'] as String,
      whatsapp = maybe(json['whatsapp'], CoachWhatsApp.fromJson),
      change = CardAction.fromJson(json['change'] as Json),
      super.fromJson();

  final String title;
  final String text;
  final String contact;
  final String email;
  final CoachWhatsApp? whatsapp;
  final CardAction change;
}

class CoachWhatsApp {
  CoachWhatsApp.fromJson(Json json)
    : button = json['button'] as String,
      text = json['text'] as String,
      url = json['url'] as String;

  final String button;
  final String text;
  final String url;
}

/// The card for the phone's wallet, and the link to share.
class Membership {
  Membership.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      badge = json['badge'] as String?,
      wallet = maybe(json['wallet'], CardAction.fromJson),
      applePass = maybe(json['applePass'], CardAction.fromJson),
      shareButton = (json['referral'] as Json)['button'] as String,
      shareText = (json['referral'] as Json)['text'] as String,
      shareUrl = (json['referral'] as Json)['url'] as String;

  final String title;
  final String text;

  /// "Community Supporter".
  final String? badge;

  /// Google Wallet, on Android.
  final CardAction? wallet;

  /// Apple Wallet, on the iPhone.
  final CardAction? applePass;
  final String shareButton;
  final String shareText;
  final String shareUrl;
}

/// One line behind the bell.
class CrushNotification {
  CrushNotification.fromJson(Json json)
    : id = json['id'] as int,
      title = json['title'] as String,
      body = json['body'] as String,
      path = json['path'] as String?,
      isUnread = json['isUnread'] as bool,
      at = DateTime.parse(json['at'] as String);

  final int id;
  final String title;
  final String body;

  /// Null when there is nothing to open.
  final String? path;
  final bool isUnread;
  final DateTime at;
}

class Notifications {
  Notifications.fromJson(Json json)
    : unread = json['unread'] as int,
      items = listOf(json['items'], CrushNotification.fromJson);

  /// Among all of them, not only [items].
  final int unread;
  final List<CrushNotification> items;
}

/// A coach wants to call to verify the member.
class CallInvite {
  CallInvite.fromJson(Json json)
    : title = json['title'] as String,
      coach = json['with'] as String?,
      when = json['when'] as String?,
      text = json['text'] as String,
      choices = listOf(json['choices'], CallTime.fromJson),
      confirm = json['confirm'] as String,
      otherTimes = json['otherTimes'] as String?,
      isBooked = json['isBooked'] as bool,
      revision = json['revision'] as String;

  final String title;

  /// Who calls and for how long.
  final String? coach;

  /// Once a time is chosen.
  final String? when;
  final String text;
  final List<CallTime> choices;
  final String confirm;

  /// The button to ask for other times, as long as that is possible.
  final String? otherTimes;
  final bool isBooked;

  /// Goes back with the answer: the invitation may have changed by then.
  final String revision;
}

class CallTime {
  CallTime.fromJson(Json json)
    : value = json['value'] as String,
      day = json['day'] as String,
      time = json['time'] as String;

  final String value;
  final String day;
  final String time;
}

/// The form to ask for a different coach.
class CoachChange {
  CoachChange.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      waitingTitle = maybe(json['waiting'], (w) => w['title'] as String),
      waitingText = maybe(json['waiting'], (w) => w['text'] as String) ?? '',
      question = json['question'] as String,
      reasons = [
        for (final reason in (json['reasons'] as List).cast<Json>())
          (reason['value'] as String, reason['label'] as String),
      ],
      note = json['note'] as String,
      noteHelp = json['noteHelp'] as String,
      submit = json['submit'] as String;

  final String title;
  final String text;

  /// Null unless the team has a request already.
  final String? waitingTitle;
  final String waitingText;
  final String question;
  final List<(String value, String label)> reasons;
  final String note;
  final String noteHelp;
  final String submit;
}
