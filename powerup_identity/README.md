# Power-Up Identity foundation

Django User and allauth remain the shared account. Password resets and connected
providers still belong to that account. Cookies remain host-specific. There is
no cross-domain session handoff, automatic enrollment, migration or
consent backfill. This app adds no models or signal receivers.

## Boundaries

* Use the internal membership check for the calling product only. Never return
  membership in another service to a product client. A Crush member needs an
  active account, dating consent and no Crush block. A MaxLooking member needs
  an active account, a verified allauth email and an open current policy period.
  Existing ownership, moderation, ban and deletion retry checks still apply.
* The shared Power-Up consent field retains its existing meaning. Missing
  records appear in the audit. No inferred acceptance is written.
* Existing POST views keep their authentication, CSRF and confirmation rules.
  The pilot checks the expected platform against the hostname and URLconf.
  It delegates profile deletion or withdrawal to the existing product code.
  Full erasure is separate and still covers both services. A rollback does
  not restore deleted data.
* The existing signed Facebook deletion callback removes the app connection.
  Keep the product callback registered when enabling portal sign-in.

## Production dashboard preparation

The dashboard is off by default. Keep the two dashboard controls pinned to
their respective slots. The membership and withdrawal pilot remains restricted
to staging regardless of these controls.

| Slot and DJANGO_ENV | Exact HTTPS host | Product hosts |
| --- | --- | --- |
| staging | test-id.power-up.lu | test.crush.lu, test.maxlooking.lu |
| production | id.power-up.lu | crush.lu, maxlooking.lu |

Before swap, keep production `POWERUP_ID_DASHBOARD_ENABLED=false` and
`POWERUP_ID_SOCIAL_PROVIDERS` empty. The routing middleware returns 404 before
automatic Site creation on a disabled or wrong-slot portal. A swap alone
does not publish the dashboard.

