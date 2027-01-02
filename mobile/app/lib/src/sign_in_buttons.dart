import 'package:flutter/gestures.dart';
import 'package:flutter/services.dart' show PlatformException;
import 'package:material_ui/material_ui.dart';

import 'api.dart';
import 'outside.dart';
import 'scope.dart';
import 'theme.dart';
import 'widgets.dart';

/// Signs in through the browser, which goes straight to the [provider] if there
/// is one, or through the Facebook app. Says so when it did not work. Returns
/// whether the member is signed in.
Future<bool> startSignIn(BuildContext context, {String? provider}) async {
  final messenger = ScaffoldMessenger.of(context);
  final l10n = context.l10n;
  void say(String text) =>
      messenger.showSnackBar(SnackBar(content: Text(text)));
  try {
    final session = context.session;
    return await (provider == 'facebook' && session.canAskFacebookApp
        ? session.signInWithFacebook()
        : session.signIn(provider: provider));
  } on PlatformException catch (error) {
    // The member closed the browser: that needs no message.
    if (error.code != 'CANCELED') say(l10n.signInFailed);
  } on OfflineException {
    say(l10n.offlineText);
  } on ApiException catch (error) {
    if (error.code == 'use_browser') {
      if (!context.mounted) return false;
      final goOn = await confirm(
        context,
        title: l10n.signInInBrowserTitle,
        text: l10n.signInInBrowserText,
        yes: l10n.openBrowser,
      );
      return goOn && context.mounted && await startSignIn(context);
    }
    say(error.status == 403 ? l10n.signInNotTester : l10n.signInFailed);
  }
  return false;
}

/// Asks a visitor to sign in, above the page that they are on. Returns whether
/// they did.
Future<bool> askToSignIn(BuildContext context, String title) async {
  // The browser's sign-in page would be the only choice.
  if (context.session.signInWith.isEmpty) return startSignIn(context);
  final signedIn = await showModalBottomSheet<bool>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (context) => SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(24, 24, 24, 32),
      child: Column(
        spacing: 20,
        children: [
          Text(title, style: context.headline(24)),
          SignInButtons(
            color: context.crush.muted,
            // A message would be hidden behind the sheet.
            onDone: Navigator.of(context).pop,
          ),
        ],
      ),
    ),
  );
  return signedIn ?? false;
}

const _white = Color(0xFFFFFFFF);

/// The buttons of the website's sign-in page (`crush_lu/auth.html`) in their
/// owners' colours. The server says which ones there are, and in which order.
const _providers = {
  'luxid': (
    name: 'LuxID',
    gradient: [Color(0xFF8B5CF6), Color(0xFF3B82F6), Color(0xFF10B981)],
    back: Color(0xFF3B82F6),
    text: _white,
  ),
  'google': (
    name: 'Google',
    gradient: null,
    back: _white,
    text: Color(0xFF3C4043),
  ),
  'facebook': (
    name: 'Facebook',
    gradient: null,
    back: Color(0xFF1877F2),
    text: _white,
  ),
  'microsoft': (
    name: 'Microsoft',
    gradient: null,
    back: _white,
    text: Color(0xFF5E5E5E),
  ),
  'apple': (
    name: 'Apple',
    gradient: null,
    back: Color(0xFF000000),
    text: _white,
  ),
};

/// Every way to sign in or join.
class SignInButtons extends StatefulWidget {
  const SignInButtons({super.key, required this.color, this.onDone});

  /// Of what is written straight on the page.
  final Color color;

  /// Called after every try, with whether the member is signed in.
  final ValueChanged<bool>? onDone;

  @override
  State<SignInButtons> createState() => _SignInButtonsState();
}

class _SignInButtonsState extends State<SignInButtons> {
  /// The button that was tapped, while the member is signing in.
  String? _busy;

  Future<void> _signIn([String? provider]) async {
    setState(() => _busy = provider ?? '');
    final signedIn = await startSignIn(context, provider: provider);
    if (!mounted) return;
    setState(() => _busy = null);
    widget.onDone?.call(signedIn);
  }

