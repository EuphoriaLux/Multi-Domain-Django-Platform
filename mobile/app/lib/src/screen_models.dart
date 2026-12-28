import 'api.dart' show Json, listOf, maybe;
import 'connect_models.dart' show ConnectMember, MemberPhoto;
import 'form_models.dart';
import 'home_models.dart' show ActionCard, CardAction, Coach, Link, Membership;
import 'profile_models.dart' show OwnPhoto;
import 'quiz.dart' show QuizMedia;

/// The JSON of `crush_lu/api_member_app_screens.py`: a screen that the server
/// describes and the app draws. New screens need no new version of the app.
class ServerScreen {
  ServerScreen.fromJson(Json json)
    : title = json['title'] as String,
      blocks = Block.listFromJson(json['blocks']),
      refresh = json['refresh'] as int?,
      socket = json['socket'] as String?;

  final String title;
  final List<Block> blocks;

  /// Ask again after so many seconds: somebody else changes this screen.
  final int? refresh;

  /// The path of the WebSocket that says when to ask sooner.
  final String? socket;

  Iterable<FormBlock> get forms => Block.all(blocks).whereType();

  /// The newest message is what the coach wants to see.
  bool get startsAtEnd => blocks.any((block) => block is BubblesBlock);
}

/// A part of a [ServerScreen], from the top to the bottom.
sealed class Block {
  const Block();

  static List<Block> listFromJson(Object? json) => [
    for (final block in (json as List).cast<Json>()) ?_fromJson(block),
  ];

  static Iterable<Block> all(List<Block> blocks) sync* {
    for (final block in blocks) {
      yield block;
      if (block case PanelBlock(:final blocks) || FoldBlock(:final blocks)) {
        yield* all(blocks);
      } else if (block case SearchBlock(:final items)) {
        yield* all([for (final item in items) item.block]);
      }
    }
  }

  /// Null for a kind that this version of the app does not know.
  static Block? _fromJson(Json json) => switch (json['kind']) {
    'heading' => HeadingBlock.fromJson(json),
    'text' => TextBlock.fromJson(json),
    'points' => PointsBlock.fromJson(json),
    'chips' => ChipsBlock.fromJson(json),
    'steps' => StepsBlock.fromJson(json),
    'card' => CardBlock(ActionCard.fromJson(json)),
    'panel' => PanelBlock.fromJson(json),
    'fold' => FoldBlock.fromJson(json),
    'stages' => StagesBlock.fromJson(json),
    'links' => LinksBlock.fromJson(json),
    'people' => PeopleBlock.fromJson(json),
    'member' => MemberBlock.fromJson(json),
    'coach' => CoachBlock.fromJson(json),
    'coaches' => CoachesBlock.fromJson(json),
    'ownPhotos' => OwnPhotosBlock.fromJson(json),
    'photoChoice' => PhotoChoiceBlock.fromJson(json),
    'membership' => MembershipBlock.fromJson(json),
    'table' => TableBlock.fromJson(json),
    'bar' => BarBlock.fromJson(json),
    'facts' => FactsBlock.fromJson(json),
    'rows' => RowsBlock.fromJson(json),
    'switches' => SwitchesBlock.fromJson(json),
    'phoneAlerts' => const PhoneAlertsBlock(),
    'buttons' => ButtonsBlock.fromJson(json),
    'tools' => ToolsBlock.fromJson(json),
    'tabs' => TabsBlock.fromJson(json),
    'form' => FormBlock.fromJson(json),
    'notice' => NoticeBlock.fromJson(json),
    'picture' => PictureBlock.fromJson(json),
    'media' => MediaBlock.fromJson(json),
    'quizMedia' => QuizMediaBlock.fromJson(json),
    'scores' => ScoresBlock.fromJson(json),
    'bubbles' => BubblesBlock.fromJson(json),
    'puzzle' => PuzzleBlock.fromJson(json),
    'tiles' => TilesBlock.fromJson(json),
    'scanner' => ScannerBlock.fromJson(json),
    'framing' => FramingBlock.fromJson(json),
    'search' => SearchBlock.fromJson(json),
    'ticketPrinter' => TicketPrinterBlock.fromJson(json),
    'deck' => DeckBlock.fromJson(json),
    'map' => PlaceMapBlock.fromJson(json),
    'clock' => ClockBlock.fromJson(json),
    _ => null,
  };
}

