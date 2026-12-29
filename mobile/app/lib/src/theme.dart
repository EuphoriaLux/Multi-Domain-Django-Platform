import 'package:material_ui/material_ui.dart';

/// The colours of crush.lu (`:root` in `crush_lu/base.html` and `@theme` in
/// `tailwind-src/crush_lu/tailwind-input.css`), light and dark.
@immutable
class CrushColors extends ThemeExtension<CrushColors> {
  const CrushColors({
    required this.canvas,
    required this.bar,
    required this.card,
    required this.text,
    required this.muted,
    required this.border,
    required this.accent,
    required this.button,
    this.onButton = Colors.white,
    required this.gradient,
    required this.success,
    required this.warning,
    required this.danger,
  });

  static const light = CrushColors(
    canvas: Color(0xFFEDE8F4),
    bar: Color(0xFFF0ECF5),
    card: Color(0xFFFFFFFF),
    text: Color(0xFF2C3E50),
    muted: Color(0xFF5B6B80),
    border: Color(0xFFDDD8E6),
    accent: Color(0xFF8E44AD),
    button: Color(0xFF8E44AD),
    gradient: [Color(0xFF9B59B6), Color(0xFFFF6B9D)],
    success: Color(0xFF166534),
    warning: Color(0xFF92400E),
    danger: Color(0xFFB91C1C),
  );

  static const dark = CrushColors(
    canvas: Color(0xFF0F172A),
    bar: Color(0xFF1E293B),
    card: Color(0xFF1E293B),
    text: Color(0xFFF1F5F9),
    muted: Color(0xFF94A3B8),
    border: Color(0xFF334155),
    accent: Color(0xFFC4B5FD),
    button: Color(0xFF9333EA),
    gradient: [Color(0xFF6D28D9), Color(0xFFBE185D)],
    success: Color(0xFF86EFAC),
    warning: Color(0xFFFCD34D),
    danger: Color(0xFFFCA5A5),
  );

  /// The Event Lobby (`--color-lobby-*`): a dark room, in which only the photos
  /// and the signals are bright.
  static const lobby = CrushColors(
    canvas: Color(0xFF191022),
    bar: Color(0xFF241732),
    card: Color(0xFF241732),
    text: Color(0xFFF3EDF8),
    muted: Color(0xFFA896B8),
    border: Color(0xFF362447),
    accent: Color(0xFFFF6B9D),
    button: Color(0xFFFF6B9D),
    onButton: Color(0xFF191022),
    gradient: [Color(0xFF6D28D9), Color(0xFFBE185D)],
    success: Color(0xFF86EFAC),
    warning: Color(0xFFF0A868),
    danger: Color(0xFFFCA5A5),
  );

  final Color canvas;
  final Color bar;
  final Color card;
  final Color text;
  final Color muted;
  final Color border;
  final Color accent;
  final Color button;
  final Color onButton;
  final List<Color> gradient;
  final Color success;
  final Color warning;
  final Color danger;

  LinearGradient get brandGradient => LinearGradient(
    begin: Alignment.topLeft,
    end: Alignment.bottomRight,
    colors: gradient,
  );

  /// Text colour of a status label the server marks success, warning or info.
  Color tone(String name) => switch (name) {
    'success' => success,
    'warning' => warning,
    'danger' => danger,
    'muted' => muted,
    _ => accent,
  };

  @override
  CrushColors copyWith() => this;

  @override
  CrushColors lerp(CrushColors? other, double t) =>
      other == null || t < 0.5 ? this : other;
}

extension CrushTheme on BuildContext {
  CrushColors get crush => Theme.of(this).extension<CrushColors>()!;

  /// Fraunces, the website's headline font.
  TextStyle headline(double size, {Color? color}) => TextStyle(
    fontFamily: 'Fraunces',
    fontVariations: const [FontVariation('wght', 600)],
    fontSize: size,
    height: 1.15,
    letterSpacing: -0.3,
    color: color ?? crush.text,
  );
}

ThemeData crushTheme(Brightness brightness, {CrushColors? palette}) {
  final colors =
      palette ??
      (brightness == Brightness.dark ? CrushColors.dark : CrushColors.light);
  final scheme =
      ColorScheme.fromSeed(
        seedColor: const Color(0xFF9B59B6),
        brightness: brightness,
      ).copyWith(
        primary: colors.accent,
        surface: colors.canvas,
        onSurface: colors.text,
        onSurfaceVariant: colors.muted,
        outline: colors.border,
        error: colors.danger,
      );
  const pill = StadiumBorder();
  final base = ThemeData(brightness: brightness, colorScheme: scheme);
  final buttonText = base.textTheme.labelLarge!.copyWith(
    fontSize: 16,
    fontWeight: FontWeight.w600,
  );

  return base.copyWith(
    scaffoldBackgroundColor: colors.canvas,
    extensions: [colors],
    cardTheme: CardThemeData(
      color: colors.card,
      elevation: 0,
      margin: EdgeInsets.zero,
      clipBehavior: Clip.antiAlias,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
    ),
    chipTheme: ChipThemeData(
      backgroundColor: colors.card,
      selectedColor: colors.accent.withValues(alpha: 0.16),
      checkmarkColor: colors.accent,
      side: BorderSide(color: colors.border),
      shape: pill,
    ),
    navigationBarTheme: NavigationBarThemeData(
      backgroundColor: colors.bar,
      elevation: 0,
      indicatorColor: colors.accent.withValues(alpha: 0.14),
      iconTheme: WidgetStateProperty.resolveWith(
        (states) => IconThemeData(
          color: states.contains(WidgetState.selected)
              ? colors.accent
              : colors.muted,
        ),
      ),
      labelTextStyle: WidgetStateProperty.resolveWith(
        (states) => TextStyle(
          fontSize: 12,
          fontWeight: FontWeight.w600,
          color: states.contains(WidgetState.selected)
              ? colors.accent
              : colors.muted,
        ),
      ),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        backgroundColor: colors.button,
        foregroundColor: colors.onButton,
        minimumSize: const Size(64, 50),
        shape: pill,
        textStyle: buttonText,
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        foregroundColor: colors.accent,
        minimumSize: const Size(64, 50),
        side: BorderSide(color: colors.accent, width: 2),
        shape: pill,
        textStyle: buttonText,
      ),
    ),
    progressIndicatorTheme: ProgressIndicatorThemeData(color: colors.accent),
    // The border colour is too faint for the outline of a switch.
    switchTheme: SwitchThemeData(
      thumbColor: WidgetStateProperty.resolveWith(
        (states) =>
            states.contains(WidgetState.selected) ? Colors.white : colors.muted,
      ),
      trackColor: WidgetStateProperty.resolveWith(
        (states) =>
            states.contains(WidgetState.selected) ? colors.button : colors.card,
      ),
      trackOutlineColor: WidgetStateProperty.resolveWith(
        (states) => states.contains(WidgetState.selected)
            ? colors.button
            : colors.muted,
      ),
    ),
  );
}

/// The colour of a team as the website writes it, such as #8E44AD.
Color teamColor(String hex) =>
    Color(int.parse('FF${hex.replaceFirst('#', '')}', radix: 16));
