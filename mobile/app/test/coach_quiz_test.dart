import 'dart:typed_data';

import 'package:crush_app/src/api.dart';
import 'package:file_selector_platform_interface/file_selector_platform_interface.dart';
import 'package:flutter_test/flutter_test.dart' hide Fake;
import 'package:material_ui/material_ui.dart';

import 'fakes.dart';
import 'server_screens.dart';

/// The phone's own list of files.
class FakeFiles extends FileSelectorPlatform {
  XFile? next;
  List<XTypeGroup>? asked;

  @override
  Future<XFile?> openFile({
    List<XTypeGroup>? acceptedTypeGroups,
    String? initialDirectory,
    String? confirmButtonText,
  }) async {
    asked = acceptedTypeGroups;
    return next;
  }
}

class LargeFile extends XFile {
  LargeFile() : super('film.mp4', name: 'film.mp4');

  @override
  Future<int> length() async => 26 * 1024 * 1024;

  @override
  Future<Uint8List> readAsBytes() => throw StateError('Too large to read.');
}

/// A coach sets up a quiz.
void main() {
  const saved = {'message': 'Question updated.', 'path': null, 'back': false};
  final target = addressOf('quizQuestion');
  late FakeFiles files;

  setUp(() => FileSelectorPlatform.instance = files = FakeFiles());

  Future<Fake> openQuestion(WidgetTester tester) => open(
    tester,
    pathOf('quizQuestion'),
    serve: (server) => server.serveScreen('quizQuestion', answers: [saved]),
  );

  Finder field(String label) => find.widgetWithText(TextField, label);

  testWidgets('the choices have every language in one place', (tester) async {
    final fake = await openQuestion(tester);
    await tester.ensureVisible(field('DE').first);
    await tester.enterText(field('DE').first, 'Alzette');
    await tap(tester, find.byTooltip('Delete').last);
    await tap(tester, find.text('Add Choice'));
    await tester.ensureVisible(field('EN').last);
    await tester.enterText(field('EN').last, 'Our');
    await tap(tester, find.byTooltip('Correct Answer').last);
    await tap(tester, find.text('Save Changes'));

    final sent = fake.server.lastSentTo(target);
    final choices = (sent['choices'] as List).cast<Json>();
    expect(
      [for (final choice in choices) (choice['texts'] as Json)['en']],
      ['Alzette', 'Moselle', 'Our'],
    );
    expect((choices.first['texts'] as Json)['de'], 'Alzette');
    expect(
      [for (final choice in choices) choice['isCorrect']],
      [false, false, true],
    );
  });

  testWidgets('only what belongs to the type is asked', (tester) async {
    await openQuestion(tester);
    expect(find.text('Media source'), findsNothing);
    expect(find.text('Upload file'), findsNothing);
    await tap(tester, find.text('Video'));
    expect(find.text('Upload file'), findsOneWidget);
    await tap(tester, find.text('External link'));
    expect(find.text('Upload file'), findsNothing);
    expect(field('External media link'), findsOneWidget);
    // What depends on a hidden question is hidden as well.
    await tap(tester, find.text('No media'));
    expect(field('External media link'), findsNothing);

    await tap(tester, find.text('True / False'));
    expect(find.text('Answer Choices'), findsNothing);
    expect(find.text('False'), findsOneWidget);
    await tap(tester, find.text('Open Ended'));
    expect(field('Reference Answer (FR)'), findsOneWidget);
    await useSmallPhone(tester);
  });

  testWidgets('a picture goes with the other answers', (tester) async {
    final fake = await openQuestion(tester);
    await tap(tester, find.text('Image'));

    files.next = LargeFile();
    await tap(tester, find.text('Upload file'));
    expect(
      find.text('This file is larger than the 25 MB limit.'),
      findsOneWidget,
    );
    expect(find.textContaining('film.mp4'), findsNothing);
    await tester.pump(const Duration(seconds: 5));
    expect(files.asked!.single.mimeTypes, ['image/*', 'video/*', 'audio/*']);
    expect(files.asked!.single.uniformTypeIdentifiers, [
      'public.image',
      'public.movie',
      'public.audio',
    ]);

    files.next = XFile.fromData(
      Uint8List.fromList([1, 2, 3]),
      name: 'bridge.png',
      path: 'bridge.png',
    );
    await tap(tester, find.text('Upload file'));
    expect(find.text('bridge.png · 1 KB'), findsOneWidget);
    await tap(tester, find.text('Save Changes'));
    final sent = fake.server.sentTo(target).single;
    expect(sent.headers['content-type'], startsWith('multipart/form-data'));
    final body = String.fromCharCodes(sent.bodyBytes);
    expect(body, contains('name="media_file"; filename="bridge.png"'));
    expect(body, contains('"media_kind":"image"'));
  });

  testWidgets('a file that is not wanted any more stays here', (tester) async {
    final fake = await openQuestion(tester);
    await tap(tester, find.text('Image'));
    files.next = XFile.fromData(Uint8List(3), name: 'a.png', path: 'a.png');
    await tap(tester, find.text('Upload file'));
    await tap(tester, find.text('No media'));
    await tap(tester, find.text('Save Changes'));
    expect(fake.server.lastSentTo(target)['media_kind'], 'none');
  });
}
