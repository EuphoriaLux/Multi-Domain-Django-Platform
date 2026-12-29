import 'api.dart';
import 'live.dart';

/// `waiting`: not open yet.
enum VoteKind { waiting, open, closed }

class VoteOption {
  VoteOption.fromJson(Json json)
    : id = json['id'] as int,
      name = json['name'] as String,
      text = json['text'] as String,
      isSkip = json['isSkip'] as bool,
      isWinner = json['isWinner'] as bool,
      votes = json['votes'] as int? ?? 0;

  final int id;
  final String name;
  final String text;

  /// Not to have this part of the evening at all.
  final bool isSkip;
  final bool isWinner;
  final int votes;
}

class VoteCategory {
  VoteCategory.fromJson(Json json)
    : kind = json['kind'] as String,
      choice = json['choice'] as int?,
      options = listOf(json['options'], VoteOption.fromJson);

  /// `presentation_style` or `speed_dating_twist`.
  final String kind;

  /// What the member voted for.
  final int? choice;
  final List<VoteOption> options;

  VoteOption? get winner =>
      options.where((option) => option.isWinner).firstOrNull;
}

/// The JSON of `voting` in `crush_lu/api_member_app_voting.py`.
class Vote {
  Vote.fromJson(Json json)
    : title = json['title'] as String,
      kind = VoteKind.values.byName(json['kind'] as String),
      secondsLeft = json['secondsLeft'] as int,
      minutes = json['minutes'] as int,
      isCheckedIn = json['checkedIn'] as bool,
      voters = json['voters'] as int,
      categories = listOf(json['categories'], VoteCategory.fromJson),
      skipsPresentations = json['skipsPresentations'] as bool,
      presentationsPath = json['presentationsPath'] as String?;

  /// The event's.
  final String title;
  final VoteKind kind;

  /// Until it opens or closes. 0 while waiting: the coach is late.
  final int secondsLeft;

  /// How long it is open.
  final int minutes;
  final bool isCheckedIn;
  final int voters;
  final List<VoteCategory> categories;
  final bool skipsPresentations;

  /// Once the order of the presentations is drawn.
  final String? presentationsPath;

  bool get hasVoted => categories.every((category) => category.choice != null);
}

/// The vote on how the evening goes on.
class LiveVote extends LiveAnswer<Vote> {
  LiveVote(CrushApi api, int eventId)
    : super(
        api,
        '/api/app/v1/events/$eventId/voting/',
        every: const Duration(seconds: 5),
      );

  @override
  Vote read(Json json) => Vote.fromJson(json);

  @override
  int secondsOf(Vote answer) => answer.secondsLeft;

  /// One option of each category. Replaces an earlier vote.
  Future<void> vote(Iterable<int> options) =>
      send('vote', {'options': options.toList()});
}

/// `skipped`: the room voted against presentations.
enum RoundKind { waiting, presenting, finished, skipped }

/// Who is on stage.
class Presenter {
  Presenter.fromJson(Json json)
    : id = json['id'] as int,
      name = json['name'] as String,
      isMe = json['isMe'] as bool,
      secondsLeft = json['secondsLeft'] as int,
      isLiked = json['liked'] as bool?,
      vibe = json['vibe'] as String?,
      askMeAbout = (json['askMeAbout'] as List).cast(),
      qualities = (json['qualities'] as List).cast();

  final int id;
  final String name;
  final bool isMe;
  final int secondsLeft;

  /// The member's own first impression, null before they have said.
  final bool? isLiked;
  final String? vibe;
  final List<String> askMeAbout;
  final List<String> qualities;
}

/// The JSON of `presentations` in `crush_lu/api_member_app_voting.py`.
class PresentationRound {
  PresentationRound.fromJson(Json json)
    : title = json['title'] as String,
      kind = RoundKind.values.byName(json['kind'] as String),
      done = json['done'] as int,
      total = json['total'] as int,
      style = maybe(
        json['style'],
        (style) =>
            (name: style['name'] as String, text: style['text'] as String),
      ),
      presenter = maybe(json['presenter'], Presenter.fromJson),
      next = json['next'] as String?;

  final String title;
  final RoundKind kind;
  final int done;
  final int total;

  /// What the room voted for.
  final ({String name, String text})? style;
  final Presenter? presenter;

  /// Whose turn it is afterwards.
  final String? next;
}

/// The 90-second presentations, one guest after the other.
class LiveRound extends LiveAnswer<PresentationRound> {
  LiveRound(CrushApi api, int eventId)
    : super(
        api,
        '/api/app/v1/events/$eventId/presentations/',
        every: const Duration(seconds: 3),
      );

  @override
  PresentationRound read(Json json) => PresentationRound.fromJson(json);

  @override
  int secondsOf(PresentationRound answer) => answer.presenter?.secondsLeft ?? 0;

  Future<void> sayFirstImpression(Presenter presenter, {required bool liked}) =>
      send('impression', {'presenter': presenter.id, 'liked': liked});
}