class HeadingBlock extends Block {
  HeadingBlock.fromJson(Json json)
    : text = json['text'] as String,
      isSmall = json['isSmall'] as bool? ?? false;

  final String text;
  final bool isSmall;
}

class TextBlock extends Block {
  TextBlock.fromJson(Json json)
    : text = json['text'] as String,
      isQuiet = json['isQuiet'] as bool? ?? false;

  final String text;
  final bool isQuiet;
}

/// A list with a tick before each line.
class PointsBlock extends Block {
  PointsBlock.fromJson(Json json)
    : items = (json['items'] as List).cast<String>();

  final List<String> items;
}

class ChipsBlock extends Block {
  ChipsBlock.fromJson(Json json)
    : items = (json['items'] as List).cast<String>(),
      _tones = (json['tones'] as List?)?.cast<String>(),
      _tone = json['tone'] as String? ?? 'info';

  final List<String> items;
  final List<String>? _tones;
  final String _tone;

  String toneAt(int index) => _tones?[index] ?? _tone;
}

/// "Step 2 of 7 · Lifestyle".
class StepsBlock extends Block {
  StepsBlock.fromJson(Json json)
    : label = json['label'] as String,
      step = json['step'] as int,
      of = json['of'] as int;

  final String label;
  final int step;
  final int of;
}

/// Where something stands, in the colour of its tone.
class CardBlock extends Block {
  const CardBlock(this.card);

  final ActionCard card;
}

/// Blocks that belong together, on a card.
class PanelBlock extends Block {
  PanelBlock.fromJson(Json json)
    : title = json['title'] as String,
      blocks = Block.listFromJson(json['blocks']),
      photo = maybe(json['photo'], MemberPhoto.fromJson),
      isPerson = json['isPerson'] as bool? ?? false,
      path = json['path'] as String?;

  final String title;
  final List<Block> blocks;

  /// Stands beside the title of a card about somebody, who may have none.
  final MemberPhoto? photo;
  final bool isPerson;

  /// Where a tap on the title leads.
  final String? path;
}

/// Blocks that a tap on the title opens.
class FoldBlock extends Block {
  FoldBlock.fromJson(Json json)
    : title = json['title'] as String,
      blocks = Block.listFromJson(json['blocks']),
      isOpen = json['isOpen'] as bool? ?? false;

  final String title;
  final List<Block> blocks;

  /// Without a tap.
  final bool isOpen;
}

/// What happens one after the other.
class StagesBlock extends Block {
  StagesBlock.fromJson(Json json)
    : items = listOf(json['items'], Stage.fromJson);

  final List<Stage> items;
}

class Stage {
  Stage.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      isDone = json['isDone'] as bool;

  final String title;
  final String text;
  final bool isDone;
}

class LinksBlock extends Block {
  LinksBlock.fromJson(Json json) : items = listOf(json['items'], Link.fromJson);

  final List<Link> items;
}

class PeopleBlock extends Block {
  PeopleBlock.fromJson(Json json)
    : items = listOf(json['items'], PersonRow.fromJson);

  final List<PersonRow> items;
}

class PersonRow {
  PersonRow.fromJson(Json json)
    : member = ConnectMember.fromJson(json['member'] as Json),
      text = json['text'] as String,
      path = json['path'] as String?,
      actions = listOf(json['actions'] ?? const [], CardAction.fromJson);

  final ConnectMember member;
  final String text;
  final String? path;
  final List<CardAction> actions;
}

