# Crush.lu Android

Native Android WebView shell for the Crush.lu Play Store submission.

## App Identity

- App name: Crush.lu
- Package name: `lu.crush.app`
- Version: `1.0.7`
- Version code: computed at CI runtime via `-PCRUSH_VERSION_CODE` (`4` local fallback)
- Category: Dating or Social
- Start URL: `https://crush.lu/en/dashboard/?source=android_app`

## Build

1. Install Android Studio with Android SDK 36 or newer.
2. Open `mobile/android/CrushLU`.
3. Copy `gradle.properties.example` to `gradle.properties` and fill in the Play upload key values.
4. For a production release, download the Firebase Android configuration for `lu.crush.app` from the production sender project into `app/src/release/google-services.json`. Git ignores this file. Keep the fixture in `app/src/debug/` for debug builds and unsigned CI compilation only.
5. Build the Play upload bundle from Android Studio: Build > Generate Signed App Bundle / APK > Android App Bundle.

You can also run `./gradlew bundleRelease` from this directory. On Windows PowerShell, use `.\gradlew.bat bundleRelease`. The Play upload file will be created at `app/build/outputs/bundle/release/app-release.aab`.

## Signing & Release CI

Signed production builds are produced by the `android-release.yml` workflow
(triggered via manual `workflow_dispatch` on `main` — never use a `v*` tag, as
that also triggers the iOS release workflow). It is the only path
that uploads to the Play Store. Do **not** commit signing secrets — they live in
GitHub Actions secrets and are injected at run time.

The workflow asks which app to build: `current` is this one, `flutter` is version 2 in
`../../app`, which replaces it.

The workflow expects these repository secrets:

| Secret | Purpose |
|--------|---------|
| `ANDROID_KEYSTORE_BASE64` | The Play upload keystore (`crush-lu-upload.jks`), base64-encoded. Decoded into `app/keystores/` at build time. |
| `ANDROID_KEYSTORE_PASSWORD` | Keystore password. |
| `ANDROID_KEY_ALIAS` | Signing key alias (e.g. `crush-lu-upload`). |
| `ANDROID_KEY_PASSWORD` | Signing key password. |
| `ANDROID_SERVICE_ACCOUNT_JSON` | Google Play service account JSON (only required for the Play upload step). |
| `ANDROID_GOOGLE_SERVICES_JSON` | Firebase Android client JSON for `lu.crush.app`. Keep service accounts and private keys out of this file. |

CI checks the Firebase project, sender, app ID and client key before signing and again inside the signed bundle before uploading. To run the same check locally, use

```sh
python verify_firebase.py app/src/release/google-services.json --project-id project-2dcadfa2-93e4-4d72-8a8 --bundle app/build/outputs/bundle/release/app-release.aab
```

The build is driven by gradle properties passed on the command line, never read
from a committed `gradle.properties`:

- `CRUSH_ENV` — `production` (default) or `staging`. The local-dev `local`
  variant (`http://10.0.2.2:8000`, package `lu.crush.app.local`) is for emulator
  use only and is never built by CI.
- `CRUSH_VERSION_CODE` — a monotonic value computed at run time
  (seconds since 2024-01-01) under a serialized concurrency group, so Play
  always sees increasing codes. The literal fallback of `4` in
  `app/build.gradle.kts` is local-only and never uploaded.

Releases run one at a time (concurrency group `android-release`,
`cancel-in-progress: false`) and upload to the `internal` track. Release notes
ship from `distribution/whatsnew/whatsnew-<locale>`. Update the en-US, fr-FR and
de-DE files before each release.

## Private staging APK

Install **Crush (Staging)** from the Firebase App Distribution invitation
using the invited Google account. The teal ghost has a yellow TEST badge.
Android keeps the Play app and its data separate. The staging build uses
`lu.crush.app.staging`, `https://test.crush.lu`, `crushlustaging://auth`
and its own Firebase Android client in the existing FCM sender project.

Access requires both of these approvals.

1. Add the approved, verified **staging** Crush account to the Django group
   `Crush Android staging testers`. Removing this membership blocks native
   access and further staging pushes even for existing installations.
2. Add the invited Google account to the private Firebase App Distribution
   group `crush-android-staging`. Require the invitation email to match the
   accepting account. Keep public invitation links disabled. Remove revoked
   testers from distribution as well.

`android-staging.yml` runs only when started by hand on `main`, so that a merge
never replaces the app the testers have. The branch-restricted `android-staging` environment
holds `STAGING_GOOGLE_SERVICES_JSON`, `STAGING_SIGNING_STORE_BASE64` and
`STAGING_SIGNING_PASSWORD`. Use the separate `crush-staging` signing alias.
Keep this key stable for in-place updates. Its certificate is pinned in
`verify_staging.py` and the staging App Links configuration.

The workflow verifies the signed APK and staging bootstrap URL, then
authenticates through Google Workload Identity Federation bound to this
repository, branch and workflow. The federated principal needs Workload
Identity User on the dedicated `crush-staging-apk` service account only.
It exchanges its credential for a 15-minute OAuth access token without a
service account key. The account's custom role permits Firebase release
listing and updates. Only Firebase distributes the APK. No APK is attached
to the public GitHub run or uploaded to Play. Pull requests compile with
the debug fixture and have no staging signing step.

## Backend Environment

Set these in production before submitting:

- `ANDROID_APP_PACKAGE=lu.crush.app`
- `ANDROID_APP_NAME=Crush.lu`
- `ANDROID_APP_VERSION=1.0.7`
- `ANDROID_APP_BUILD=<version code of the published bundle>`
- `ANDROID_NATIVE_COMMERCE_ENABLED=false`
- `ANDROID_AUTH_REDIRECT_URIS=crushlu://auth`
- `ANDROID_APP_SHA256_CERT_FINGERPRINTS=<SHA-256 fingerprint from the Play app signing certificate>`
- `ANDROID_PLAY_STORE_URL=<store URL after the app exists>`

`ANDROID_APP_SHA256_CERT_FINGERPRINTS` is required for Android App Links verification at `https://crush.lu/.well-known/assetlinks.json`.

## Verification

- Start the app signed out and close the browser tab before completing login.
  Check that **Sign in again** replaces the empty screen, survives switching
  apps, and opens a single browser tab only when tapped. Closing login from an
  existing page should leave that page in place.
- Login with Google/LuxID through the browser handoff.
- Confirm return to dashboard in the app.
- Connect LuxID from a page in the app and confirm that the app opens again afterwards.
- Before public promotion, verify a real Firebase registration on the new build and receipt of a targeted test push on an authorised test device. A permission prompt or a simulated token alone cannot establish delivery.
- Upload a profile photo.
- Open privacy policy, terms, support, notification settings, report/block, and account deletion.
- Confirm premium subscription CTAs are hidden while `ANDROID_NATIVE_COMMERCE_ENABLED=false`.
- Confirm `https://crush.lu/...` links open directly in the app after Play signing fingerprint is configured.

## Play Console Materials

- Store listing metadata: `fastlane/metadata/android/en-US/`
- Review notes: `fastlane/metadata/android/en-US/review_notes.txt`
- App access/data safety/content rating draft: `ai-memory-hub/runbooks/crush-android-play-console-answers.md`
