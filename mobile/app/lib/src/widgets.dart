import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'dates.dart';
import 'links.dart';
import 'models.dart';
import 'scope.dart';
import 'theme.dart';
import 'outside.dart';

/// Page frame with the website's gradient bar.
class CrushScaffold extends StatelessWidget {
  const CrushScaffold({
    super.key,
    this.title,
    this.heading,
    this.actions,
    required this.body,
  });

  /// Without a title the bar shows the logo.
  final String? title;

  /// More than text in place of the title.
  final Widget? heading;
  final List<Widget>? actions;
  final Widget body;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      foregroundColor: Colors.white,
      backgroundColor: context.crush.gradient.first,
      flexibleSpace: DecoratedBox(
        decoration: BoxDecoration(gradient: context.crush.brandGradient),
        child: const SizedBox.expand(),
      ),
      centerTitle: false,
      title: DefaultTextStyle.merge(
        style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600),
        child: heading ?? (title == null ? const _Brand() : Text(title!)),
      ),
      actions: actions,
    ),
    body: body,
  );
}

class _Brand extends StatelessWidget {
  const _Brand();

  @override
  Widget build(BuildContext context) => Row(
    mainAxisSize: MainAxisSize.min,
    spacing: 8,
    children: [
      Image.asset('assets/logo.png', width: 30, excludeFromSemantics: true),
      const Flexible(
        child: Text(
          'Crush.lu',
          overflow: TextOverflow.fade,
          softWrap: false,
          style: TextStyle(fontSize: 22, fontWeight: FontWeight.w700),
        ),
      ),
    ],
  );
}

class Pill extends StatelessWidget {
  const Pill(
    this.label, {
    super.key,
    this.icon,
    this.color,
    this.filled = false,
  });

  final String label;
  final IconData? icon;
  final Color? color;
  final bool filled;