  Widget _button(String id, {required Widget icon, required Widget label}) {
    final provider = _providers[id];
    final back = provider?.back ?? Colors.transparent;
    final text = provider?.text ?? widget.color;
    final gradient = provider?.gradient;
    return FilledButton(
      style: FilledButton.styleFrom(
        backgroundColor: back,
        foregroundColor: text,
        disabledBackgroundColor: back,
        disabledForegroundColor: text.withValues(alpha: 0.7),
        minimumSize: const Size(double.infinity, 50),
        padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 8),
        // White buttons end somewhere on a white page, too.
        side: BorderSide(
          color: provider == null ? text : const Color(0x33808080),
        ),
        backgroundBuilder: gradient == null
            ? null
            : (_, _, child) => DecoratedBox(
                decoration: ShapeDecoration(
                  shape: const StadiumBorder(),
                  gradient: LinearGradient(colors: gradient),
                ),
                child: child,
              ),
      ),
      onPressed: _busy == null
          ? () => _signIn(provider == null ? null : id)
          : null,
      child: Row(
        mainAxisAlignment: MainAxisAlignment.center,
        spacing: 12,
        children: [
          if (_busy == id)
            SizedBox.square(
              dimension: 22,
              child: CircularProgressIndicator(strokeWidth: 3, color: text),
            )
          else
            icon,
          Flexible(child: label),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final ids = SessionScope.of(context).signInWith
        .where(_providers.containsKey)
        .toList();
    return Column(
      spacing: 10,
      children: [
        for (final id in ids) ...[
          _button(
            id,
            icon: id == 'luxid'
                ? const _LuxidLogo()
                : Image.asset('assets/sign_in/$id.png', width: 22),
            label: id == 'luxid'
                ? const _LuxidLabel()
                : Text(l10n.continueWith(_providers[id]!.name)),
          ),
          if (id == 'luxid' && ids.length > 1)
            _Divider(l10n.orContinueWith, color: widget.color),
        ],
        _button(
          '',
          icon: Icon(ids.isEmpty ? Icons.login : Icons.mail_outline),
          label: Text(ids.isEmpty ? l10n.signIn : l10n.continueWithEmail),
        ),
        _Terms(color: widget.color),
      ],
    );
  }
}

/// Its colours are those of the button, so it needs a ground of its own.
class _LuxidLogo extends StatelessWidget {
  const _LuxidLogo();

  @override
  Widget build(BuildContext context) => DecoratedBox(
    decoration: BoxDecoration(
      color: _white,
      borderRadius: BorderRadius.circular(6),
    ),
    child: Padding(
      padding: const EdgeInsets.all(5),
      child: Image.asset('assets/sign_in/luxid.png', width: 36),
    ),
  );
}

/// LuxID is the one that verifies a member on the spot.
class _LuxidLabel extends StatelessWidget {
  const _LuxidLabel();

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(l10n.continueWith('LuxID')),
        Text(
          l10n.luxidAdvantage,
          style: const TextStyle(fontSize: 12, fontWeight: FontWeight.normal),
        ),
      ],
    );
  }
}

class _Divider extends StatelessWidget {
  const _Divider(this.text, {required this.color});

  final String text;
  final Color color;

  @override
  Widget build(BuildContext context) {
    final line = Expanded(child: Divider(color: color.withValues(alpha: 0.4)));
    return LayoutBuilder(
      builder: (context, space) => Row(
        spacing: 12,
        children: [
          line,
          ConstrainedBox(
            constraints: BoxConstraints(maxWidth: space.maxWidth - 64),
            child: Text(
              text,
              textAlign: TextAlign.center,
              style: TextStyle(color: color, fontSize: 14),
            ),
          ),
          line,
        ],
      ),
    );
  }
}

/// What somebody new agrees to. Google and the others may bring them back with an
/// account already.
class _Terms extends StatefulWidget {
  const _Terms({required this.color});

  final Color color;

  @override
  State<_Terms> createState() => _TermsState();
}

class _TermsState extends State<_Terms> {
  late final _links = {
    for (final page in ['terms-of-service', 'privacy-policy'])
      page: TapGestureRecognizer()..onTap = () => _open(page),
  };

  void _open(String page) {
    final api = context.session.api;
    openOutside(Uri.parse('${api.origin}/${api.language}/$page/'));
  }

  @override
  void dispose() {
    for (final link in _links.values) {
      link.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final names = {
      l10n.termsOfService: _links['terms-of-service'],
      l10n.privacyPolicy: _links['privacy-policy'],
    };
    final pattern = RegExp(names.keys.map(RegExp.escape).join('|'));
    final spans = <TextSpan>[];
    l10n
        .signInTerms(l10n.termsOfService, l10n.privacyPolicy)
        .splitMapJoin(
          pattern,
          onMatch: (match) {
            spans.add(
              TextSpan(
                text: match[0],
                recognizer: names[match[0]],
                style: const TextStyle(decoration: TextDecoration.underline),
              ),
            );
            return '';
          },
          onNonMatch: (text) {
            spans.add(TextSpan(text: text));
            return '';
          },
        );
    return Padding(
      padding: const EdgeInsets.only(top: 4),
      child: Text.rich(
        TextSpan(children: spans),
        textAlign: TextAlign.center,
        style: TextStyle(color: widget.color, fontSize: 12.5, height: 1.5),
      ),
    );
  }
}
