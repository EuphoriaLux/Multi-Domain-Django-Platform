# MaxLooking beta

The production hostname returns 404 until the production slot setting
`MAXLOOKING_PRODUCTION_ENABLED` is true. Staging uses only `test.maxlooking.lu`
and ignores the production switch. This gate covers the whole site, including
callbacks and account withdrawal. Enable it only after release approval and
verification of storage, consent, recovery mail and provider registrations.
It opens the site to all visitors who can reach the host. For a closed beta,
restrict access at the MaxLooking host before enabling it. After launch,
keep deletion and withdrawal available when planning any rollback.

Before the first approved launch, follow the
[Crush Connect rollback steps](../powerup_identity/README.md#crush-connect-rollback).
Keep `CRUSH_CONNECT_REQUIRE_ACTIVITY=true` on the production slot even if
both products close again.

Run the existing project's development setup with a local database, then run
`python manage.py migrate` and `python manage.py runserver`. Visit
http://maxlooking.localhost:8000/ with debug enabled. Debug mail is captured
by the project's file backend. Test with `pytest -n0 maxlooking/tests`.

## Identity and access

The domain uses the existing allauth email and password identity. Password
resets apply to the shared account. Sessions stay on their own hosts.
Social login uses the same allauth identity, without cross-domain session handoff.
The shared UserDataConsent identity record still exists. MaxLooking signup
does not create a CrushProfile or grant Crush consent. The first subsequent
Crush profile creation initializes missing dating email preferences.

A verified account can read the beta agreement and POST the version, adult
declaration and acceptance to /consent/. Age is self-declared. A current
open MaxLookingConsent is the membership record. The profile checks it
on each request. Require this same check on any future member endpoint.
Withdrawal closes the record and retains history. It does not erase the
identity, change a dating profile or import any photos. No photo sharing,
marketing or dating discovery permission is implied.

Archive the exact agreement text and bump POLICY_VERSION when it changes.
The next profile visit requires renewed acceptance. Obtain legal review
of the beta text, age checks and retention policy before public registration.

## Social sign-in setup

Use the existing provider applications to preserve provider-specific user IDs.
Keep all existing Crush.lu callback registrations. Add the exact HTTPS return
URLs below to the respective provider consoles, including the trailing slash.
Use staging first. Production redirects www to the bare domain.

| Provider | Staging | Production |
| --- | --- | --- |
| Google OAuth web client | https://test.maxlooking.lu/accounts/google/login/callback/ | https://maxlooking.lu/accounts/google/login/callback/ |
| Facebook Login | https://test.maxlooking.lu/accounts/facebook/login/callback/ | https://maxlooking.lu/accounts/facebook/login/callback/ |
| Microsoft Entra Web | https://test.maxlooking.lu/accounts/microsoft/login/callback/ | https://maxlooking.lu/accounts/microsoft/login/callback/ |
| Apple Services ID | https://test.maxlooking.lu/accounts/apple/login/callback/ | https://maxlooking.lu/accounts/apple/login/callback/ |

Add or validate the MaxLooking domains with each provider as needed. Apple
posts to the callback above. The finish URL is internal. Confirm that the
provider branding and privacy notices cover both services.

After deploying, visit the site to provision its Django Site. From a shell
running the deployed Django app with the corresponding database, check the
assignments and then link only providers with registered callbacks.

```bash
python manage.py link_maxlooking_providers --site test.maxlooking.lu google facebook
python manage.py link_maxlooking_providers --site test.maxlooking.lu google facebook --apply
```

Append `microsoft apple` when ready. Repeat with `--site maxlooking.lu` for
production. The command reuses the SocialApp from test.crush.lu or crush.lu
respectively. It never copies secrets. If staging uses a different source
Site, assign the intended SocialApp explicitly in Django admin. To disable a
provider, remove only the MaxLooking site from its SocialApp.

Test a new user, returning linked user and cancellation in each console’s
test mode. Successful sign-in reaches /profile/ and prompts for separate
consent if needed. Missing email on a first login falls back to email login.
An already linked identity with a verified local email can return without
the provider re-supplying that email. Login uses the platform's Facebook
email trust policy, explicit Google and Apple verification claims and the
existing Microsoft tenant checks. OAuth state is scoped to the initiating
browser session. There is no token-login route.

### Connecting an existing account

A new provider login on MaxLooking cannot take over an existing user by
matching their email. A returning provider UID still signs in. For new links,
sign in using the current method, accept MaxLooking membership, and open
**Profile → Link a sign-in method** within five minutes. Google and Facebook
require an explicit POST and matching verified email on both sides. Staff
accounts must use their existing administrative procedures. Existing Crush
login methods stay in place. A MaxLooking member without Crush consent cannot
be auto-connected by a Google or Facebook email match through another site.

### Facebook data deletion

Keep the existing Crush callback. The unprefixed HTTPS path
`/facebook/data-deletion/` accepts Meta POSTs on either product. Register
only a host assigned to that Meta app. The localized Crush route still works.
Signatures cover the exact transmitted payload. The signed issue time must be
within the past day. Receipts expire after 30 days and contain no user ID.

Only the matching Facebook login, provider metadata, local tokens and cached
provider photo are removed. A shared connection affects sign-in across the
platforms. A Facebook-only member should use verified email password recovery
or support. Profile photos already imported by the user, profile fields,
memberships and the shared account remain. Check retention and Meta obligations
for imported data before rollout. Full erasure still requires the separate
account deletion flow.

When multiple Facebook apps exist, stored token ownership must identify the
app. Ambiguous links or cleanup failures return HTTP 503. Investigate the
assignment or storage failure and retry with a fresh Meta request. Never
resolve ambiguity by deleting a user. Test in Meta development mode with
disposable accounts, including a Facebook-only recovery and a second provider.
Do not enable additional apps until historical links have been audited.

## Release checklist

- Run migrations and collect static files in the standard deployment.
- Bind maxlooking.lu and www.maxlooking.lu to the production App Service,
  test.maxlooking.lu to staging, and configure DNS and TLS. The existing
  site middleware provisions Django Sites and production redirects www.
- Authorize the Graph sender MAXLOOKING_DEFAULT_FROM_EMAIL (defaults to
  noreply@maxlooking.lu). Confirm sender permissions and domain authentication.
  If the shared mailbox has a different user principal name, set the optional
  MAXLOOKING_GRAPH_MAILBOX_ID on the intended slot to its verified Entra
  user object UUID. Confirm the configured address belongs to this mailbox.
  This changes only the Graph sendMail target for that MaxLooking address.
  The visible From address stays unchanged. An unset or empty value keeps
  address lookup. Invalid IDs block sending for this sender.
- Smoke-test /healthz/, signup, verification, reset, login, withdrawal and
  rejoining on staging. Staging mode logs email instead of delivering it.
  Verify real delivery with a controlled mailbox before opening registration.

## Private gallery and moderation

The beta-2 agreement covers staff photo review. Existing users must accept
it before using the gallery. Visit /photos/ after email verification and
acceptance. The limit is ten solo adult portraits per member. JPEG, PNG
and WebP stills up to 8 MiB and 20 MP are decoded, oriented and re-encoded
as metadata-free JPEGs up to 2048 pixels per side. The original is never
sent to Blob Storage. No photo is made public or transferred to Crush.lu.

Give verified staff the maxlooking.moderate_photo permission for /moderation/.
They see only pending photos of other active members. Approval and rejection
both end moderator access. Owners can see the outcome and delete either kind.
Deletion and withdrawal remove application access immediately on commit.
Account deletion also schedules blob cleanup.

### Storage deployment

1. Confirm with the provider that a Luxembourg Azure Blob account is actually
   available. A domain, billing address or nearby EU region is insufficient.
   Keep the shared mediacrushlux account policy unchanged. Only the private
   maxlooking-private-staging and maxlooking-private containers may be used
   there. The SDK must report private access on every read and write.
   Other accounts require anonymous access disabled at account level. Check
   backup, versioning, soft-delete, replication and export policies separately.
2. Production defaults to mediacrushlux in rg-lux-ez and the dedicated
   maxlooking-private container. Keep DJANGO_ENV=staging sticky on staging.
   Development and staging have no account default. Use slot-specific
   MAXLOOKING_LU_RESOURCE_ID and MAXLOOKING_LU_CONTAINER to override these
   values. An explicitly empty resource ID disables storage.
   Do not switch a populated account or container without migrating existing
   objects and draining deletion jobs first. Grant the App Service system
   identity Reader on the storage account and Storage Blob Data Contributor
   scoped to the container. Allow HTTPS to ARM and the private Blob endpoint.
3. Run python manage.py check_maxlooking_storage in the target environment.
   For Luxembourg Extended Zone the adapter requires the Germany West Central
   parent, an explicit ARM extendedLocation of type EdgeZone named luxembourg,
   a compatible primary location, Premium_LRS and BlockBlobStorage.
   Germany West Central alone never qualifies. A standalone Luxembourg region
   requires both location fields to equal luxembourg. Secondary locations are
   rejected. Successful account checks are cached for five minutes.
   It checks the container on every read and write. Missing or unrecognized
   locations block access. The check is read-only. Verify write/read/delete
   with a synthetic test image on staging before enabling real uploads.
4. Configure the five-minute retry timer only after the checks below.
   Monitor BlobRemoval rows past their due time. Failed deletes retry after
   five minutes. Interrupted uploads become eligible for removal after one
   hour. Azure retention may keep previous versions beyond application deletion.
5. The storage boundary covers the stored image bytes. Verify the hosting
   region, proxy buffering, temporary request files, database and backups
   separately if processing must also stay in Luxembourg. Disable proxy/CDN
   caching of /photos/ and /moderation/. Set upstream upload size limits.

## Deletion operations and launch checks

The hybrid-maintenance Function invokes the same due-job loop as
`python manage.py retry_maxlooking_deletions`. It runs every five minutes at
second 30 with no startup invocation. The command remains available manually.
Merging changes under `azure-functions/hybrid-maintenance/` publishes the
shared Function App immediately. Separate that release from a staging-only
Django deployment. No timer URL is provisioned automatically.

- [ ] Confirm the target database, private container and managed identity.
  Leave the sticky Django slot setting `MAXLOOKING_DELETION_RETRIES_ENABLED`
  off until a synthetic deletion is authorized. It is independent of the
  public launch switch so closing registration need not stop cleanup.
- [ ] Use a dedicated staging Function App for rehearsal. Set
  `DJANGO_MAXLOOKING_DELETIONS_URL` there to
  `https://test.crush.lu/api/admin/maxlooking-deletions/` only after that route
  exists. Use the existing staging admin bearer credential. Check the shared
  `HYBRID_MAINTENANCE_ENABLED` switch and other timers before enabling anything.
  Never point a production timer at the staging slot.
- [ ] Confirm unauthorized POST returns 401, authorized POST while gated
  returns skipped and enabling retries processes only due jobs. Inspect the
  queue before enabling because this runs real private blob deletions.
  Verify a synthetic failure reschedules and a subsequent run clears the row.
  Check invocation logs and alert on missed runs, skipped responses, HTTP
  failures and persistent overdue rows. A 503 signals rescheduled work.
  Each pass starts at most 500 jobs and stops starting jobs after 75 seconds.
  An in-flight storage call can exceed that budget. Pause by removing the
  timer URL or disabling the slot switch. Preserve pending jobs and arrange
  manual retries during interruptions.
- [ ] Record the moderation owner, review frequency and escalation channel.
  Test anonymous, unverified, ordinary, self-review and staff access. Verify
  that only verified staff granted `maxlooking.moderate_photo` can see pending
  photos from other eligible owners and that decisions revoke preview access.
- [ ] Record privacy sign-off for policy version, age declaration, retention,
  backup expiry, deletion response times and processor locations. Verify no
  gallery sharing with Crush or the demo. Check that withdrawal and account
  erasure block photo access immediately and that stored copies are removed
  under the documented retention rules. Use synthetic fixtures only.

## Private comparison and search previews

The primary tool at `/compare/` works without an account. Visitors open one or
two local photos, adjust the crops independently and download their favorite.
The circle shows how an avatar will look in a round frame and exports as a square.
Only the rendered pixels go into the JPEG. Clearing or leaving the editor
discards the previews. This page accepts GET and HEAD and blocks script network
connections. Keep gallery uploads and the feedback demo separate from this flow.

The launch gate also covers the editor, robots.txt, sitemap.xml and the fixed
1200 × 630 social-preview.png. Only the anonymous production homepage and
sample demo belong in the sitemap and have indexable page metadata. Leave
staging unindexed. After an approved launch, check the canonical URLs and
public preview card before submitting the sitemap in Search Console.

## Social design and comparison demo

The landing page and member screens use locally hosted DM Sans and Lucide
icons (licenses alongside the static files). The two WebP sheets contain
AI-generated sample portraits. The theme toggle remembers only a display
preference on the current host.

The public GET /demo/ is a client-side walkthrough. Reviews, results and
credits use fixed examples in memory and reset on reload. No real photos
or account details are passed to the demo script. Member uploads, approval
and withdrawal do not publish anything to reviewers. Live comparisons
would require separate sharing consent and server-side authorization.
