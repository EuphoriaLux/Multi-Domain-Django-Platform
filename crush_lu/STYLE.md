# Crush.lu Style Guide

The canonical reference for visual choices on Crush.lu. Read this before
adding a new page, partial, or CSS class. If you see something on a screen
that contradicts this document, the screen is wrong — fix it or open an
issue, don't add a new variant.

This file is **scoped to Crush.lu**. Other platforms in the multi-domain
project (Vinsdelux, Entreprinder, Power-up, etc.) are not bound by it,
though they share `azureproject/` infrastructure.

---

## 0. Where page-only CSS lives

`tailwind.css` (built from `tailwind-input.css`) is loaded on every page, so
CSS that only one family of pages needs lives in a feature stylesheet instead:
`tailwind-src/crush_lu/features/journey.css` (journey, gifts, rewards, advent
poem/gift doors) and `features/marketing.css` (about, how it works, Crush Coach,
Crush Connect). Each starts with `@reference "../tailwind-input.css";` (so
`@apply` and theme tokens still work), builds to `static/crush_lu/css/<name>.css`
via `npm run build:css` and is linked from the page's `extra_css` block.
A new rule used by only those pages goes in the feature file; anything shared
stays in `tailwind-input.css`. `npm run watch:css` only watches the base\nbundle: while editing a feature file also run `npm run watch:css:journey` or\n`npm run watch:css:marketing` (or `npm run build:css:features` once). Feature files load AFTER `tailwind.css`, so a
rule moved out must not share a class with a later rule left behind.

---

## 1. Design tokens

### Colors

Brand palette lives in `tailwind-src/crush_lu/tailwind-input.css` `@theme`
block. Two parallel naming systems exist for valid reasons — use the right
one for the context:

| You're writing… | Use… | Where it lives |
| --- | --- | --- |
| Tailwind utility classes (`bg-crush-purple`, `text-crush-purple-dark`) | `--color-crush-*` from `@theme` | Generated into utilities at build time. |
| Inline `style="…"` in a request-rendered HTML template (dark-mode-aware) | `var(--crush-purple)` | Declared in the critical-CSS `<style>` block of `crush_lu/base.html` (`:root` + `html.dark`), and again in the legacy `:root` of `tailwind-input.css` (search `--crush-purple:`). |
| Inline `style="…"` in an email template or the Django admin context | `{{ brand.purple }}` via `{% load crush_brand %}` | `crush_lu/templatetags/crush_brand.py`. |
| Plain CSS inside `crush_lu/static/crush_lu/css/admin-custom.css` | `var(--crush-purple)` | Re-declared in the file's `:root`. Admin pages do NOT load `tailwind.css`. |

When you change a brand color, update **all** of those locations: five
places, because the second row lives in two files.

**Seasonal token (not a brand color):** `--color-advent-red` (`#c41e3a`) is the
Christmas red of the advent pages — day badge, progress bar, available doors,
QR button. Use `bg-advent-red` / `text-advent-red`, or `var(--color-advent-red)`
in an advent `<style>` block; never the hex. It lives only in the `@theme`
block and is scoped to `crush_lu/advent/`; don't use it elsewhere.

### Surfaces

The page canvas is lavender (`--bg-primary`, `#EDE8F4`; slate in dark mode).
Cards, inputs and sheets are **true white** on top of it, so a card is simply
`bg-white dark:bg-gray-800`. `bg-surface-card` is the same white under a name
that says what it is for.

`bg-white` used to be re-pointed to a lavender tint, which left cards lavender
on lavender; that remap is gone. For a tinted tile *inside* a white card use
`bg-crush-light` or a `bg-purple-50`-style tint, not white.

### Border radius

crush.lu is rounder than Tailwind's defaults. The scale is set in the `@theme`
block of `tailwind-input.css`, so the utilities below render these values:

| Utility | Value | Tailwind default |
| --- | --- | --- |
| `rounded-sm` | 8 px | 4 px |
| `rounded-md` | 12 px | 6 px |
| `rounded-lg` | 15 px | 8 px |
| `rounded-xl` | 20 px | 12 px |
| `rounded-2xl` | 25 px | 16 px |
| `rounded-3xl` | 28 px | 24 px |

Which step to use:

| Element | Class |
| --- | --- |
| Cards, modals, prominent panels | `rounded-2xl` (member pages: `rounded-xl` through `.app-card`, see §2c) |
| Inputs, buttons (non-pill), small panels | `rounded-xl` |
| Subtle/nested boxes | `rounded-lg` |
| Avatars, status badges, pill buttons | `rounded-full` |
| Hero "soft card" brand-feel surfaces | `rounded-crush-lg` (15 px) |
| Pill-shaped CTA on full-bleed gradient hero | `rounded-crush-pill` (50 px) |

Don't write arbitrary radii (`rounded-[14px]`) for new work; pick a step.

`rounded-crush-sm`, `rounded-crush-md`, `rounded-crush-xl`, `rounded-crush-2xl`
were removed in 2026 as dead code — don't reintroduce them.

### Shadows

