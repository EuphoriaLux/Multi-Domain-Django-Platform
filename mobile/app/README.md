# Crush.lu app (Flutter)

One app for Android and iPhone. It will replace the two web shells in
`../android/CrushLU` and `../ios/CrushLU` under the same store ids. Until then
it is for private testing only.

Everything a member or a coach does on crush.lu is a screen of the app. It shows no
web pages. What stays outside opens in the phone's browser: signing in and up,
paying, a code by SMS, a call with camera and microphone, printing, downloads, the
public texts (terms, privacy, guides) and the coach panel.

## Run it

Flutter 3.50 or newer, and Java 21 for Android.

```sh
flutter run                      # test.crush.lu, "Crush (Staging)"
flutter run --flavor local       # Android emulator against manage.py runserver
flutter run --flavor production  # crush.lu
flutter analyze
flutter test
```

| Flavor | Server | App id | Sign-in comes back on |
|---|---|---|---|
| `staging` (default) | `https://test.crush.lu` | `lu.crush.app.staging` | `crushlustaging`, iPhone `crushluiosstaging` |
| `production` | `https://crush.lu` | `lu.crush.app` | `crushlu` |
| `local` (Android) | `http://10.0.2.2:8000` | `lu.crush.app.local` | `crushlulocal` |

The names live in `lib/src/config.dart`, `android/app/build.gradle.kts` and
the Xcode project.

## The server side

The app talks to `/api/app/v1/` (`crush_lu/api_member_app.py`, Connect in
`crush_lu/api_member_app_connect.py`, Crush ID and the profile in
`crush_lu/api_member_app_id.py`, booking in `crush_lu/api_member_app_booking.py`,
the evening itself in `crush_lu/api_member_app_evening.py`, Crush Cache in
`crush_lu/api_member_app_cache.py`, what comes after an event in
`crush_lu/api_member_app_matches.py`). It answers 404 unless
`MEMBER_APP_API_ENABLED` is on.
`MEMBER_APP_MIN_SUPPORTED_VERSION` makes older apps ask for an update.

Sign-in happens in the phone's browser and hands a one-time code back to the
app, which swaps it for a session together with a secret only it knows (PKCE).
On staging the account must be in the Django group for private testers of that
platform (see the README files of the two shells).

The first page has the buttons of the website's sign-in page: LuxID, Google and
whatever else is set up for the site (`signInWith` in the answer of `config/`).
A button opens the browser straight at Google and the others, without the website's own
pages in between (`crush_lu/app_sign_in.py`). "Continue with email" opens the website's
sign-in page.

On Android "Continue with Facebook" asks the Facebook app instead of the browser
(`FacebookSignIn.kt`, `crush_lu/facebook_sign_in.py`). That needs the Facebook app on
the phone and `FACEBOOK_CLIENT_TOKEN` on the server, or the button opens the browser
like the others. The token is the client token of our app at Meta (App settings >
Advanced), a setting that stays with the production slot. There, under
App settings > Basic > Android, Meta also has to know the package `lu.crush.app`
and the key hash of the certificate that Google Play signs with (Play Console > App
integrity), or the Facebook app refuses. "Single Sign On" has to be on
(Facebook Login > Quickstart > Android) and the automatic logging of events and
purchases off: the switch at Meta wins over the one in our manifest. Staging has only Apple and
LuxID.

Every address on the way through a sign-in must stay in that browser, so the
Android app opens only the sections of crush.lu listed in its manifest;
`crush_lu/tests/test_app_links.py` checks the list. Linking LuxID or another
account also begins in the browser.

`openInBrowser` in `lib/src/outside.dart` opens a page there, signed in with a
one-time address. That leads to `/browser/en/...`, another address of the page
`/en/...` (`BrowserAddressMiddleware` in `crush_lu/middleware.py`): Android would hand
the real one back to the app, which claims it.

The start page is the website's dashboard (`crush_lu/api_member_app_home.py`). What
needs the member comes as a list of cards, each with a sentence and its buttons: one
opens a crush.lu address, the app's own screen where it has one, or sends an empty
POST to an address of the API. A new card needs no new app version. A link to
`/dashboard/` closes what is open and shows the start page.

