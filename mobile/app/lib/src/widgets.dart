import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'dates.dart';
import 'models.dart';
import 'scope.dart';
import 'theme.dart';
import 'web_page.dart';

/// Page frame with the website's gradient bar.
class CrushScaffold extends StatelessWidget {
  const CrushScaffold({
    super.key,
    this.title,
    this.actions,
    this.bottom,
    required this.body,
  });

  /// Without a title the bar shows the logo.
  final String? title;
  final List<Widget>? actions;
  final Widget? bottom;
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
      title: title == null
          ? const _Brand()
          : Text(
              title!,
              style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600),
            ),
      actions: actions,
    ),
    body: body,
    bottomNavigationBar: bottom,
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
      const Text(
        'Crush.lu',
        style: TextStyle(fontSize: 22, fontWeight: FontWeight.w700),
      ),
    ],
  );
}

class Pill extends StatelessWidget {
  const Pill(this.label, {super.key, this.color, this.filled = false});

  final String label;
  final Color? color;
  final bool filled;

  @override
  Widget build(BuildContext context) {
    final tint = color ?? context.crush.accent;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      decoration: ShapeDecoration(
        shape: const StadiumBorder(),
        color: filled ? tint : tint.withValues(alpha: 0.12),
      ),
      child: Text(
        label,
        style: TextStyle(
          fontSize: 12,
          fontWeight: FontWeight.w600,
          color: filled ? Colors.white : tint,
        ),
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
      // Consent, a ban, a check for testers: the website explains each on its
      // own page, so open that instead of guessing here.
      ApiException(status: 403) => Notice(
        title: l10n.needsAnswer,
        text: l10n.needsAnswerText,
        actions: [
          FilledButton(
            onPressed: () async {
              final language = Localizations.localeOf(context).languageCode;
              await openWebPage(context, '/$language/dashboard/');
              onRetry();
            },
            child: Text(l10n.openPage),
          ),
        ],
      ),
      _ => Notice(
        icon: Icons.error_outline,
        title: l10n.somethingWrong,
        actions: [retry],
      ),
    };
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

class DataPageState<T> extends State<DataPage<T>> {
  Loaded<T>? _data;
  Object? _error;

  @override
  void initState() {
    super.initState();
    reload();
  }

  Future<void> reload() async {
    try {
      final data = await widget.load();
      if (mounted) {
        setState(() {
          _data = data;
          _error = null;
        });
      }
    } on Exception catch (error) {
      if (mounted) setState(() => _error = error);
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