| Use | Class |
| --- | --- |
| Resting card (not on member pages, §2c) | `shadow-crush-sm` |
| Hover-lifted card | `shadow-crush-md` |
| Floating panel, sticky drawer | `shadow-crush-lg` |
| Brand-tinted purple glow (rare; spotlight CTA) | `shadow-crush-purple` |
| Brand-tinted pink glow (rare; spotlight CTA) | `shadow-crush-pink` |

Don't reach for arbitrary `shadow-[…]`. If a needed shadow isn't here,
add it to `@theme` and document it in this table.

### Typography

`h1`–`h6` defaults are set in `tailwind-input.css` `@layer base`. Use semantic
heading levels and trust the defaults. Override only when:

- The page is a **hero/marketing surface** — then bump h1 with the editorial
  `font-display` (Fraunces) per existing landing-page patterns.
- A **card title** needs to be slightly smaller — use `.card-title` (defined in
  `tailwind-input.css`).
- The page is a **signed-in member page**: `.app-headline`, `.app-title` and
  `.app-section-title` (§2c).

Don't sprinkle `text-2xl`/`text-3xl`/`text-4xl` on every page heading. The
defaults already give you a consistent scale.

### Motion

One easing and three durations. Both are tokens in `tailwind-input.css`
(`@theme` and the `:root` beside `--color-surface-card`).

| Step | Duration | Use for | In a template | In CSS |
| --- | --- | --- | --- | --- |
| fast | 120ms | Press feedback, small state changes | `duration-[120ms]` | `var(--duration-fast)` |
| base | 200ms | Hover, colour, reveal (the default) | nothing, see below | `var(--duration-base)` |
| slow | 320ms | Panels, sheets, drawers | `duration-[320ms]` | `var(--duration-slow)` |

- **A bare `transition`, `transition-colors`, `transition-transform` or
  `transition-opacity` already runs at 200ms on the house curve.** Add a
  `duration-*` only for the fast or slow step, and don't add `ease-*` unless a
  leave animation needs `ease-in`.
- The curve is `ease-crush` (`cubic-bezier(0.2, 0, 0, 1)`), `var(--ease-crush)` in CSS.
- **Don't use `transition-all`.** It animates layout and paint properties you
  did not mean to. `transition` covers colour, opacity, shadow and transform.
- Pressed state: buttons scale to `0.97`, tappable cards (`.card-tappable`) to `0.98`.
- Nothing on a core surface (navigation, cards, lists) animates forever. An
  attention pulse runs two or three times and rests.
- Reduced motion is handled globally: the stylesheet stops CSS animation and
  transitions, `core.js` freezes SVG (`<animate>`) artwork, and page
  cross-fades are off. New motion needs no extra guard unless it is driven
  from JavaScript.
- Page changes cross-fade through `@view-transition` (PAGE TRANSITIONS in
  `tailwind-input.css`). Don't add per-link transition attributes.

---

## 2. Buttons

Four canonical variants. Pick by **role**, not by color preference.

| Variant | Class | When |
| --- | --- | --- |
| **Primary CTA (gradient)** | `.btn-crush-primary` | The single hero conversion CTA per page — "Submit profile", "Send spark", "Join event". Exactly one per page. |
| **Solid** | `.btn-crush-solid` | Any other primary action on the page: "Save", "Confirm", "Continue". Same shape/size as `.btn-crush-primary` without the gradient, so the gradient stays meaningful. Filled with `crush-purple-dark` (not `crush-purple`) so small text passes 4.5:1. |
| **Outline** | `.btn-crush-outline` | Secondary actions: "Cancel", "View details", "Edit". |
| **Destructive** | `.btn-danger` | Irreversible/destructive actions: "Delete", "Remove", "Block". |

Modifiers:

| Modifier | Class | Use |
| --- | --- | --- |
| Small | `.btn-sm` | Inline buttons, table rows, dense UI. |
| Large | `.btn-lg` | Onboarding moments where the CTA needs visual weight. |
| Full-width | `.btn-block` | Mobile forms, modals. |
| Link-styled | `.btn-link` | "Forgot password?", "Use a different account" — actions that read as inline links. |

> **Cascade caveat — `.btn-crush-outline` / `.btn-crush-secondary` are unlayered.**
> Those two are plain CSS near the bottom of `tailwind-input.css`, not `@apply`
> rules inside `@layer components` like `.btn-crush-primary` / `.btn-crush-solid`.
> Unlayered CSS beats *all* layered CSS regardless of specificity or source
> order, so any property those two declare — `padding`, `display`, `border`,
> `background`, `color`, `font-weight`, `border-radius` — silently wins over a
> Tailwind utility or modifier that sets the same property. It fails quietly:
> the class is on the element, it just does nothing.
>
> `.btn-sm` / `.btn-lg` are affected (both set `padding`) and are restored by
> explicit unlayered `.btn-crush-outline.btn-sm` / `.btn-lg` rules next to the
> `.inline-flex` restoration. `.btn-block` and `text-*` are **not** affected —
> neither button rule declares `width` or `font-size`, so those land normally.
>
> Consequences when touching these two variants:
> - Adding a new modifier that sets a property they declare? Add a matching
>   unlayered `.btn-crush-outline.<modifier>` rule, or it will be inert.
> - Don't "fix" this with a blanket unlayered rule for properties that aren't
>   actually broken — an unlayered `width` would break the
>   `btn-block w-full sm:w-auto` responsive idiom.
> - Ad-hoc padding utilities (`btn-crush-outline px-6 py-2`) are still inert;
>   there is no finite rule set that covers arbitrary utilities. Use `.btn-sm`
>   / `.btn-lg`, or restructure the variant into `@layer components`.

