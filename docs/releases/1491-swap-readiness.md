# Release decision for the shared Django App Service

**Hold the swap.** This is a local release candidate. No production settings, provider registrations or database rows were changed during preparation. The staging build does not yet include these local safeguards. A code release and opening either new site are three separate decisions.

## Evidence collected 19 December 2026 UTC

| Check | Production | Staging |
|---|---|---|
| Serving build from /readyz/ | `736b98a32fc0f27695deb0accfde0814277051e0` | `78dd792bb3eae30932724d904d02b1d5574b479d` |
| Readiness | 200 after one transient timeout | 200 |
| PostgreSQL | `pythonapp` | `pythonapp_staging` |
| Latest expected migrations on the slot | Crush 0320, no MaxLooking tables | Crush 0321_event_alerts, MaxLooking 0002 |
| Dashboard | No production host binding, Django Site or activation flag | Enabled on test-id.power-up.lu |
| MaxLooking | No production host binding or Django Site | test.maxlooking.lu, Site 22 |
| Apple site assignments | 11 for app 6 | 6 for app 7 |
| Existing paid SumUp records without an event link | 1 | 6 |

The [deployed range](https://github.com/EuphoriaLux/Multi-Domain-Django-Platform/compare/736b98a32fc0f27695deb0accfde0814277051e0...78dd792bb3eae30932724d904d02b1d5574b479d) includes nine commits, 121 files, mobile home and opt-in event alerts, shared authentication, MaxLooking and Power-Up ID. The three forward migrations create new models and join tables. Existing user and consent records have no scheduled backfill. Recompute the range after any new change.

The checks below used read-only PostgreSQL connections and aggregate reports. Both deployed commands returned zero pending migrations **for their own builds**. Production lacks the candidate's three new migrations. The staging identity audit reported the separate membership pilot off and zero unverified MaxLooking memberships. The staging storage check passed. The storage account reports Luxembourg EdgeZone, Germany West Central parent, Premium_LRS and BlockBlobStorage. The production container has no public access. The production identity has Reader on the account and Storage Blob Data Contributor at the private container. The production runtime check remains outstanding.

Both slots pin DJANGO_ENV and the PostgreSQL connection. Warm-up requires HTTP 200 on /readyz/ on both. Staging dashboard and provider flags are sticky. SumUp key and merchant code and Mollie key and event enablement were pinned. The only differing unpinned app setting observed was WEBSITE_HTTPLOGGING_RETENTION_DAYS. Verify the intended retention before the swap. All four startup data import toggles were off. No database transaction over five minutes was observed at inspection time.

## Resolve before promoting code

1. **Release owner** — review the local patch, run fresh CI, publish only to staging after authorization, and freeze the candidate SHA. Re-test Google, Facebook, Apple and Microsoft with linked non-staff accounts on that exact build. Previous live tests were on 78dd792b. Keep Power-Up ID LuxID off pending provider approval. Smoke-test the existing Crush LuxID path independently.
2. **Database owner** — investigate staging-only `crush_lu.0321_private_keepsakes`. The migration is absent from the candidate. The keepsake table contains data and the media table is empty. Determine provenance, check for dependencies and rehearse the candidate against a clean copy of the production schema. Do not drop tables, fake a migration or copy staging data into production. The enhanced local `audit_swap_readiness` now flags this discrepancy.
3. **Payments owner** — reconcile the single paid production SumUp record missing its event against the provider ledger and retention history. Eleven historical cancelled registrations have no cancellation timestamp. None was payment-confirmed or attached to an upcoming event. Record disposition or obtain separate approval for repair. Do not infer timestamps or link transactions by guesswork.
4. **Identity owner** — the removed Apple fallback previously attached an Apple client while listing providers. Existing assignments persist. Review the inventory below before changing any association. Verify expected legacy sign-ins on each affected host. Stop if a product would lose its intended sign-in. Keep the staging key private and separate even though Apple groups it with the existing primary App ID.
5. **Operations** — the Azure PostgreSQL server reported 14 days of retention, geo-redundancy and an automatic full backup on 19 December. Confirm a fresh restorable point, restore to a separate protected target under separate approval, and time the recovery. Check record integrity and apply the three migrations there. A real PostgreSQL restore was not performed. Recheck locks, capacity and deployment window. Avoid overlapping events, payment processing and scheduled sends.


## Identity and release switches

| Slot setting | Initial production release | Staging intent |
|---|---|---|
| MAXLOOKING_PRODUCTION_ENABLED | false | false, test.maxlooking.lu remains available |
| POWERUP_ID_DASHBOARD_ENABLED | false | true on test-id.power-up.lu |
| POWERUP_ID_SOCIAL_PROVIDERS | empty | google,apple,microsoft,facebook |
| POWERUP_IDENTITY_ENABLED | false | false, separate membership pilot |

Keep activation settings slot-specific. The existing production ERASURE_DIGEST_KEY is pinned. Staging fell back to SECRET_KEY during the audit. Review a dedicated staging key and retention implications separately. Preserve the production key.

* Production Crush uses Google 4, Facebook 2, Microsoft 3, Apple 6 and LuxID 7. Other Microsoft registrations exist. Match by application and Site. Staging Sites 22 and 23 share Google 4, Microsoft 5, Facebook 6 and Apple 7. Staging LuxID 2 is associated with test.crush.lu and test-id.power-up.lu. A Site association alone does not authorize launch.
* Production Apple 6 has arborist.lu, crush.lu, delegations.lu, entreprinder.lu, portal.powerup.lu, power-up.lu, powerup.lu, test.arborist.lu, test.crush.lu, test.entreprinder.lu and vinsdelux.com. Staging Apple 7 has test.crush.lu, test.delegations.lu, test-id.power-up.lu, test.maxlooking.lu, test.tableau.lu and test.vinsdelux.com. Confirm the four staging entries outside the two new sites. Review cleanup separately after deploying the code that stops automatic assignments.
* For a later launch, prepare DNS, host binding, TLS, exact Django Sites and provider approvals for each enabled host. Use the callback matrix below only after authorization. Retain all existing product callbacks and identifiers. Check Apple web grouping and client (lu.crush.web), Facebook public availability and data deletion ownership, Microsoft personal and work account eligibility and Google audience. Never copy staging secrets. Verify each identity lands on its existing account without duplicates. Do not auto-link by email.

| Provider | Power-Up ID | MaxLooking |
|---|---|---|
| google | https://id.power-up.lu/accounts/google/login/callback/ | https://maxlooking.lu/accounts/google/login/callback/ |
| facebook | https://id.power-up.lu/accounts/facebook/login/callback/ | https://maxlooking.lu/accounts/facebook/login/callback/ |
| microsoft | https://id.power-up.lu/accounts/microsoft/login/callback/ | https://maxlooking.lu/accounts/microsoft/login/callback/ |
| apple | https://id.power-up.lu/accounts/apple/login/callback/ | https://maxlooking.lu/accounts/apple/login/callback/ |

Opening either switch affects the entire host. For a restricted beta, first enforce and test access controls including direct URLs. Verify consent, withdrawal, deletion, recovery and private media access before opening. Preserve deletion and withdrawal access if pausing an already public service.

## Operational checklist

1. Attach the [QA evidence](1491-qa.md), exact build hash, CI results, database disposition, backup recovery evidence, named operator and rollback owner. Check the effective slot settings again without exporting values. Record the last good build and freeze deployments through the observation period.
2. On the isolated rehearsal database review `python manage.py migrate --plan`. Expect only Crush 0321_event_alerts and MaxLooking 0001_initial and 0002_blobremoval_photo from the audited baseline. Verify the previous build still works with the expanded schema.
3. **Wait for explicit approval even for preview.** [Azure swap warm-up](https://learn.microsoft.com/en-us/azure/app-service/deploy-staging-slots) applies target configuration before traffic changes. The application startup script runs migrations, cache setup and cookie group setup. A preview could already write to production.
4. After an approved promotion, compare Azure swap status and timestamp and both /readyz/ build hashes with the frozen pair. Require HTTP 200 and healthy database, migrations, cache and storage. Run the following in the appropriate runtime with restricted output. Review discrepancies individually, as a zero exit status alone is insufficient.

```sh
python manage.py migrate --check
python manage.py audit_swap_readiness --json
python manage.py audit_powerup_identity
python manage.py check_maxlooking_storage
```

5. Check existing Crush sessions and sign-in, email recovery, mobile home, coach review, event registration, consent and reminders, checkout and webhook health, and other shared domains. Use approved test identities and avoid real charges or sends. Confirm both new products remain closed. Compare authentication errors, 5xx, latency, worker failures and payment reconciliation to the pre-release baseline immediately and after 15 and 60 minutes.
6. **Stop on any identity mismatch, unexpected public access, payment regression, schema failure or sustained health deterioration.** Freeze releases, capture sanitized evidence and alert the operator. If the previous build remains compatible and is still in the other slot, obtain rollback authorization and reverse the swap. Recheck both hashes, readiness and existing journeys. A reverse swap leaves database writes, external settings and messages intact. Escalate data repair or point-in-time recovery to the database owner under separate approval. Never overwrite live data with the rehearsal copy.
