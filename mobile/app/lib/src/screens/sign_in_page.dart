import 'package:flutter/services.dart' show PlatformException;
import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../scope.dart';
import '../theme.dart';
import '../widgets.dart';
import 'events_page.dart';

/// Signs in through the browser, or [withFacebook] through the Facebook app, and
/// says so when it did not work. Returns whether the member is signed in.
Future<bool> startSignIn(
  BuildContext context, {
  bool withFacebook = false,
}) async {
  final messenger = ScaffoldMessenger.of(context);
  final l10n = context.l10n;
  void say(String text) =>
      messenger.showSnackBar(SnackBar(content: Text(text)));
  try {
    final session = context.session;
    return await (withFacebook
        ? session.signInWithFacebook()
        : session.signIn());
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

/// First screen for anyone who is not signed in.
class SignInPage extends StatefulWidget {
  const SignInPage({super.key});

  @override
  State<SignInPage> createState() => _SignInPageState();
}

class _SignInPageState extends State<SignInPage> {
  bool _busy = false;

  Future<void> _signIn({bool withFacebook = false}) async {
    setState(() => _busy = true);
    await startSignIn(context, withFacebook: withFacebook);
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    final session = SessionScope.of(context);
    return Scaffold(
      body: DecoratedBox(
        decoration: BoxDecoration(gradient: context.crush.brandGradient),
        child: SafeArea(
          child: Center(
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(28),
              child: Column(
                spacing: 18,
                children: [
                  Image.asset(
                    'assets/logo.png',
                    width: 150,
                    semanticLabel: 'Crush.lu',
                  ),
                  Text(
                    l10n.signInTitle,
                    textAlign: TextAlign.center,
                    style: context.headline(36, color: Colors.white),
                  ),
                  Text(
                    l10n.signInText,
                    textAlign: TextAlign.center,
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 16,
                      height: 1.45,
                    ),
                  ),
                  const SizedBox(height: 6),
                  FilledButton(
                    style: FilledButton.styleFrom(
                      backgroundColor: Colors.white,
                      foregroundColor: const Color(0xFF8E44AD),
                      disabledBackgroundColor: Colors.white70,
                      minimumSize: const Size(double.infinity, 56),
                    ),
                    onPressed: _busy ? null : _signIn,
                    child: _busy
                        ? const SizedBox.square(
                            dimension: 22,
                            child: CircularProgressIndicator(strokeWidth: 3),
                          )
                        : Text(l10n.signIn),
                  ),
                  if (session.canSignInWithFacebook)
                    FilledButton.icon(
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFF1877F2),
                        foregroundColor: Colors.white,
                        disabledBackgroundColor: const Color(0xFF1877F2),
                        disabledForegroundColor: Colors.white70,
                        minimumSize: const Size(double.infinity, 56),
                      ),
                      onPressed: _busy
                          ? null
                          : () => _signIn(withFacebook: true),
                      icon: const Icon(Icons.facebook, size: 26),
                      label: Text(l10n.signInFacebook),
                    ),
                  TextButton(
                    style: TextButton.styleFrom(foregroundColor: Colors.white),
                    onPressed: () => Navigator.of(context).push(
                      MaterialPageRoute<void>(
                        builder: (_) => const EventsPage(),
                      ),
                    ),
                    child: Text(l10n.lookAtEvents),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