### Legacy button classes (do not use in new code)

These still exist for backwards compatibility with coach and admin templates
but are **deprecated** for new user-facing work:

- `.btn-primary`, `.btn-secondary` — old, smaller sizing than the `crush-*` variants.
- `.btn-outline-primary`, `.btn-outline-secondary`, `.btn-outline-danger` — superseded by `.btn-crush-outline` (and inline status overrides where necessary).
- `.btn-success`, `.btn-warning`, `.btn-info` — superseded by tone-tinted `.btn-crush-solid` + an inline `bg-*` override when you genuinely need a non-purple solid CTA (rare).

If you find yourself reaching for one of these in a new file, ask whether
the new file should be migrated to the canonical four.

### Third-party brand buttons (exception)

Sign-in buttons for an external identity provider wear **that provider's**
brand, not ours: `.social-login-btn` plus `.google-btn`, `.facebook-btn`,
`.microsoft-btn`, `.apple-btn`, `.linkedin-btn` or `.luxid-btn` (all in
`tailwind-input.css`). `.luxid-btn` is shared by `crush_lu/auth.html` and
`account/login_crush.html`; neither adds its own gradient utilities. The LuxID gradient (`#8B5CF6 → #3B82F6 → #10B981`) is
the one sanctioned non-brand gradient: it lives only in `.luxid-btn`, never
inline, and does not count against the one-gradient-CTA rule. Only render a
provider button, or copy that promises it, when that provider is configured
(`socialaccount_providers|has_luxid` from `social_tags`).

---

## 2b. Crush Connect wizard components (`.connect-*`)

The Crush Connect onboarding wizard and its shared step partials (also reused
by the Connect profile editor) follow a dedicated, product-designed component
set defined in `tailwind-input.css`. These are the **sanctioned** classes for
that surface — use them there rather than re-deriving inline utilities, and
don't spread them to unrelated pages.

| Class | Role | Notes |
| --- | --- | --- |
| `.connect-card` | The focused step card | True-white (`--color-surface-card`) on the lavender wizard canvas. Deliberately `rounded-3xl` (28 px) + `shadow-crush-md` — a documented exception to the resting-card defaults (`rounded-2xl` / `shadow-crush-sm`), because the wizard is a full-screen, single-focus onboarding surface, not an in-page card. |
| `.connect-card-title` | Step heading | `font-display` (Fraunces) 22 px. The card-title of this surface; don't hand-roll `text-[22px]`. |
| `.connect-selectable` | Shared option state | Drives default/hover/checked/disabled for peer-checked options via the general-sibling (`~`) combinator. Compose with a layout class below. |
| `.connect-tile` | Emoji option tile | 3-per-row grids; `rounded-[14px]` (a design-specified radius unique to these tiles). |
| `.connect-chip` | Trait / interest pill | `rounded-full`, `min-h-10` (40 px tap target). |
| `.connect-btn-secondary` | Wizard "Back" pill | The neutral white/gray-bordered secondary paired with `.btn-crush-primary` Continue in the wizard footer. The **only** sanctioned secondary outside `.btn-crush-outline`, scoped to the Connect wizard where the design calls for a neutral (not purple-outline) back action. |

Tokens introduced for this surface (in `tailwind-input.css`):

- `--color-surface-card: #fff` — true white for cards on the lavender canvas
  (`bg-surface-card`). `bg-white` is the same white; see "Surfaces" in §1.
- `--bottom-nav-height` — the mobile tab-bar height; consumed by the bar and
  by anything that must clear it (bottom-anchored toasts).
- `--text-muted` — secondary copy on the lavender surfaces: gray-600 in
  light, gray-400 in dark. Use the `text-muted-fg` utility instead of
  `text-gray-500` (which only reaches ~4.0:1 on `#ede8f4`). The mobile tab
  bar's inactive labels use it too. The legacy `.text-muted` class maps to
  the same token, so don't pair it with a `dark:text-*` override.

### Journey, gift and advent surfaces