Before enabling either product, complete the [Crush Connect rollback steps](#crush-connect-rollback).
For a separately approved release, bind the production hostname and TLS
certificate, provision its Django Site, and check transactional mail delivery.
Enabling the dashboard exposes password sign-in and recovery to eligible
members across the slot. There is no per-user rollout flag. Check that the
reset URL stays on the production portal and that the product links point
only at production.

Add `https://id.power-up.lu/accounts/{provider}/login/callback/` to each
appropriate production client, preserving all product callbacks. Use
`google`, `facebook`, `microsoft` or `apple` for `{provider}`. Confirm the client
matches existing linked identities and assign its Social Application to the
production portal Site. Keep staging clients separate. Enable one provider at
a time and test with a verified non-staff member already linked through the
product. LuxID UAT cannot be enabled on this portal.

To stop portal access, turn the dashboard flag off, clear the provider list
and verify the login, reset and callback paths return 404. This does not undo
changes to accounts, provider registrations or product access.

## Crush Connect rollback

Both products refresh the shared account's `last_login`. Closing them leaves
those timestamps in place. Staging and either enabled product already require
recent Crush activity for Connect visibility.

1. As part of the first approved launch, set `CRUSH_CONNECT_REQUIRE_ACTIVITY=true`
   as a production slot setting. It defaults to false and opens neither product.
   Plan the App Service restart with Crush monitoring.
2. Verify the running worker reads the pin as true, then verify both hosts remain
   closed. `manage.py check --deploy` reports `azureproject.W002` when either
   product is open in production without this pin. With both hosts closed,
   verify the pin directly because the check cannot infer past logins.
3. Keep the pin across closures and slot swaps. Use a rollback build that
   honors it. Removing the pin or restoring older code after shared sign-ins
   can expose dormant profiles for the remainder of the 30-day activity window.

## Staging runbook

1. After deployment, run the following in App Service SSH. The report contains
   counts only. App counts cover the entire database and do not prove a site
   assignment. Active account categories overlap. Treat small counts as internal.

   ```bash
   (
     set -e
     [ "${DJANGO_ENV:-}" = staging ] || exit 1
     cd "${APP_PATH:-/home/site/wwwroot}"
     /antenv/bin/python manage.py audit_powerup_identity
   )
   ```

2. Check that the initial report shows `pilot_enabled` false. With a synthetic
   member, confirm the normal sign-in and consent experience on both hosts.
3. For an opt-in trial, set the staging slot setting `POWERUP_IDENTITY_ENABLED`
   to `true` and mark it sticky. App Service restarts the slot. The pilot also
   requires Django's `DJANGO_ENV` to equal `staging`. Run the audit again.
4. Sign in to test.maxlooking.lu with an existing verified test account.
   Confirm no automatic dating enrollment, accept the current agreement and
   check private gallery access. Withdraw using disposable test photos only.
   Confirm the same credentials and existing Crush membership still work.
   On a second disposable account, delete only the dating profile and confirm
   MaxLooking membership survives. Check LuxID login on test.crush.lu.
5. Roll back by setting the staging flag to `false`. Recheck the report and
   sign-in. No database rollback or provider credential rotation is required.

## Power-Up ID dashboard pilot

The dashboard uses its own opt-in switch. It does not depend on the membership
pilot flag. Both default to off. No database or OAuth changes are required.

1. On staging only, bind `test-id.power-up.lu` to the staging slot, set up
   HTTPS, and confirm the Power-Up transactional sender can deliver recovery
   email to a test mailbox. Leave existing product OAuth callbacks unchanged.
2. With sticky `DJANGO_ENV=staging`, set the **slot setting**
   `POWERUP_ID_DASHBOARD_ENABLED=true`. The app restarts. The staging host is closed
   outside staging. The entry points on test.crush.lu and
   test.maxlooking.lu appear only with this switch.
3. Visit https://test-id.power-up.lu/account/ with a synthetic member.
   Use the verified primary address and shared password. A social-only user
   with ordinary member access can set a password via email. Playground
   accounts and accounts without a verified primary address cannot sign in.
   There is no registration, shared cookie or automatic session transfer.
4. Verify the 15-minute limit, password prompts, sign-out and password reset.
   A password change invalidates other Django browser sessions. It does not
   revoke independent API tokens. A password reset affects all products.
5. Check service links using a member of one product and a member of both.
   The owner sees active memberships only. Follow the links to the product
   to manage connections, consent or withdrawal. The explicit MaxLooking
   link flow needs the separate OAuth safeguards change (#1487).
   Use disposable data for withdrawal tests. Verify sign-in still works on
   the other product. This dashboard cannot erase a shared account.
6. Disable the dashboard slot setting to roll back. Completed changes to
   the member's credentials and verified addresses persist.

The member can select another already verified address, disconnect Google,
Facebook, Apple or Microsoft with proof of a working password, and edit their
name when no dating profile or protected identity controls it. LuxID stays
under the existing service's verification rules. New email verification,
MFA enrollment, session inventory and cross-domain SSO are outside this pilot.

### Staff and superusers

Verified, active staff and superusers can view only their own dashboard with
their password or an already linked Google, Microsoft or Facebook identity.
After allauth completes its login stages, the adapter creates a fresh session
bound to the portal and owner for at most 15 minutes. Django continues to see
an anonymous visitor. Service links require the service's own login. No admin
role, product session or membership is granted.

The portal does not edit these accounts or recover their passwords. Test
both role flags independently. Verify sign-out, expiry, loss of eligibility,
credential changes and provider unlinking invalidate the view. Withdrawing
this release also removes support for the view-only session marker.

## Milestone 4A · Progressive sign-in on staging

The premium login page replaces the email form on the enabled dashboard host.
The default is email and password only. Each button needs both a name in
`POWERUP_ID_SOCIAL_PROVIDERS` and exactly one visible, complete allauth
Social Application assigned to the `test-id.power-up.lu` Site. Credentials
in global settings alone cannot enable a button. Starts and callbacks check
the same configuration. A visible button does not verify external credentials.

1. Open https://test-id.power-up.lu/accounts/login/ and verify the Django
   Site exists. Confirm you can sign in and reset a test password.
2. Choose one **staging** client. Register its additional return URL below
   without replacing existing redirect URLs. Keep production credentials out
   of staging. In staging Django admin, add the portal Site to that client's
   Social Application, preserving every existing site. Leave provider ID
   blank or equal to the key. Use a test member already linked through the
   corresponding product. No signup or email-based linking occurs here.

| Key | Additional authorized return URL |
| --- | --- |
| google | `https://test-id.power-up.lu/accounts/google/login/callback/` |
| facebook | `https://test-id.power-up.lu/accounts/facebook/login/callback/` |
| microsoft | `https://test-id.power-up.lu/accounts/microsoft/login/callback/` |
| apple | `https://test-id.power-up.lu/accounts/apple/login/callback/` |
| luxid | `https://test-id.power-up.lu/accounts/luxid/login/callback/` |

Use a web client with client ID and secret. For Apple use the Services ID,
Key ID in secret, Team ID in key and private key in `settings.certificate_key`.
Apple posts to the listed URL. The finish URL is internal. For LuxID use
`{"server_url":"https://login-uat.luxid.lu"}` with the standard subject claim.
Confirm POST Luxembourg allows the new redirect before enabling LuxID.

For Facebook use the same staging Social Application as the linked product.
Keep its signed deletion callback on that product. Creating a second app
can make legacy Facebook links without stored tokens ambiguous across the
database. Leave this option off if you cannot establish app ownership.

3. In Azure Cloud Shell (Bash), set the complete list for this stage. Start
   with just one configured provider. Each update restarts the shared staging
   slot. Keep an existing email sign-in available for recovery.

```bash
(
  set -euo pipefail
  web=(--subscription 64c21818-0806-461a-919c-1c02b989a2d1
       --resource-group django-app-rg --name django-app-ajfffwjb5ie3s-app-service
       --slot staging)
  enabled=google
  env_name=$(az webapp config appsettings list "${web[@]}" --query "[?name=='DJANGO_ENV'].value | [0]" -o tsv)
  [[ "$env_name" == staging ]] || exit 1
  az webapp config appsettings set "${web[@]}" --slot-settings "POWERUP_ID_SOCIAL_PROVIDERS=$enabled" -o none
  az webapp config appsettings list "${web[@]}" --query "[?name=='POWERUP_ID_SOCIAL_PROVIDERS'].{Providers:value,Sticky:slotSetting}" -o table
)
```

4. Verify the chosen button, cancellation, a linked verified test member,
   rejection of an unlinked identity with the same email, sign-out and the
   15-minute limit. Verify existing product logins, including LuxID on
   test.crush.lu. Check that the product sessions and memberships stay separate.
   Repeat with an expanded list, up to `google,facebook,microsoft,apple,luxid`.
5. Roll back by rerunning the block with a smaller list or `enabled=off`
   for email only. No schema, account, product callback or secret changes
   are needed. Disabling a provider blocks new callbacks and leaves existing
   authenticated sessions subject to the dashboard timeout.