/// Another member with photos and facts.
class MemberBlock extends Block {
  MemberBlock.fromJson(Json json)
    : member = ConnectMember.fromJson(json['member'] as Json),
      source = json['source'] as String?,
      sourceId = json['sourceId'] as int?,
      rows = factsFromJson(json['rows'] ?? const []);

  final ConnectMember member;

  /// For a report (`UserReport.SOURCE_CHOICES`). Null: the member themselves.
  final String? source;
  final int? sourceId;
  final List<Fact> rows;
}

/// A coach with what the member can do about them.
class CoachBlock extends Block {
  CoachBlock.fromJson(Json json)
    : coach = Coach.fromJson(json['coach'] as Json),
      text = json['text'] as String,
      note = json['note'] as String,
      actions = listOf(json['actions'], CardAction.fromJson);

  final Coach coach;
  final String text;
  final String note;
  final List<CardAction> actions;
}

/// A few coaches, only to see who they are.
class CoachesBlock extends Block {
  CoachesBlock.fromJson(Json json)
    : items = listOf(json['items'], Coach.fromJson);

  final List<Coach> items;
}

/// The member's three photos, to add, change and remove.
class OwnPhotosBlock extends Block {
  OwnPhotosBlock.fromJson(Json json)
    : items = listOf(json['items'], OwnPhoto.fromJson);

  final List<OwnPhoto> items;
}

/// The card for the phone's wallet and the link to invite friends.
/// A picture, and a button to take another one.
class PhotoChoiceBlock extends Block {
  PhotoChoiceBlock.fromJson(Json json)
    : url = json['url'] as String?,
      text = json['text'] as String,
      action = CardAction.fromJson(json['action'] as Json);

  final String? url;

  /// What it shows, or that there is none.
  final String text;

  /// Gets the new one as a file.
  final CardAction action;
}

class MembershipBlock extends Block {
  MembershipBlock.fromJson(Json json)
    : membership = Membership.fromJson(json['membership'] as Json);

  final Membership membership;
}

/// What each of a few plans has.
class TableBlock extends Block {
  TableBlock.fromJson(Json json)
    : columns = (json['columns'] as List).cast<String>(),
      no = json['no'] as String,
      rows = [
        for (final row in (json['rows'] as List).cast<Json>())
          (row['label'] as String, (row['cells'] as List).cast<Object>()),
      ];

  final List<String> columns;

  /// "Not included".
  final String no;

  /// A cell is a [String], or a [bool] for a tick or none.
  final List<(String label, List<Object> cells)> rows;
}

typedef Fact = (String label, String text);

List<Fact> factsFromJson(Object? json) => [
  for (final row in (json! as List).cast<Json>())
    (row['label'] as String, row['text'] as String),
];

class FactsBlock extends Block {
  FactsBlock.fromJson(Json json) : rows = factsFromJson(json['rows']);

  final List<Fact> rows;
}

/// Things in a list, each with its state and its buttons.
class RowsBlock extends Block {
  RowsBlock.fromJson(Json json)
    : items = listOf(json['items'], RowItem.fromJson);

  final List<RowItem> items;
}

class RowItem {
  RowItem.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      note = json['note'] as String,
      photos = listOf(json['photos'] ?? const [], MemberPhoto.fromJson),
      actions = listOf(json['actions'], CardAction.fromJson);

  final String title;
  final String text;
  final String note;
  final List<MemberPhoto> photos;
  final List<CardAction> actions;
}

class SwitchesBlock extends Block {
  SwitchesBlock.fromJson(Json json)
    : items = listOf(json['items'], SwitchItem.fromJson);

  final List<SwitchItem> items;
}

class SwitchItem {
  SwitchItem.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      isOn = json['isOn'] as bool,
      action = CardAction.fromJson({...json, 'button': json['title']});

  final String title;
  final String text;
  final bool isOn;

  /// Gets the new value as `value`.
  final CardAction action;

  /// Which one it is, also after the screen was loaded again.
  String get key => '${action.data}';
}

/// Whether this phone lets the app show alerts. The server can't know.
class PhoneAlertsBlock extends Block {
  const PhoneAlertsBlock();
}

