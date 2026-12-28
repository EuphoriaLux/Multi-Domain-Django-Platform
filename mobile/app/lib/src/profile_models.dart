import 'api.dart' show Json, listOf, maybe;
import 'connect_models.dart' show MemberBadge, MemberPhoto;

/// The JSON of `crush_lu/api_member_app_id.py`.

/// A button that leads to a crush.lu path.
class StepAction {
  StepAction.fromJson(Json json)
    : button = json['button'] as String,
      path = json['path'] as String;

  final String button;
  final String path;
}

class NextStep extends StepAction {
  NextStep.fromJson(super.json)
    : title = json['title'] as String,
      text = json['text'] as String,
      super.fromJson();

  final String title;
  final String text;
}

/// One of the four verification checks.
class IdCheck {
  IdCheck.fromJson(Json json)
    : key = json['key'] as String,
      title = json['title'] as String,
      complete = json['complete'] as bool,
      text = json['text'] as String,
      action = maybe(json['action'], StepAction.fromJson);

  /// "luxid", "voice", "video" or "met".
  final String key;
  final String title;
  final bool complete;
  final String text;
  final StepAction? action;
}

class UnlockStep {
  UnlockStep.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      complete = json['complete'] as bool,
      action = maybe(json['action'], StepAction.fromJson);

  final String title;
  final String text;
  final bool complete;

  /// Only the next open step has one.
  final StepAction? action;
}

class UnlockPart {
  UnlockPart.fromJson(Json json)
    : title = json['title'] as String,
      steps = listOf(json['steps'], UnlockStep.fromJson),
      milestone = json['milestone'] as String,
      reached = json['reached'] as bool;

  final String title;
  final List<UnlockStep> steps;
  final String milestone;
  final bool reached;
}

/// "Unlock Crush Connect": the steps to Crush Connect as a path.
class ConnectUnlock {
  ConnectUnlock.fromJson(Json json)
    : done = json['done'] as int,
      total = json['total'] as int,
      complete = json['complete'] as bool,
      trust = maybe(
        json['trust'],
        (trust) =>
            (title: trust['title'] as String, text: trust['text'] as String),
      ),
      parts = listOf(json['parts'], UnlockPart.fromJson);

  final int done;
  final int total;
  final bool complete;
  final ({String title, String text})? trust;
  final List<UnlockPart> parts;
}

/// The badge other members see, or why there is none.
class PublicBadge {
  PublicBadge.fromJson(Json json)
    : shown = maybe(json['shown'], MemberBadge.fromJson),
      text = json['text'] as String,
      action = maybe(json['action'], StepAction.fromJson);

  final MemberBadge? shown;
  final String text;
  final StepAction? action;
}

class CrushId {
  CrushId.fromJson(Json json)
    : verified = json['verified'] as bool,
      title = json['title'] as String,
      verifiedBy = json['verifiedBy'] as String?,
      phoneConfirmed = json['phoneConfirmed'] as bool?,
      nextStep = maybe(json['nextStep'], NextStep.fromJson),
      checks = listOf(json['checks'], IdCheck.fromJson),
      founder = json['founder'] as bool,
      premium = maybe(
        json['premium'],
        (premium) => (
          title: premium['title'] as String,
          text: premium['text'] as String,
          path: premium['path'] as String,
        ),
      ),
      livePath = json['livePath'] as String?,
      connect = maybe(json['connect'], ConnectUnlock.fromJson),
      badge = maybe(json['badge'], PublicBadge.fromJson),
      editable = json['editable'] as String?,
      profilePath = json['profilePath'] as String,
      connectProfilePath = json['connectProfilePath'] as String?,
      dataPath = json['dataPath'] as String,
      accountPath = json['accountPath'] as String;

  final bool verified;
  final String title;
  final String? verifiedBy;

  /// Null until the member has created a profile.
  final bool? phoneConfirmed;
  final NextStep? nextStep;
  final List<IdCheck> checks;
  final bool founder;
  final ({String title, String text, String path})? premium;

  /// A coach is showing this member possible matches right now.
  final String? livePath;
  final ConnectUnlock? connect;
  final PublicBadge? badge;

  /// "all", "photos", or null while signing up is not finished.
  final String? editable;
  final String profilePath;
  final String? connectProfilePath;
  final String dataPath;
  final String accountPath;
}

/// What a coach said about a photo, or that nobody has looked yet.
class PhotoReview {
  PhotoReview.fromJson(Json json)
    : replace = json['replace'] as bool,
      title = json['title'] as String,
      text = json['text'] as String,
      note = json['note'] as String;

