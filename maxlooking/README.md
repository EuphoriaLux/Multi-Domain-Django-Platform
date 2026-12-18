# MaxLooking beta

Run the existing project's development setup with a local database, then run
`python manage.py migrate` and `python manage.py runserver`. Visit
http://maxlooking.localhost:8000/ with debug enabled. Debug mail is captured
by the project's file backend. Test with `pytest -n0 maxlooking/tests`.

## Identity and access

The domain uses the existing allauth email and password identity. Password
resets apply to the shared account. Sessions stay on their own hosts.
Social callbacks and cross-domain session handoff are outside this release.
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

## Release checklist

- Run migrations and collect static files in the standard deployment.
- Bind maxlooking.lu and www.maxlooking.lu to the production App Service,
  test.maxlooking.lu to staging, and configure DNS and TLS. The existing
  site middleware provisions Django Sites and production redirects www.
- Authorize the Graph sender MAXLOOKING_DEFAULT_FROM_EMAIL (defaults to
  noreply@maxlooking.lu). Confirm sender permissions and domain authentication.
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
4. Schedule python manage.py retry_maxlooking_deletions every five minutes.
   Monitor BlobRemoval rows past their due time. Failed deletes retry after
   five minutes. Interrupted uploads become eligible for removal after one
   hour. Azure retention may keep previous versions beyond application deletion.
5. The storage boundary covers the stored image bytes. Verify the hosting
   region, proxy buffering, temporary request files, database and backups
   separately if processing must also stay in Luxembourg. Disable proxy/CDN
   caching of /photos/ and /moderation/. Set upstream upload size limits.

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