  @override
  Widget build(BuildContext context) {
    final tint = color ?? context.crush.accent;
    final foreground = filled ? Colors.white : tint;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      decoration: ShapeDecoration(
        shape: const StadiumBorder(),
        color: filled ? tint : tint.withValues(alpha: 0.12),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        spacing: 4,
        children: [
          if (icon != null) Icon(icon, size: 14, color: foreground),
          Flexible(
            child: Text(
              label,
              style: TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w600,
                color: foreground,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class IconLine extends StatelessWidget {
  const IconLine(this.icon, this.text, {super.key, this.strong = false});

  final IconData icon;
  final String text;
  final bool strong;

  @override
  Widget build(BuildContext context) => Row(
    crossAxisAlignment: CrossAxisAlignment.start,
    spacing: 8,
    children: [
      Icon(icon, size: 18, color: context.crush.accent),
      Expanded(
        child: Text(
          text,
          style: TextStyle(
            color: strong ? context.crush.accent : context.crush.muted,
            fontWeight: strong ? FontWeight.w600 : FontWeight.w400,
          ),
        ),
      ),
    ],
  );
}

/// The event's banner. Nothing without one, like the website on a phone.
class EventBanner extends StatelessWidget {
  const EventBanner(this.event, {super.key});

  final CrushEvent event;

  @override
  Widget build(BuildContext context) {
    final url = event.imageUrl;
    if (url == null) return const SizedBox.shrink();
    final placeholder = DecoratedBox(
      decoration: BoxDecoration(gradient: context.crush.brandGradient),
    );
    return AspectRatio(
      aspectRatio: 2,
      child: Image.network(
        url,
        fit: BoxFit.cover,
        width: double.infinity,
        excludeFromSemantics: true,
        errorBuilder: (_, _, _) => placeholder,
        frameBuilder: (_, child, frame, _) =>
            frame == null ? placeholder : child,
      ),
    );
  }
}

/// One event in a list. The whole card opens the event.
class EventCard extends StatelessWidget {
  const EventCard(this.event, {super.key, required this.onTap, this.action});

  final CrushEvent event;
  final VoidCallback onTap;
  final Widget? action;

  @override
  Widget build(BuildContext context) => Card(
    child: InkWell(
      onTap: onTap,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          EventBanner(event),
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 8,
              children: [
                IconLine(
                  Icons.calendar_today_outlined,
                  context.dayAndClock(event.startsAt),
                  strong: true,
                ),
                Text(
                  event.title,
                  style: const TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                IconLine(Icons.place_outlined, event.placeName),
                EventFacts(event),
                ?action,
              ],
            ),
          ),
        ],
      ),
    ),
  );
}

/// Type, booking status, urgency and price on one wrapping line.
class EventFacts extends StatelessWidget {
  const EventFacts(this.event, {super.key});

  final CrushEvent event;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final booking = event.booking;
    final spots = event.spotsLeft;
    return Row(
      spacing: 8,
      children: [
        Expanded(
          child: Wrap(
            spacing: 6,
            runSpacing: 6,
            children: [
              Pill(event.typeLabel),
              if (event.isCancelled)
                Pill(l10n.eventCancelled, color: context.crush.danger)
              else if (booking != null)
                Pill(booking.label, color: context.crush.tone(booking.tone))
              else if (event.availability == 'waitlist')
                Pill(l10n.full, color: context.crush.danger)
              else if (event.availability == 'closed')
                Pill(l10n.bookingClosed, color: context.crush.muted)
              else if (spots != null && spots > 0)
                Pill(l10n.spotsLeft(spots), color: context.crush.warning),
            ],
          ),
        ),
        Text(
          event.price ?? l10n.free,
          style: TextStyle(
            fontWeight: FontWeight.w700,
            color: event.price == null ? context.crush.success : null,
          ),
        ),
      ],
    );
  }
}

/// Icon, headline, text and buttons in the middle of an empty page.
class Notice extends StatelessWidget {
  const Notice({
    super.key,
    this.icon,
    required this.title,
    this.text,
    this.actions = const [],
  });

  /// Without an icon the ghost shows up.
  final IconData? icon;
  final String title;
  final String? text;
  final List<Widget> actions;

  @override
  Widget build(BuildContext context) => Center(
    child: SingleChildScrollView(
      padding: const EdgeInsets.all(32),
      child: Column(
        spacing: 12,
        children: [
          if (icon != null)
            Icon(icon, size: 56, color: context.crush.muted)
          else
            Image.asset(
              'assets/logo.png',
              width: 112,
              excludeFromSemantics: true,
            ),
          Text(title, textAlign: TextAlign.center, style: context.headline(24)),
          if (text != null)
            Text(
              text!,
              textAlign: TextAlign.center,
              style: TextStyle(color: context.crush.muted, height: 1.45),
            ),
          const SizedBox(height: 4),
          ...actions,
        ],
      ),
    ),
  );
}

/// What went wrong, in words, with a way out.
class ErrorNotice extends StatelessWidget {
  const ErrorNotice(this.error, {super.key, required this.onRetry});

  final Object error;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final retry = FilledButton(onPressed: onRetry, child: Text(l10n.tryAgain));
    return switch (error) {
      OfflineException() => Notice(
        icon: Icons.cloud_off_outlined,
        title: l10n.offlineTitle,
        text: l10n.offlineText,
        actions: [retry],
      ),
      // Something has to be settled somewhere else first: a question, the
      // consent, a ban.
      ApiException(:final status, :final path?, :final message) => Notice(
        title: l10n.needsAnswer,
        text: message ?? (status == 403 ? l10n.needsAnswerText : null),
        actions: [
          FilledButton(
            onPressed: () async {
              await openPath(context, path);
              onRetry();
            },
            child: Text(l10n.openPage),
          ),
        ],
      ),
      // A check for testers: the website explains it on its own page.
      ApiException(status: 403) => Notice(
        title: l10n.needsAnswer,
        text: l10n.needsAnswerText,
        actions: [
          FilledButton(
            onPressed: () async {
              final language = Localizations.localeOf(context).languageCode;
              await openInBrowser(context, '/$language/dashboard/');
              onRetry();
            },
            child: Text(l10n.openPage),
          ),
        ],
      ),
      // The server says no and why, and trying again would not help.
      ApiException(status: 409, :final message?) => Notice(title: message),
      _ => Notice(
        icon: Icons.error_outline,
        title: l10n.somethingWrong,
        actions: [retry],
      ),
    };
  }
}

/// A headline, a line of text and a button on a card.
class PromptCard extends StatelessWidget {
  const PromptCard({
    super.key,
    required this.title,
    this.text,
    this.child,
    this.button,
    this.onPressed,
    this.later,
    this.onLater,
  });