Many screens are not written in Dart: the server describes them
(`crush_lu/api_member_app_screens.py`) as a title and a list of blocks, such as a
text, a card, links or a form, and `lib/src/server_view.dart` draws those. Their
address is `/api/app/v1/screens/` with the path of the website's page behind it.
`lib/src/links.dart` asks for such a screen whenever the app has none of its own,
and the server says `no_screen` when there is only the page, which then opens in the
phone's browser. So a page can become a screen without a new app version, as long as
it needs no new kind of block; an older app leaves out the kinds it does not know. An
old address that the website only redirects leads to the new one. Joining Connect, the Connect
profile, the Mix, Coach's Pick, pausing, People I've Met, matches shown live and
matches that a coach arranges are such screens
(`crush_lu/api_member_app_screens_connect.py`), and so are the account, the
member's own data, blocked members and help
(`crush_lu/api_member_app_screens_account.py`), coaching, Premium, the rewards
and the founders' campaign (`crush_lu/api_member_app_screens_premium.py`),
joining: the welcome, the phone number, the profile and getting verified
(`crush_lu/api_member_app_screens_joining.py`), all there is to know about an event
(`crush_lu/api_member_app_screens_event.py`), polls, feedback and alerts about events
(`crush_lu/api_member_app_screens_extras.py`), journeys, gifts and the Advent
calendar (`crush_lu/api_member_app_screens_journey.py`), and all the tools of the
coaches (`crush_lu/api_member_app_screens_coach*.py`).

The coach screens are made from the pages themselves: `crush_lu/api_member_app_coach.py`
runs the website's view, takes what it would have given to its template and hands it to
the function that describes the screen. So a page and its screen always know the same,
and a form does what it does on the website. A coach screen can follow a WebSocket
(`page(socket=)`), read tickets with the camera and print tickets
(`lib/src/ticket_printer.dart`).

On test.crush.lu a coach can become a practice member in the app. The server then
answers `otherMember`, and the app forgets everything it knew about the old one
(`becomeOther` in `lib/src/session.dart`).

Pictures, films and music in such a screen are drawn by `lib/src/media_view.dart`,
the photo puzzle, the calendar's doors and the code scanner by
`lib/src/game_blocks.dart`. The server checks every answer of a journey.

The app sells places at events and nothing else: Premium and contributions are
"available outside the mobile app", as on the website's pages in the native apps
while `ANDROID_NATIVE_COMMERCE_ENABLED` is off. Switching that on changes nothing
here, because Google and Apple want their own payment for such things. The iPhone
app does not mention Premium at all (`premium_hidden` in `crush_lu/ios_app_utils.py`).

The language, light or dark, and signing out belong to the phone
(`lib/src/app_settings.dart`, `lib/src/screens/account_page.dart`). A language
picked there is also the one of the member's emails and alerts. An account that is
suspended, was deleted or has not agreed to the terms yet gets a 403 with the path
of the page that explains it; exactly the screens stay open whose pages do
(`crush_lu/consent_middleware.py`).

Connect shares its rules with the website's pages. Where the website sends a
member to another page first, for example to add a photo, the server answers
`open_page` with that page and the app shows it. Nothing about other members is
saved on the phone. An open chat asks for new messages every four seconds.

Crush ID and the profile use the same functions as the website's pages, so the
texts, limits and photo review are the same in both. Changes save themselves
after a short pause (`lib/src/autosave.dart`); one that could not be sent goes
along with the next.

Signing up and LuxID happen in the phone's browser. So does a code by SMS, which
Firebase only sends to a browser; a code on WhatsApp is asked for and typed in
the app. The app asks for the screen again when the member is back.

Booking and cancelling run the same functions as the website's pages
(`booking_gate`, `booking_forms`, `book_event` and `cancel_booking` in
`crush_lu/views_events.py`). The server sends the booking form as a list of
questions and the sentences to show, so a new question or rule needs no new app
version, as long as it is one of the kinds in `lib/src/form_view.dart`.
Paying opens the payment provider in the phone's browser (`lib/src/payment.dart`);
back in the app, it asks crush.lu whether the money has arrived.

Once a member is checked in, the start page, the event and the ticket show the
same buttons as the website: the quiz, the lobby, voting and so on. Each is a
label and a path; `lib/src/links.dart` knows which paths are screens of the app.

The live quiz (`lib/src/quiz.dart`) follows the host over the same WebSocket as
the website's page (`QuizConsumer` in `crush_lu/consumers.py`), with the member's
session cookie. `lib/src/live.dart` connects again after a break, and every new
connection starts with where the quiz stands. The connection closes while the
app is not on the screen. Films and music of crush.lu play in the app itself. YouTube,
Vimeo, Spotify and SoundCloud allow only their own players: `lib/src/quiz_media.dart`
shows those in a small web view, the only one in the app. To try it, any coach can open the practice quiz on
test.crush.lu from the coach dashboard: host it on a computer and play along as
a guest in the app.