Journey and gift pages (`journey/journey_base.html`, `journey/gift_base.html`,
`journey/journey_selector.html`) follow the member's theme: light is a light
lavender page, dark keeps the navy one (`body.journey-bg` in
`tailwind-input.css`). They were an always-dark surface until UX Wave 5 (WP14);
do not put `theme_lock` back on them. Inside `<main>` the light theme re-points
`--color-white` (Tailwind's `text-white` / `border-white/NN` / `bg-white/NN`) and
`--jy-w` / `--jy-b` (the literal white/black alpha glass in the journey CSS) to
ink, and coloured surfaces (gradient buttons, badges) restore white. New
journey CSS should use `rgb(var(--jy-w) / A)` instead of `rgba(255, 255, 255, A)`.

Advent pages (`advent/advent_base.html`) stay a night-mode experience. They
fill `base.html`'s `{% block theme_lock %}` with ` class="dark" data-theme-lock="dark"`,
so the global chrome (navbar, tab bar, install card, toasts) takes its dark
variant. `theme-manager.js` keeps `.dark` there without overwriting the saved
preference, and the theme toggles are disabled with an explanation.

---

## 2c. Member pages in the app's look (`.app-*`)

The signed-in member pages on a phone follow the Flutter app (`mobile/app`;
`lib/src/theme.dart` and `widgets.dart` are the reference). Home, Events, the
event page and ticket, My Events, the Connect pages with Connect Week and the
chat, Crush ID, the profile and account lists and Coaching use it. Coach pages keep their own layout and only
share the frame (top bar and tab bar). Use these classes for a new member page:

| Class | Role |
| --- | --- |
| `.app-headline` | The page's own h1: greeting, event name. Fraunces, 30 px. |
| `.app-title` | Heading of a card or a section with a voice. Fraunces, 22 px. |
| `.app-section-title` | Plain heading above a group or inside a list card. Inter, 17 px. |
| `.app-card` | Flat card: `rounded-xl`, no border, no shadow. |
| `.app-list` / `.app-row` | One card holding rows with a hairline between them. Settings rows keep `.section-edit-card`. Rows never get a box of their own. |
| `.app-line`, `.app-line-date` | Icon + one fact (date, place, ages). The date line carries the accent. |
| `.app-pill` + `-success`, `-warning`, `-danger`, `-muted` | Soft label. No gradient labels. |
| `.app-icon`, `.app-icon-warning` | Round icon tile, always in the one accent, never a colour per item. |
| `.app-link`, `.app-link-danger` | Quiet 44 px action beside or under the button. The danger variant is how a member page offers Cancel or Leave; `.btn-danger` stays for the confirming step. |
| `.app-segment` (+ `.app-segment-guess`) | A choice of two or three, side by side: labels holding an `sr-only` radio and a `<span>`. `-guess` keeps Yes green and No red. |
| `.app-tabs`, `.app-tab` | Underline tabs; mark the open one with `aria-selected` or `aria-current="page"`. |

Rules that make it read as the app:

- **One filled button per card**, full width on a phone (`w-full`, on wide
  screens `lg:w-auto lg:min-w-72`). Everything else in the card is an `.app-link`.
- **One accent**: `var(--app-accent)` (`crush-purple-dark`, `purple-300` in
  dark mode) and its 14% tint `var(--app-tint)`. The brand gradient is for the
  top bar, `.btn-crush-primary` and one hero surface (welcome, Premium, ticket head).
- A nested tinted box uses `rounded-lg` and no border.
- The top bar names the page through `{% block mobile_page_title %}`. A page
  that a bottom tab opens also fills `{% block mobile_tab_root %}1{% endblock %}`:
  it gets the title without a Back arrow. Its own h1 is then `max-lg:sr-only`.
  An in-page back link carries `data-mobile-breadcrumb` (or `data-mobile-back`)
  so a phone shows only the arrow in the bar.

Connect has a few parts of its own (`static/crush_lu/css/connect-mobile.css`):

- **A member's card** is photo, name and age range, facts, action, in that order:
  `_member_photos.html` (one photo per swipe, dots, a tap opens it full screen)
  and `_member_facts.html` (badges, languages, interests). Nothing is laid over
  the photo except the name on "Today" (`.connect-day-card`).
- **Swipe questions** (`.connect-deck`, `connectGateCard`): right is yes, left is
  no, with two buttons for the same. They only fill the form below them, which
  shows all answers before saving and works without JavaScript.
- **The chat** fills the screen: `{% block mobile_page_photo %}` puts the
  partner's photo in the top bar, `{% block bottom_nav %}{% endblock %}` takes
  the tab bar away, and only the messages scroll. A form belongs in a sheet
  (`<dialog class="crush-confirm">`), not between the bar and the messages.
- How many wait: `.connect-count`, never a number in brackets.

---

## 3. Forms

Use the shared form-field partial. It renders `<label>` + input + errors +
help text with a consistent visual structure, includes the required-marker,
and respects dark mode.

```django
{% trans "Be as specific as possible." as field_help %}
{% include "crush_lu/components/form_field.html" with field=form.sender_description help=field_help %}
```

Args (see the partial's docstring for the full contract):

- `field` *(required)* — bound Django form field.
- `label` — override the field's label; pass `""` to suppress.
- `help` — extra help text (in addition to `field.help_text` if set).
- `size` — `"sm"` for the compact secondary label used by sub-fields inside a
  grouped control (e.g. the From/To pair of an age range).
- `label_class`, `field_class` — extra classes appended.

Don't manually compose `<label>` + `{{ field }}` + error markup in new
templates. If the partial doesn't fit, extend it — don't fork it.

For hand-rolled inputs where the partial genuinely can't work (e.g. Alpine
bindings on the element), use `.input-crush` for inputs/textareas and
`.form-select` for selects. Never write `form-control` in a template —
`test_tailwind_migration` bans it as a legacy Bootstrap class.

---

## 4. Component partials

Reusable visual primitives live in `crush_lu/templates/crush_lu/components/`.
Reach for these before composing inline:

| Partial | Purpose |
| --- | --- |
| `components/profile_photo.html` | Avatar with `initials` (default) or `icon` fallback. Sizing/shape via `css_class`. Use the `{% profile_photo %}` inclusion_tag from `crush_media` rather than `{% include %}`. It adds `object-face`; a member photo rendered any other way (raw `<img>`, JS) needs `object-cover object-face` too, so a cropped frame keeps the face instead of the centre. |
| `components/form_field.html` | Form field (label + input + errors + help). `{% include "crush_lu/components/form_field.html" with field=form.x %}`. |
| `components/status_badge.html` | `.badge` with tone + icon + label + optional suffix. Prefer the convenience tag below over hand-rolling. |
| `components/htmx_spinner.html` | The shared `<span class="htmx-indicator">` + loading icon. Pair with a sibling `<span class="htmx-hide-on-request">` carrying the resting label. |
| `components/page_header.html` | Drill-down page title (`title`, `subtitle`, `tone="danger"`). One h1 scale; members on mobile get it screen-reader-only because the top bar shows it — so pair it with `{% block mobile_page_title %}` (which also gives the top bar its Back button). |
| `components/toggle.html` | On/off switch: a real `role="switch"` checkbox + painted track, wrapped in its `<label>`. `tone` = `purple` (default) / `green` / `red` (destructive; also reddens the label), `inline` for the compact one-line row. |

### Toggle switches

New on/off settings go through the toggle partial — don't paste the
`w-11 h-6 … after:content-['']` track inline. The copies this replaced had a
`dark:bg-gray-800` track, so the OFF state vanished on dark cards; the partial
owns the `dark:bg-gray-600` fix in one place.

The legacy `.peer-toggle` / `.peer-toggle-purple` / `.peer-toggle-red` CSS
classes (`tailwind-input.css`) no longer have a template caller (the last,
`partials/edit_account_notifications.html`, moved onto the partial in UX
Wave 4 · WP9a). Don't use `.peer-toggle` in new code.

```django
{% include "crush_lu/components/toggle.html" with name="email_marketing" checked=email_prefs.email_marketing label=_("Marketing & Promotions") help=_("Newsletters, special offers, and promotions") %}
{% include "crush_lu/components/toggle.html" with checked=sub.notify_new_messages input_class="push-pref-toggle" subscription_id=sub.id pref_key="newMessages" label=_("New Messages") %}
```

Beyond `name` / `checked` / `label` / `help` it takes `id`, `value`,
`disabled`, `input_class` (JS hook classes only, never styling), the
`pref_key` / `subscription_id` data attributes the push-preference
components read, and `x_checked` / `x_change` for a bare-name Alpine binding
(CSP build). Full contract in the partial's docstring.

### Status-badge mapping (connections)

Use the `connection_status` inclusion_tag rather than re-writing if/elif
chains in templates:

```django
{% load connection_status %}
{% connection_status_badge connection %}
{% connection_status_badge connection show_coach=True %}
```

The (label, tone, icon) mapping lives in
`crush_lu/templatetags/connection_status.py` — extend that file when adding
a new EventConnection status, not the templates.

### Naming convention

`crush_lu/templates/crush_lu/components/<thing>.html`. No leading underscore
(consistent with the existing `profile_photo.html`). Always `{% load i18n %}`
at the top — never assume the caller has loaded it.

---

## 5. The "do-not-edit" list

Some files are legacy / parked and should NOT be touched casually:

- `crush_lu/static/crush_lu/css/components/profile-creation.css` — onboarding
  wizard. References several undefined CSS variables. Listed in its file
  header. Will be modernised when the onboarding flow comes back in scope.
- `crush_lu/components/` (Python files) — abandoned `django_components`
  scaffolding (`Card`, `Button`, `Alert`). Zero call sites. Do NOT extend it;
  use `{% include %}` partials instead.
- `crush_lu/static/crush_lu/js/photoUpload` (the Alpine component) — to be
  marked deprecated in Phase 5; new photo uploads should use `photoPicker`.

---

## 6. Brand-related Python helpers

- **`crush_lu.templatetags.crush_brand`** — `{% brand_colors as brand %}`.
  Returns the brand color dict for inline `style="…"` usage in templates
  rendered via `render_to_string()` (emails, allauth pages — places where
  Django context processors don't fire and CSS vars aren't reliable).

- **`crush_lu.templatetags.connection_status`** — `{% connection_status_badge connection %}`.
  Single source of truth for the EventConnection.status → badge mapping.
  Extend the dict in `connection_status.py` to add new statuses; don't add
  more if/elif chains in templates.

---

## 7. Alpine.js primitives

Four mixin factories are documented below. `makeTabs`, `makeConfirm` and
`makeModal` live in `crush_lu/static/crush_lu/js/alpine/shared.js`, which
bundle entries import (`import { makeModal, mixin } from "./shared.js";`);
`makePushStatusCheck` serves only the push settings cards and stays in
`core.js`. Compose them inside your named Alpine.data component with the
**`mixin`** helper (also in `shared.js`). They are not themselves
Alpine.data registrations because the CSP build cannot pass arguments via
`x-data`.

Components live in per-feature bundles in the same folder: `core.js`
(shell and site-wide components, loaded by `base.html`) and `coach.js`,
`quiz.js`, `journey.js`, `connect.js`. A page that uses a feature component
loads its bundle in `{% block pre_alpine_js %}` with
`{% include "crush_lu/partials/alpine_bundle.html" with bundle="coach" %}`
(never `extra_js`, which runs after Alpine starts). Run `npm run build:js`
and commit the `.min.js` files after editing a bundle.

**Do not use `Object.assign` or spread (`...`)** to compose with these
— both evaluate the source's getters during the copy (with the wrong
`this`), turning live `get isFoo()` accessors into dead `undefined`
data properties. Use `mixin(target, source)` — it copies descriptors
via `Object.defineProperties` so accessors stay live and resolve
against the final composed `this`.