  final String title;
  final String? text;
  final Widget? child;
  final String? button;
  final VoidCallback? onPressed;

  /// The quiet second button.
  final String? later;
  final VoidCallback? onLater;

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        spacing: 10,
        children: [
          Text(title, style: context.headline(22)),
          if (text != null)
            Text(text!, style: TextStyle(color: context.crush.muted)),
          ?child,
          if (button != null)
            FilledButton(onPressed: onPressed, child: Text(button!)),
          if (later != null)
            TextButton(onPressed: onLater, child: Text(later!)),
        ],
      ),
    ),
  );
}

/// Where something stands: a headline in the colour of its [tone] with a text
/// and, below it, what the member can do about it.
class StatusCard extends StatelessWidget {
  const StatusCard({
    super.key,
    required this.title,
    this.text = '',
    this.tone = 'info',
    this.children = const [],
  });

  final String title;
  final String text;
  final String tone;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final color = context.crush.tone(tone);
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          spacing: 12,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              spacing: 12,
              children: [
                Icon(switch (tone) {
                  'success' => Icons.check_circle_outline,
                  'warning' => Icons.schedule,
                  'danger' => Icons.error_outline,
                  _ => Icons.info_outline,
                }, color: color),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 4,
                    children: [
                      if (title.isNotEmpty)
                        Text(
                          title,
                          style: TextStyle(
                            fontSize: 16,
                            fontWeight: FontWeight.w700,
                            color: color,
                          ),
                        ),
                      if (text.isNotEmpty) Text(text),
                    ],
                  ),
                ),
              ],
            ),
            ...children,
          ],
        ),
      ),
    );
  }
}

/// The bar at the bottom of a page with what the member can do there.
class ActionBar extends StatelessWidget {
  const ActionBar({super.key, required this.children});

  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Material(
    color: context.crush.bar,
    child: SafeArea(
      top: false,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 10, 16, 10),
        child: Row(
          spacing: 12,
          children: [for (final child in children) Expanded(child: child)],
        ),
      ),
    ),
  );
}

/// What a checked-in member can join, the most important first.
class EveningButtons extends StatelessWidget {
  const EveningButtons(this.actions, {super.key});

  final List<EveningAction> actions;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    spacing: 10,
    children: [
      for (final (index, action) in actions.indexed)
        if (index == 0)
          FilledButton(
            onPressed: () => openPath(context, action.path),
            child: Text(action.label, textAlign: TextAlign.center),
          )
        else
          OutlinedButton(
            onPressed: () => openPath(context, action.path),
            child: Text(action.label, textAlign: TextAlign.center),
          ),
    ],
  );
}

/// A row that leads somewhere.
class LinkTile extends StatelessWidget {
  const LinkTile(this.icon, this.label, {super.key, this.text, this.onTap});

  final IconData icon;
  final String label;
  final String? text;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => ListTile(
    leading: Icon(icon, color: context.crush.accent),
    title: Text(label),
    subtitle: text == null
        ? null
        : Text(text!, style: TextStyle(color: context.crush.muted)),
    trailing: const Icon(Icons.chevron_right),
    minVerticalPadding: 12,
    onTap: onTap,
  );
}

/// The screen below shows the last thing the phone heard.
class ReconnectingBar extends StatelessWidget {
  const ReconnectingBar({super.key});

