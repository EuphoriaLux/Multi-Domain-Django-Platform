import 'package:material_ui/material_ui.dart';

import '../scope.dart';
import '../sign_in_buttons.dart';
import '../theme.dart';
import 'events_page.dart';

/// First screen for anyone who is not signed in.
class SignInPage extends StatelessWidget {
  const SignInPage({super.key});

  @override
  Widget build(BuildContext context) {
    final l10n = context.l10n;
    return Scaffold(
      body: DecoratedBox(
        decoration: BoxDecoration(gradient: context.crush.brandGradient),
        child: SafeArea(
          child: Center(
            child: SingleChildScrollView(
              padding: const EdgeInsets.symmetric(horizontal: 28, vertical: 20),
              child: Column(
                spacing: 14,
                children: [
                  Image.asset(
                    'assets/logo.png',
                    width: 120,
                    semanticLabel: 'Crush.lu',
                  ),
                  Text(
                    l10n.signInTitle,
                    textAlign: TextAlign.center,
                    style: context.headline(32, color: Colors.white),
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
                  const SizedBox(height: 2),
                  const SignInButtons(color: Colors.white),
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