### `makeTabs(initial, names)`

State + `setTab(name)` + `isTabActive(name)`. Used by `eventTabs` (line ~1100).
Extend with template-facing aliases (e.g. `showUpcoming`, `upcomingTabClass`)
in your wrapper.

```js
Alpine.data("myTabs", () =>
    mixin(makeTabs("first", ["first", "second"]), {
        get isFirst() { return this.isTabActive("first"); },
        showFirst() { this.setTab("first"); },
        showSecond() { this.setTab("second"); },
    }),
);
```

### `makeConfirm({ autoSubmit })`

Two-state idle/confirming flow. `request()` to enter the confirming state,
`cancelConfirm()` to back out, `proceed()` to finalize. When
`autoSubmit !== false`, `proceed()` submits the enclosing `<form>`. Used by
`sparkConfirm` (line ~10920) with `autoSubmit: false` because the panel
makes its own HTMX call instead.

### `makeModal(initiallyOpen)`

`showModal()` / `hideModal()` / `toggleModal()` plus `isModalOpen` /
`isModalClosed` getters. Reach for this rather than rolling a one-off
`x-data="{ open: false }"`.

### `makePushStatusCheck()`

The push settings cards' status probe, composed into `pushPreferences` and
`coachPushPreferences`. The host component supplies `isLoading`,
`isSupported`, `_checkStatus()` and `_retryDeviceMatch()`; its
`_checkStatus()` calls `this._runStatusCheck(probe)`, where `probe(finish)`
runs the component's own check and calls `finish()` once it has an answer.
An unsupported browser settles at once without probing. If `finish()` has
not run after 3 s the "Checking…" state gives way to `showCheckTimedOut`
(a "couldn't check" notice with a Retry that calls `retryStatusCheck()`);
a late answer still settles the card. "Not supported" always wins over the
timed-out notice.

