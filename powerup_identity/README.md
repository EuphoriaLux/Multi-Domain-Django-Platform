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