/// A line with a bar below it that is filled up to [share].
class BarBlock extends Block {
  BarBlock.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      share = (json['share'] as num?)?.toDouble();

  final String title;
  final String text;

  /// From 0 to 1; null without a bar.
  final double? share;
}

class ButtonsBlock extends Block {
  ButtonsBlock.fromJson(Json json)
    : actions = listOf(json['actions'], CardAction.fromJson);

  final List<CardAction> actions;
}

/// Small buttons side by side.
class ToolsBlock extends Block {
  ToolsBlock.fromJson(Json json)
    : actions = listOf(json['actions'], CardAction.fromJson);

  final List<CardAction> actions;
}

/// The parts of a page, of which one is shown.
class TabsBlock extends Block {
  TabsBlock.fromJson(Json json)
    : items = listOf(json['items'], TabItem.fromJson);

  final List<TabItem> items;
}

class TabItem {
  TabItem.fromJson(Json json)
    : isOn = json['isOn'] as bool,
      action = CardAction.fromJson({
        'button': json['title'],
        'path': json['path'],
        'instead': true,
      });

  final bool isOn;

  /// Shows that part instead.
  final CardAction action;
}

class FormBlock extends Block {
  FormBlock.fromJson(Json json)
    : sections = listOf(json['sections'], FormSection.fromJson),
      error = json['error'] as String?,
      submit = CardAction.fromJson(json['submit'] as Json),
      others = listOf(json['actions'] ?? const [], CardAction.fromJson);

  final List<FormSection> sections;
  final String? error;
  final CardAction submit;

  /// More buttons that send the same answers.
  final List<CardAction> others;

  bool get isWrong =>
      error != null ||
      sections.any((section) => section.fields.any((f) => f.error != null));
}

/// Nothing to show, in friendly words.
class NoticeBlock extends Block {
  NoticeBlock.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      actions = listOf(json['actions'] ?? const [], CardAction.fromJson);

  final String title;
  final String text;
  final List<CardAction> actions;
}

class PictureBlock extends Block {
  PictureBlock.fromJson(Json json)
    : url = json['url'] as String,
      text = json['text'] as String;

  final String url;

  /// What it shows, for who can't see it.
  final String text;
}

/// A film or a recording.
class MediaBlock extends Block {
  MediaBlock.fromJson(Json json)
    : url = json['url'] as String,
      text = json['text'] as String,
      isFilm = json['type'] == 'video';

  final String url;
  final String text;
  final bool isFilm;
}

/// A conversation, the newest message last.
class BubblesBlock extends Block {
  BubblesBlock.fromJson(Json json)
    : items = listOf(json['items'], ScreenBubble.fromJson),
      no = json['no'] as String;

  final List<ScreenBubble> items;

  /// Nobody has written yet.
  final String no;
}

class ScreenBubble {
  ScreenBubble.fromJson(Json json)
    : note = json['note'] as String,
      blocks = Block.listFromJson(json['blocks']),
      isMine = json['isMine'] as bool,
      hasFailed = json['hasFailed'] as bool;

  /// When it was written, and by whom.
  final String note;
  final List<Block> blocks;
  final bool isMine;
  final bool hasFailed;
}

/// A picture under pieces, four in a row, that a tap takes away.
class PuzzleBlock extends Block {
  PuzzleBlock.fromJson(Json json)
    : url = json['url'] as String,
      pieces = (json['pieces'] as List).cast<bool>(),
      action = CardAction.fromJson(json['action'] as Json),
      piece = json['piece'] as String,
      openPiece = json['openPiece'] as String;

  final String url;

  /// Which of them are open.
  final List<bool> pieces;

  /// Gets the number of the piece as `piece_index`.
  final CardAction action;

  /// A piece in words, for who can't see it.
  final String piece;
  final String openPiece;
}

/// Small squares, such as the doors of an Advent calendar.
class TilesBlock extends Block {
  TilesBlock.fromJson(Json json) : items = listOf(json['items'], Tile.fromJson);

