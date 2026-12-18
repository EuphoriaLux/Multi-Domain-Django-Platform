# Power-Up Identity foundation

Django User and allauth remain the shared account. Password resets and connected
providers still belong to that account. Cookies remain host-specific. There is
no new login endpoint, session handoff, automatic enrollment, migration or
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
* Keep Facebook disabled on MaxLooking until its deletion callback has been
  reviewed. The existing Crush callback assumes one app and calls full erasure.
  This pilot does not configure providers or change that callback.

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
   `POWERUP_ID_DASHBOARD_ENABLED=true`. The app restarts. Other slots and
   hosts cannot serve the dashboard. The entry points on test.crush.lu and
   test.maxlooking.lu appear only with this switch.
3. Visit https://test-id.power-up.lu/account/ with a synthetic member.
   Use the verified primary address and shared password. A social-only user
   can set a password via email. Staff, playground accounts and accounts
   without a verified primary address cannot use this pilot. There is no
   registration, shared cookie or automatic session transfer.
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