The Event Lobby (`lib/src/lobby.dart`) shows who is at the event, and for 48
hours afterwards asks whom the member met. crush.lu decides on every request what
a member may see, and sends no name before both have chosen each other. The
WebSocket only says that something has changed; the app then asks for the whole
lobby again, and every 15 seconds in any case. When crush.lu refuses, the photos
and names leave the screen at once. To try it on a local server:
`manage.py seed_event_lobby_demo`.

The activity vote and the presentation round (`lib/src/voting.dart`) have no
WebSocket: the app asks every few seconds, like the website's pages. `LiveAnswer` in `lib/src/live.dart` does the asking,
for the lobby too.

Crush Cache (`lib/src/hunt.dart`, `lib/src/screens/hunt_page.dart`) is the city
hunt, and the Christmas walk with its rounds in pairs
(`lib/src/screens/walk_view.dart`), in which any player starts the next round or
sends the group on with a tap. crush.lu decides what is unlocked and what an
answer is worth; the app sends where the phone is, what it scanned and what the
team answered.

- `lib/src/guide.dart` reads the location. It starts only when the member turns it
  on, sends a position every three seconds at most, stops while the app is not on
  the screen and ends with the hunt.
- The compass, the arrival sound and keeping the screen on are the app's own native
  code: `HuntSensors.kt` on Android, `HuntSensors.swift` on the iPhone.
- The map tiles come from OpenStreetMap, like on the website's page.
- iPhone builds need `BYPASS_PERMISSION_LOCATION_ALWAYS=1` in the environment, so
  that the location plugin leaves out its question for access in the background.
- The server hides hunts from iPhones until `IOS_NATIVE_CACHE_ENABLED` is on.

To try it, open the Crush Cache rehearsals on test.crush.lu from the coach
dashboard. A hunt there takes one phone and a walk outside; the Christmas walk has
a rehearsal of its own. Locally: `CRUSH_CACHE_ENABLED=true` and
`manage.py seed_crush_cache --reset --live`.

After an event, `lib/src/screens/deck_page.dart` shows who was there, one card at
a time. A yes or no is final once crush.lu has stored it; one that did not get
through brings the card back. Two times yes is a match with an open chat, in
Crush Connect when both are members there, otherwise in
`lib/src/screens/match_page.dart`. Both chats are a `ChatThread`
(`lib/src/chat.dart`). Matches from before swiping, which a coach still arranges,
open where they stand: what is still missing, the consent, and the way to the
messages once the two may write. The rules are
the functions in `crush_lu/views_connections.py` that the website's pages use.

`test/fixtures/` holds example answers, two whole evenings of the live quiz, one
of the lobby, one with a vote and two hunts, as a guest's phone got them. The Django
tests fail when a real answer no longer has the same shape. To write them again:

```sh
WRITE_APP_FIXTURES=1 pytest crush_lu/tests/test_member_app_*.py
```

## Notifications

`lib/src/push.dart` registers the phone with crush.lu once the member turned
notifications on. Android uses Firebase, the iPhone talks to Apple directly.
Chat messages and accepted requests only alert this app, not the older ones
(`crush_lu/member_app_push.py`). A chat that is on the screen stays quiet.
`android/app/google-services.json` is a placeholder so that the app compiles;
a build that should receive messages needs the real file in
`android/app/src/staging/` or `src/production/`. Git ignores it there.

## Texts

`lib/l10n/app_en.arb`, `app_de.arb` ("du") and `app_fr.arb` ("vous"). The Dart
code for them is generated by `flutter pub get` and not committed.

## Checks and releases

`.github/workflows/crush-app.yml` runs the tests and builds both apps without
signing them. Nothing of it is uploaded to a store or attached to the public run.

To give the private Android testers a build, run "Android staging APK" on
`main` and choose `flutter`. It has the same id as the current test app, so it
replaces that one on their phones. Running it again with `current` brings the
old one back; saved sign-ins do not carry over in either direction.

For the Play Store, run "Android Release Build" on `main` and choose `flutter`. It
builds the app for crush.lu with the key of the store app, checks it and uploads it to
Google's internal testing. From there it goes to members in the Play Console, by hand.
The version is the one in `pubspec.yaml`; what is new stands in
`distribution/whatsnew/`. crush.lu must have `MEMBER_APP_API_ENABLED` on before anybody gets it.

There is no way back for a phone that has a version: a mistake needs a newer one.
`MEMBER_APP_MIN_SUPPORTED_VERSION` makes older ones ask for it.

When something in the app fails on a phone, `lib/src/crash_reports.dart` tells
crush.lu the kind of mistake and the place in the code, at most five times per start.
Look for `[APP-CRASH]` in the server's log. Crashes of Android itself are in the Play
Console.