### Deprecated Alpine components (do not use in new code)

| Component | Replace with | Reason |
| --- | --- | --- |
| `photoUpload` | `photoPicker` | 3-slot hardcoding, no HTMX upload. Console.warn at runtime. Kept alive for the onboarding wizard while that flow is parked. |

---

## 8. Notifications

Two systems exist today; the long-term direction is one.

- **`Alpine.store('toasts')`** — corner toast UI, used by HTMX responses
  (`HX-Trigger: showToast` and `window.dispatchEvent('show-toast', …)`)
  and any new JS that needs to surface a message. Source:
  `crush_lu/static/crush_lu/js/toast-component.js`. Container:
  `crush_lu/templates/crush_lu/shared/toast.html`.
- **Inline Django messages banner** — a `{% if messages %}` block in
  `base.html` (search `x-data="flashMessage"`) that renders prominent top-of-page banners
  for `messages.success(...)` etc. Kept as-is for now because removing
  it visually changes every page that uses `messages.success`. Phase 6
  did not consolidate the two channels — see "Pending consolidation"
  below.

Pick the toast store for any NEW notification surface. Only call
`messages.success/error/warning(...)` if you genuinely want the
top-of-page banner treatment, and prefer the toast store if you don't.

### Prompt queue (`Alpine.store('prompts')`)