  @override
  Widget build(BuildContext context) => Semantics(
    container: true,
    liveRegion: true,
    child: Container(
      width: double.infinity,
      color: context.crush.warning.withValues(alpha: 0.15),
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
      child: Text(
        context.l10n.quizReconnecting,
        textAlign: TextAlign.center,
        style: TextStyle(color: context.crush.warning),
      ),
    ),
  );
}

void showMessage(BuildContext context, String text) =>
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(SnackBar(content: Text(text)));

/// Runs something the member asked for. When it fails, says why and returns
/// null.
Future<T?> attempt<T>(BuildContext context, Future<T> Function() action) async {
  try {
    return await action();
  } on ApiException catch (error) {
    if (!context.mounted) return null;
    if (error.path case final path?) {
      await openPath(context, path);
    } else {
      showMessage(context, error.message ?? context.l10n.somethingWrong);
    }
  } on OfflineException {
    if (context.mounted) showMessage(context, context.l10n.offlineTitle);
  }
  return null;
}

/// A question before something that cannot be undone.
Future<bool> confirm(
  BuildContext context, {
  required String title,
  required String text,
  required String yes,
}) async =>
    await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(title),
        content: Text(text),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: Text(context.l10n.cancel),
          ),
          TextButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(yes),
          ),
        ],
      ),
    ) ??
    false;

/// Calls [reload] when the widget first shows, and whenever it is back on the
/// screen: from another page or tab, or from another app.
mixin ReloadsWhenShown<T extends StatefulWidget> on State<T> {
  late final AppLifecycleListener _lifecycle;
  bool _isShown = false;

  Future<void> reload();

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(
      onShow: () {
        if (_isShown) reload();
      },
    );
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final isShown =
        (ModalRoute.isCurrentOf(context) ?? true) && Visibility.of(context);
    if (isShown && !_isShown) reload();
    _isShown = isShown;
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    super.dispose();
  }
}

/// Loads something, shows it, and lets the member pull to refresh.
class DataPage<T> extends StatefulWidget {
  const DataPage({
    super.key,
    required this.load,
    required this.builder,
    this.onError,
  });

  final Future<Loaded<T>> Function() load;
  final Widget Function(BuildContext context, T data) builder;

  /// A page of its own for an expected error; null falls back to
  /// [ErrorNotice].
  final Widget? Function(Object error)? onError;

  @override
  State<DataPage<T>> createState() => DataPageState<T>();
}

class DataPageState<T> extends State<DataPage<T>>
    with ReloadsWhenShown<DataPage<T>> {
  Loaded<T>? _data;
  Object? _error;
  int _reloads = 0;

  @override
  Future<void> reload() async {
    final number = ++_reloads;
    // A slow answer must not replace a newer one.
    bool isLatest() => mounted && number == _reloads;
    try {
      final data = await widget.load();
      if (isLatest()) {
        setState(() {
          _data = data;
          _error = null;
        });
      }
    } on Exception catch (error) {
      if (isLatest()) setState(() => _error = error);
    }
  }

  void _retry() {
    setState(() => _error = null);
    reload();
  }

  @override
  Widget build(BuildContext context) {
    final data = _data;
    final error = _error;
    // Keep what is on screen when only the refresh failed.
    if (error != null && (data == null || error is ApiException)) {
      return widget.onError?.call(error) ?? ErrorNotice(error, onRetry: _retry);
    }
    if (data == null) return const Center(child: CircularProgressIndicator());
    return Column(
      children: [
        if (data.saved || error != null) const _SavedCopyBar(),
        Expanded(
          child: RefreshIndicator(
            onRefresh: reload,
            child: widget.builder(context, data.value),
          ),
        ),
      ],
    );
  }
}

class _SavedCopyBar extends StatelessWidget {
  const _SavedCopyBar();

  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    color: context.crush.warning.withValues(alpha: 0.15),
    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
    child: Text(
      context.l10n.savedCopy,
      style: TextStyle(fontSize: 13, color: context.crush.warning),
    ),
  );
}