  final List<Tile> items;
}

class Tile {
  Tile.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      path = json['path'] as String?,
      tone = json['tone'] as String?,
      label = json['label'] as String;

  final String title;
  final String text;
  final String? path;

  /// "done", "open" or "locked".
  final String? tone;

  /// The tile in words, for who can't see it; empty when it says enough.
  final String label;
}

/// The camera, looking for a QR code.
class ScannerBlock extends Block {
  ScannerBlock.fromJson(Json json)
    : action = CardAction.fromJson(json['action'] as Json);

  /// Gets what the QR code says as `code`.
  final CardAction action;
}

/// A long list with a field that looks through it.
class SearchBlock extends Block {
  SearchBlock.fromJson(Json json)
    : hint = json['hint'] as String,
      only = json['only'] as String,
      nothing = json['no'] as String,
      items = [
        for (final item in (json['items'] as List).cast<Json>())
          if (Block._fromJson(item['block'] as Json) case final block?)
            (
              words: (item['words'] as String).toLowerCase(),
              isOpen: item['isOpen'] as bool,
              block: block,
            ),
      ];

  final String hint;

  /// The box that leaves the open items.
  final String only;

  /// Nothing was found.
  final String nothing;
  final List<({String words, bool isOpen, Block block})> items;
}

/// Cards to swipe with somebody who looks at this phone. Nothing is sent.
class DeckBlock extends Block {
  DeckBlock.fromJson(Json json)
    : cards = [
        for (final card in (json['cards'] as List).cast<Json>())
          (
            member: ConnectMember.fromJson(card['member'] as Json),
            blocks: Block.listFromJson(card['blocks']),
          ),
      ],
      yes = json['yes'] as String,
      no = json['no'] as String,
      undo = json['undo'] as String,
      progress = json['progress'] as String,
      summary = json['summary'] as String,
      end = json['end'] as String,
      actions = listOf(json['actions'], CardAction.fromJson);

  final List<({ConnectMember member, List<Block> blocks})> cards;
  final String yes;
  final String no;
  final String undo;

  /// With the places {current} and {total}.
  final String progress;

  /// With the places {count} and {total}.
  final String summary;

  /// Below the [summary].
  final String end;
  final List<CardAction> actions;
}

typedef MapPlace = ({String name, double lat, double lng, double radius});
typedef MapPerson = ({String name, double lat, double lng, String color});

/// A map with places, and with people who move between them.
class PlaceMapBlock extends Block {
  PlaceMapBlock.fromJson(Json json)
    : places = listOf(
        json['places'],
        (place) => (
          name: place['name'] as String,
          lat: (place['lat'] as num).toDouble(),
          lng: (place['lng'] as num).toDouble(),
          radius: (place['radius'] as num? ?? 0).toDouble(),
        ),
      ),
      people = listOf(
        json['people'],
        (person) => (
          name: person['name'] as String,
          lat: (person['lat'] as num).toDouble(),
          lng: (person['lng'] as num).toDouble(),
          color: person['color'] as String,
        ),
      );

  final List<MapPlace> places;
  final List<MapPerson> people;
}

/// The time that is left for something.
class ClockBlock extends Block {
  ClockBlock.fromJson(Json json)
    : text = json['text'] as String,
      seconds = json['seconds'] as int;

  /// Before the time.
  final String text;
  final int seconds;
}

class QuizMediaBlock extends Block {
  QuizMediaBlock.fromJson(Json json)
    : media = QuizMedia.fromJson(json['media'] as Json);

  final QuizMedia media;
}

/// The tables of a quiz, to say who has the right answer.
class ScoresBlock extends Block {
  ScoresBlock.fromJson(Json json)
    : title = json['title'] as String,
      text = json['text'] as String,
      tables = listOf(json['tables'], ScoredTable.fromJson),
      action = CardAction.fromJson(json['action'] as Json),
      held = json['held'] as String,
      undo = json['undo'] as String;