Unsolicited prompts share one queue (`js/alpine/core.js`) that shows **at most
one at a time**, in this order: **`cookie`** (the shared cookie sheet, which has no
Alpine and dispatches a `cookie-banner-toggle` document event), **`messages`**
(`base.html` flash messages, `x-data="flashMessage"`: each visible one holds the
slot until dismissed or auto-hidden, and messages themselves are never hidden),
**`install`** (the offer of the app in the phone's store) and **`push`** (the push activation prompt).
A prompt calls `Alpine.store("prompts").set(name, on)` and binds `x-show` to a
getter that also checks `isActive(name)`; `install`/`push` wait for DOMContentLoaded.
Anchor bottom prompts with `.prompt-above-nav` (clears `.bottom-nav` below `lg`).
The store app offer never renders in native shells (`is_native_app`), and
`store-app.js` offers it only from the 2nd session, outside `/account/`,
`/payments/` and the Connect wizard. The store itself never activates
`install`/`push` on a first visit. `base.html` includes the offer only when
`prompt_install_eligible` (approved profile or a first confirmed booking, on a
phone whose store has our app: `store_app.py`) and the push prompt only when
`prompt_push_eligible` (a first confirmed booking). Nothing offers the web app
(PWA) any more; the offer has a second text for members who still use one.

### Failed HTMX requests

`crush_lu/static/crush_lu/js/htmx-error-toast.js` (loaded by `base.html`)
handles every `htmx:responseError` / `htmx:sendError` / `htmx:timeout`:
it shows one translated toast (copy rendered by
`components/htmx_error_toast.html`), sets `isSubmitting` back to
`false` on the Alpine component around the requesting element, and hands
keyboard focus back to the submit button if disabling it dropped focus.
The copy depends on the failure: a 429 says "Too many attempts" (the
`@ratelimit` decorators' own message only shows on a full page load), a
network failure on an event registration or connection message POST the
service worker confirmed it queued for background sync says it will sync
once online (no "try again": a second submit would queue a duplicate);
any other confirmed-queued POST says "Connection interrupted. Retrying…";
a queueable POST under a worker that never confirmed the store (one that
predates that confirmation) says "We could not confirm whether this was
sent. Check before sending it again." (neither promise nor retry prompt);
everything else gets the generic server or network copy. After a confirmation the page asks the worker to
drain the queue on a retry schedule, not only on the `online` event.
An identical toast that is still on screen is not stacked again. So:

- Name your "submit in flight" flag `isSubmitting` and bind the button's
  `:disabled` / label to it — a failed request then recovers on its own.
- Don't add a per-page error toast for HTMX failures. If a page reports
  the failure itself, or the request is a background poll that simply
  retries, put `data-htmx-error-toast="off"` on the element or an
  ancestor (the flag and focus reset still run).
- An error response that sends its own `HX-Trigger: {"showToast": …}`
  (`view_utils.toast_response`) suppresses the generic toast. Known issue:
  `toast-component.js` currently shows such a message **twice** (htmx 2
  also re-dispatches it as `show-toast`), so fix that before a view adopts
  `toast_response`.

### Pending consolidation

When the team is ready to make the toast store the single notification
channel, the migration is small:

1. In `base.html` (the `{% if messages %}` block), replace the `{% if messages %}`
   banner block with a small script that pushes each `{{ message }}`
   into `Alpine.store('toasts')` on page load.
2. Delete the dismissible-banner styling block.
3. Update STYLE.md §8 to remove the dual-system note.

This is intentionally NOT in the current refactor — the banner is a
prominent UX pattern many users rely on, and consolidating it touches
every page on the site (including coach/admin which are out of scope).

---

## 9. Linter

The script `crush_lu/scripts/lint_design_tokens.py` enforces this guide
mechanically. It flags:

- Hardcoded brand-purple / indigo hexes (`#7c3aed`, `#4f46e5`, `#6366f1`)
  in non-email, non-decorative templates.
- Deprecated button classes (`.btn-primary`, `.btn-secondary`,
  `.btn-success`, etc.) in non-exempt directories.
- More than one `.btn-crush-primary` in a template, and hand-rolled
  `bg-*-600 text-white` `<a>`/`<button>` elements. These two rules run only
  on files named on the command line (what pre-commit passes), so a
  directory scan stays clean over the existing debt. A template whose
  gradient CTAs sit in mutually exclusive branches still counts: render
  one link and vary its label instead (see `partials/edit_account_settings.html`).

Exempt: `admin/`, anything coach-named, `journey/`, `gift/`, `advent/`,
`wonderland/`, `pre_screening/`, `welcome.html`, `onboarding/`,
`create_profile/edit_profile`, email templates (`emails/`, `email/`),
ghost-story SVG decoration files, and `test_*.html` scratch templates.

Run manually:

```
python crush_lu/scripts/lint_design_tokens.py
python crush_lu/scripts/lint_design_tokens.py path/to/file.html
```

Pre-commit hook: `.pre-commit-config.yaml` wires the linter to run on
`*.html` files inside `crush_lu/templates/crush_lu/` that appear in a
commit. Existing debt elsewhere in the tree only fires when someone
touches those files — so the linter doesn't block unrelated work, but
does catch new drift and nudges every modification toward the canonical
classes.

## 10. Ghost logo & mascot

All ghost artwork shares one set of shapes. The path data (body, eyes,
mouth, heart, sparkles) lives in exactly three fragments — **never copy
a `d="…"` string into another template**:

- `includes/ghost-core.html` — body + eyes + mouth, parameterized by `variant`
- `includes/ghost-heart.html` — the pink heart (`pulse=True` adds the fill pulse)
- `includes/ghost-sparkles.html` — the four sparkle circles

The ghost family is grandfathered in `includes/` (not `components/`)
because the ~30 `ghost-story-*` decorations already live there.

### Variants

| Include | Look | Use for | Default size |
|---|---|---|---|
| `ghost-logo.html` | Static body, eyes wiggle, heart beating at the ghost's right | Navbar / footer / inline brand | `w-7 h-7` |
| `ghost-logo-animated.html` | Float, blink, sparkles, heart beating at the ghost's right (SMIL) | Loading overlay, celebrations on gradient | `w-7 h-7` |
| `ghost-logo-hero.html` | Animated + cursor-tracked eyes/heart | Home hero **only** | `w-7 h-7` |
| `ghost-logo-icon.html` | No animation, outline baked in, heart at the ghost's right | Tiny badges (`w-4`/`w-8`) — the only variant for icon sizes | `w-4 h-4` |
| `ghost-logo-mono.html` | Ghost + heart in a single color via `currentColor`, mask-punched face | Single-color contexts (emails, watermarks) | `w-7 h-7` |

`ghost-logo-hero.html` has a JS contract: the `ghostEyes` Alpine
component (`js/alpine/core.js`) queries `.ghost-eye` / `.ghost-heart`
inside the hero section and rewrites their transforms per frame. That
markup — and the heartbeat's `additive="sum"` — is load-bearing.

### One logo, two forms

- **No background:** the ghost with the pink heart floating to its
  **right** (`translate(371,225)` in the `89 75 318 325` viewBox). That is
  the resting position in every variant — `ghost-logo`, `ghost-logo-icon`,
  `ghost-logo-animated`, `ghost-logo-hero` and `ghost-logo-mono` — keep them
  in sync. The hero duplicates it as `heartBaseX/Y` in `core.js`, where the
  cursor tracker lets the heart lean toward the pointer without ever
  crossing the body (45 units right, 6 left, 70 up, 30 down).
- **Background needed** (favicon, app/PWA icons, anything that must be an
  opaque tile): the **neon** artwork — the same ghost and heart inside the
  glowing ring on dark purple. It exists as raster only; the master is
  `static/crush_lu/icons/ios/1024.png`. Don't put the logo on any other
  background tile (no gradient or flat-purple squares).

### Params of `ghost-core.html`

- `variant` (required): `icon | static | animated | hero | mono`
- `body_fill` (default `#FFFFFF`)
- `no_outline`: truthy disables the baked outline. The flag is inverted
  on purpose — Django's `|default:` replaces *falsy* values, so an
  `outline=False` param would silently flip back to the default.
- `uid`: id suffix for the mono mask; pass a unique value when rendering
  more than one mono ghost per page (inline SVG ids are document-global).

### Outline & glow (visibility on light surfaces)

The body path carries a baked brand-purple outline
(`stroke="#9b59b6" stroke-opacity=".45" paint-order="stroke fill"`) so
the white ghost reads on white cards; on the purple-pink gradients it
blends in. The hex is hardcoded (not `var(--crush-purple)`) because
standalone pages (`oauth_landing.html`, `ghost_showcase.html`) load no
brand CSS variables. Never add `vector-effect="non-scaling-stroke"` —
it renders 6 *screen* pixels and swallows the icon sizes.

For **large ghosts on white/light cards** (empty states, feature cards)
additionally apply the `.ghost-glow` utility (purple drop-shadow, has a
dark-mode variant). Never put it on gradient surfaces (navbar, hero,
loading overlay, footer). The `ghost-story-*` decoration files stay
untouched — glow is applied at the call site.

### Do / don't

- Never reference an SVG that must recolor via `<img>` — external
  images take no page CSS (that's why `ghost-logo-icon.html` replaced
  `static/crush_lu/svg/ghost-logo-animated.svg`, since deleted).
- `/en/ghost-showcase/` renders every variant, including a
  "Logo Variants & Light Surfaces" strip with white test cards.

### Brand asset inventory

- Favicon: the neon logo — `icons/ios/32.png` + `16.png` (preferred) and
  `crush_favicon.ico` (fallback, 16–256 px, built from the same `icons/ios/`
  set), all linked in `base.html`. There is no SVG favicon: the neon
  artwork is raster only.
- `static/crush_lu/logo.png`: 1024 px copy of the neon master
  (`icons/ios/1024.png`).
- PWA: maskable 192/512 icons + apple-touch set, served via the
  `pwa_manifest` view (`views_pwa.py`).
- Social/OG: `static/crush_lu/crush_social_preview.jpg` (1200×630), wired
  through `SOCIAL_PREVIEW_IMAGE_URL` (settings → context processor →
  `base.html`). To refresh, replace the jpg in place or point the env var
  at a new image — no code change needed.
