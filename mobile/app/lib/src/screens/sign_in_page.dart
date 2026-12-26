import 'package:flutter/services.dart' show PlatformException;
import 'package:material_ui/material_ui.dart';

import '../api.dart';
import '../scope.dart';
import '../theme.dart';
import 'events_page.dart';

/// Signs in through the browser and says so when it did not work. Returns
/// whether the member is signed in.
Future<bool> startSignIn(BuildContext context) async {
  final messenger = ScaffoldMessenger.of(context);
  final l10n = context.l10n;
  void say(String text) =>
      messenger.showSnackBar(SnackBar(content: Text(text)));
  try {
    await context.session.signIn();
    return true;
  } on PlatformException catch (error) {
    // The member closed the browser: that needs no message.
    if (error.code != 'CANCELED') say(l10n.signInFailed);
  } on OfflineException {
    say(l10n.offlineText);
  } on ApiException catch (error) {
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

  Future<void> _signIn() async {
    setState(() => _busy = true);
    await startSignIn(context);
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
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