  final String title;
  final String text;
  final List<ScoredTable> tables;

  /// Gets `table_id` and `is_correct`.
  final CardAction action;

  /// While the last table waits; `{n}` are the seconds.
  final String held;
  final String undo;

  int get questionId => action.data['question_id'] as int;
}

class ScoredTable {
  ScoredTable.fromJson(Json json)
    : id = json['id'] as int,
      title = json['title'] as String,
      isScored = json['isScored'] as bool,
      isCorrect = json['isCorrect'] as bool?,
      yes = json['yes'] as String,
      no = json['no'] as String;

  final int id;
  final String title;
  final bool isScored;

  /// Null until all tables have a score.
  final bool? isCorrect;

  /// The two buttons in words, for who can't see them.
  final String yes;
  final String no;
}

/// Whether this phone prints the tickets at the door.
class TicketPrinterBlock extends Block {
  TicketPrinterBlock.fromJson(Json json)
    : on = json['on'] as String,
      off = json['off'] as String,
      test = CardAction.fromJson(json['test'] as Json);

  final String on;
  final String off;

  /// Prints a sample.
  final CardAction test;
}

/// A member's photo with the point that every crop of it keeps.
class FramingBlock extends Block {
  FramingBlock.fromJson(Json json)
    : url = json['url'] as String,
      text = json['text'] as String,
      help = json['help'] as String,
      focus = _point((json['focus'] as List).cast<num>()),
      save = CardAction.fromJson(json['save'] as Json),
      reset = maybe(json['reset'], CardAction.fromJson),
      crops = listOf(json['crops'], PhotoCrop.fromJson),
      presets = [
        for (final preset in (json['presets'] as List).cast<Json>())
          (
            preset['label'] as String,
            _point((preset['focus'] as List).cast<num>()),
          ),
      ];

  final String url;
  final String text;
  final String help;
  final PhotoPoint focus;

  /// Gets the point as `focus_x` and `focus_y`.
  final CardAction save;

  /// Null while nobody has chosen a point.
  final CardAction? reset;
  final List<PhotoCrop> crops;
  final List<(String label, PhotoPoint focus)> presets;

  static PhotoPoint _point(List<num> json) =>
      (x: json[0].toDouble(), y: json[1].toDouble());
}

/// Per cent from the left and the top.
typedef PhotoPoint = ({double x, double y});

/// A place where members see the photo.
class PhotoCrop {
  PhotoCrop.fromJson(Json json)
    : label = json['label'] as String,
      width = (json['width'] as num).toDouble(),
      ratio = (json['ratio'] as num).toDouble(),
      isRound = json['isRound'] as bool? ?? false;

  final String label;
  final double width;

  /// Width by height.
  final double ratio;
  final bool isRound;
}

/// What the server answers to a button or a form.
class SendResult {
  SendResult.fromJson(Json json)
    : path = json['path'] as String?,
      goesBack = json['back'] as bool? ?? false,
      isSignedOut = json['signedOut'] as bool? ?? false,
      isOtherMember = json['otherMember'] as bool? ?? false,
      ticket = maybe(json['print'], PrintedTicket.fromJson),
      screen = maybe(json['screen'], ServerScreen.fromJson);

  /// Go on there, instead of this screen.
  final String? path;

  /// This screen is done.
  final bool goesBack;

  /// The account is gone, and the session with it.
  final bool isSignedOut;

  /// The session is another account's now, and the app has started over.
  final bool isOtherMember;

  /// For the printer at the door.
  final PrintedTicket? ticket;

  /// Show this instead, for example with what is wrong in the form.
  final ServerScreen? screen;
}

/// A guest's ticket in the printer's own language.
class PrintedTicket {
  PrintedTicket.fromJson(Json json)
    : data = json['data'] as String,
      isAsked = json['isAsked'] as bool;

  /// Base64.
  final String data;

  /// A coach wants it now, whether or not this phone prints every ticket.
  final bool isAsked;
}
