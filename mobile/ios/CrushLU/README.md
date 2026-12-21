# Crush.lu iOS App

The App Store and staging apps share a native shell and install side by side.

Both targets support iPhones running iOS 16 or later. XcodeGen reads the
marketing version and default build number from `project.yml`. Staging CI
sets the build number when it archives the app.

## Environments

| Release scheme | Home screen name | Bundle ID | Site | Auth callback |
| --- | --- | --- | --- | --- |
| `CrushLU` | Crush.lu | `lu.crush.app` | `https://crush.lu` | `crushlu://auth` |
| `CrushLUStaging` | Crush (Staging) | `lu.crush.app.staging` | `https://test.crush.lu` | `crushluiosstaging://auth` |

Use the `CrushLUStaging` scheme to test staging sign-in and push. It selects
`AppIconStaging`, signs with its own profile, and has no associated domains.
The original `CrushLU` Debug configuration still opens the test site with
its original bundle ID and callback.

### Private TestFlight builds

The **iOS staging TestFlight** workflow runs after iOS changes land on
`main`, or manually from `main`. Pull requests build both schemes unsigned.
The upload job verifies the staging IPA and waits for the staging config
to advertise the matching bundle and push support. It uploads to the
**Crush.lu Staging** app in App Store Connect and waits for Apple to finish
processing. No IPA is published on GitHub.

- Use the main-only `ios-staging` environment for
  `IOS_STAGING_PROVISIONING_PROFILE_BASE64`. Renew it with an App Store
  Connect profile for the staging App ID and the distribution certificate
  used by the iOS signing workflow.
- On the Azure staging slot, set `IOS_TESTFLIGHT_APNS_KEY_ID` and
  `IOS_TESTFLIGHT_APNS_PRIVATE_KEY_BASE64` to a production-environment APNs
  key restricted to `lu.crush.app.staging`. Keep both settings slot-specific.
  The TestFlight sender has no fallback to another app's credentials.
- Manage invitations in the staging app’s **Crush Staging Internal** group.
  Apple automatically distributes new builds to this group. Grant the same
  approved account membership in **Crush iOS staging testers** in staging
  Django. Remove both memberships when testing ends. Public links and
  external testing are unnecessary.

### Verify a staging notification

1. Install **Crush (Staging)** from the private TestFlight invitation on an
   iPhone. Sign in with an approved staging tester account.
2. Tap **Enable** in the app and allow notifications. If permission was
   previously denied, turn on notifications for **Crush (Staging)** in iOS
   Settings and return to the app.
3. Check that the staging server recorded the tester’s current build for
   `lu.crush.app.staging` with APNs environment `production`. TestFlight uses
   Apple's production APNs endpoint even when the app connects to staging.
4. Send a test alert to that staging registration. Check receipt on the
   device, then tap it and confirm the staging app opens.

## Build Locally

This scaffold uses XcodeGen so the generated `.xcodeproj` does not have to be
kept in git.

```bash
brew install xcodegen
cd mobile/ios/CrushLU
xcodegen generate
open CrushLU.xcodeproj
```

Select the intended scheme and Apple Developer team before archiving.
Both distribution profiles require the production APNs environment.

## Backend Contract

The shell expects the Django backend to expose:

- `/.well-known/apple-app-site-association`
- `/api/mobile/ios/config/`
- `/api/mobile/ios/auth/handoff/`
- `/api/mobile/ios/auth/complete/<code>/`
- `/api/mobile/ios/devices/register/`
- `/api/mobile/ios/devices/unregister/`
- `/api/mobile/ios/devices/preferences/`

The app adds `CrushLUApp/<version>` to the user agent and sends
`X-Crush-Client: ios-app` on initial web requests. Registration requires
the current build’s HTTPS origin, the authenticated `crush-ios-session` meta
tag and the page's CSRF token. A fresh APNs token can arrive before or
after sign-in.

## Review Notes

Premium membership CTAs are suppressed in the native iOS app unless
`IOS_NATIVE_COMMERCE_ENABLED=true`. v1 should stay free of in-app digital
purchases until StoreKit policy is explicitly implemented.