  final bool replace;
  final String title;
  final String text;
  final String note;
}

/// The photo of a linked account, such as Google or Facebook.
class LinkedPhoto {
  LinkedPhoto.fromJson(Json json)
    : accountId = json['accountId'] as int,
      name = json['name'] as String,
      url = Uri.parse(json['url'] as String);

  final int accountId;
  final String name;

  /// On the account's own site, or the picture itself (`data:`).
  final Uri url;
}

class OwnPhoto {
  OwnPhoto.fromJson(Json json)
    : slot = json['slot'] as int,
      photo = maybe(json['photo'], MemberPhoto.fromJson),
      review = maybe(json['review'], PhotoReview.fromJson);

  final int slot;
  final MemberPhoto? photo;
  final PhotoReview? review;
}

/// One choice. [value] is an id or a code: it goes back as it came.
class Option {
  Option.fromJson(Json json)
    : value = json['value'] as Object,
      label = json['label'] as String;

  final Object value;
  final String label;
}

class OptionGroup {
  OptionGroup.fromJson(Json json)
    : label = json['label'] as String,
      options = listOf(json['options'], Option.fromJson);

  final String label;
  final List<Option> options;
}

class EventIdentity {
  EventIdentity.fromJson(Json json)
    : this._(json, json['choices'] as Json, json['limits'] as Json);

  EventIdentity._(Json json, Json choices, Json limits)
    : qualities = _values(json['qualities']),
      defects = _values(json['defects']),
      interests = _values(json['interests']),
      askMeAbout = _values(json['askMeAbout']),
      vibe = json['vibe'] as String,
      languages = _values(json['languages']),
      qualityChoices = listOf(choices['qualities'], OptionGroup.fromJson),
      defectChoices = listOf(choices['defects'], OptionGroup.fromJson),
      interestChoices = listOf(choices['interests'], OptionGroup.fromJson),
      vibeChoices = listOf(choices['vibes'], Option.fromJson),
      languageChoices = listOf(choices['languages'], Option.fromJson),
      maxTraits = limits['traits'] as int,
      maxInterests = limits['interests'] as int,
      maxAskMeAbout = limits['askMeAbout'] as int;

  final Set<Object> qualities;
  final Set<Object> defects;
  final Set<Object> interests;
  final Set<Object> askMeAbout;

  /// Empty when skipped.
  final String vibe;
  final Set<Object> languages;

  final List<OptionGroup> qualityChoices;
  final List<OptionGroup> defectChoices;
  final List<OptionGroup> interestChoices;
  final List<Option> vibeChoices;
  final List<Option> languageChoices;

  final int maxTraits;
  final int maxInterests;
  final int maxAskMeAbout;

  Iterable<Option> get interestOptions =>
      interestChoices.expand((group) => group.options);

  static Set<Object> _values(Object? items) =>
      (items! as List).cast<Object>().toSet();
}

class ContactDetails {
  ContactDetails.fromJson(Json json)
    : phone = json['phone'] as String,
      phoneConfirmed = json['phoneConfirmed'] as bool,
      birthDate = json['birthDate'] as String,
      gender = json['gender'] as String,
      region = json['region'] as String,
      regions = listOf(json['regions'], OptionGroup.fromJson),
      path = json['path'] as String;

  final String phone;
  final bool phoneConfirmed;
  final String birthDate;
  final String gender;
  final String region;
  final List<OptionGroup> regions;

  /// The page that confirms a phone number.
  final String path;

  String? regionLabel(String region) => regions
      .expand((group) => group.options)
      .where((option) => option.value == region)
      .firstOrNull
      ?.label;
}

/// What the member can change. Without being verified only the photos.
class OwnProfile {
  OwnProfile.fromJson(Json json)
    : photos = listOf(json['photos'], OwnPhoto.fromJson),
      missing = listOf(
        json['missing'],
        (item) => (
          label: item['label'] as String,
          section: item['section'] as String,
        ),
      ),
      identity = maybe(json['identity'], EventIdentity.fromJson),
      contact = maybe(json['contact'], ContactDetails.fromJson),
      privacy = maybe(
        json['privacy'],
        (privacy) => (
          fullName: privacy['fullName'] as bool,
          exactAge: privacy['exactAge'] as bool,
        ),
      );

  final List<OwnPhoto> photos;
  final List<({String label, String section})> missing;
  final EventIdentity? identity;
  final ContactDetails? contact;
  final ({bool fullName, bool exactAge})? privacy;
}
