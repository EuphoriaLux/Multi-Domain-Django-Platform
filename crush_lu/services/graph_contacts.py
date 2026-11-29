# crush_lu/services/graph_contacts.py
"""
Microsoft Graph API service for syncing Crush.lu profiles to Outlook contacts.

Syncs user contact information to the noreply@crush.lu shared mailbox,
allowing caller ID recognition when Crush.lu users call.

Environment:
- Only enabled in production when OUTLOOK_CONTACT_SYNC_ENABLED=true
- Reuses existing Graph API credentials from email backend

Graph API endpoints used:
- POST /users/{mailbox}/contacts - Create contact
- PATCH /users/{mailbox}/contacts/{id} - Update contact
- DELETE /users/{mailbox}/contacts/{id} - Delete contact
- GET /users/{mailbox}/contacts - List contacts
- POST /users/{mailbox}/translateExchangeIds - Migrate IDs to immutable format

Exchange constraints this module has to respect:
- Contact IDs are not stable unless you ask for immutable ones, so every
  create/read sends Prefer: IdType="ImmutableId". A stale ID 404s and the sync
  would otherwise recreate the contact as a duplicate. Requests carrying an
  already-stored ID go through _request_stored_contact(), which re-checks a 404
  in the legacy dialect first -- rows written before this existed still hold
  restIds, and believing that 404 would duplicate every one of them.
  https://learn.microsoft.com/graph/outlook-immutable-id
- Caller-ID lookup in Outlook/Teams matches mobilePhone only in strict E.164,
  so numbers are normalized on the way out.
  https://learn.microsoft.com/microsoftteams/caller-id-policies
- Per app + mailbox: 10,000 requests / 10 min, 4 concurrent, and 150 MB of
  PATCH/POST/PUT per 5 min. The upload cap is why photos are only re-sent when
  they actually change.
  https://learn.microsoft.com/graph/throttling-limits#outlook-service-limits
"""

import logging
import os
import re
import threading
import time
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    import requests

from django.conf import settings

logger = logging.getLogger(__name__)

# Graph API endpoint
GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"

# Category stamped on every contact this service creates. It is the only marker
# that distinguishes our rows from contacts a human put in the shared mailbox,
# so bulk deletes filter on it.
CRUSH_CATEGORY = "Crush.lu"

# Outlook item IDs are NOT stable by default -- they change when the item moves
# container, or when the mailbox is archived/exported and re-imported. We store
# the ID in the DB for the lifetime of the profile, so we must opt in to
# immutable IDs or a moved contact 404s and gets recreated as a duplicate.
# https://learn.microsoft.com/graph/outlook-immutable-id
IMMUTABLE_ID_PREFER = 'IdType="ImmutableId"'

# Rate limiting: delay between profiles during bulk sync (seconds)
SYNC_DELAY_BETWEEN_PROFILES = 0.5

# Retry config for 429 responses
MAX_RETRIES = 3
DEFAULT_RETRY_AFTER = 10  # seconds, if Retry-After header is missing

# Total seconds this service is willing to spend asleep waiting out 429s in a
# single request. Graph's Retry-After can be large; without a ceiling a single
# throttled call could park the caller for MAX_RETRIES * Retry-After seconds.
MAX_RETRY_SLEEP_TOTAL = 30.0
# Signals run on the web request thread, so they get a much tighter budget --
# a user saving their profile must not wait out Exchange throttling.
INTERACTIVE_RETRY_SLEEP_TOTAL = 5.0

# (connect, read) timeouts. The read timeout is the real blocking bound on a
# request thread, so keep it well under the App Service 230s request ceiling.
REQUEST_TIMEOUT = (5, 15)
PHOTO_TIMEOUT = (5, 30)

# E.164: '+', a non-zero country code digit, then up to 14 more digits.
_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_PHONE_SEPARATORS_RE = re.compile(r"[\s\-().]")


def normalize_e164(raw) -> Optional[str]:
    """
    Normalize a phone number to strict E.164, or return None if it can't be.

    This matters for the whole point of the sync: Outlook/Teams caller-ID
    lookup only matches numbers in E.164 format -- '+' followed by digits and
    nothing else. CrushProfile.phone_number's validator permits spaces, dashes
    and parentheses (``^\\+[\\d\\s\\-().]{7,20}$``), and LuxID-sourced writes
    bypass the form's cleaning entirely, so a stored '+352 621 123 456' would
    be pushed to Outlook verbatim and silently never match an inbound call.

    Args:
        raw: Phone number in any of the formats we accept at input.

    Returns:
        str: E.164 number (e.g. '+352621123456'), or None if not normalizable.
    """
    if not raw:
        return None

    cleaned = _PHONE_SEPARATORS_RE.sub("", str(raw))

    # International prefix written the ITU way rather than as '+'.
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]

    if not cleaned.startswith("+"):
        return None

    return cleaned if _E164_RE.match(cleaned) else None


# Formats Exchange accepts for a contact photo as-is. Anything else (WebP,
# which the profile upload form allows, is the one seen on prod) is rejected
# with HTTP 400 InputNotAnImage, so it is re-encoded to JPEG first.
_OUTLOOK_PHOTO_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif"}


def _outlook_compatible_photo(content: bytes):
    """
    Return (bytes, content_type) Exchange will accept, or None if unreadable.

    The type is taken from the bytes, not the filename: the old filename guess
    sent WebP files labelled image/jpeg, which Exchange refused every night for
    the same 15 members (2026-11 prod logs).
    """
    import io

    from PIL import Image, UnidentifiedImageError

    try:
        image = Image.open(io.BytesIO(content))
        fmt = image.format
    except (UnidentifiedImageError, OSError):
        return None

    if fmt in _OUTLOOK_PHOTO_FORMATS:
        return content, _OUTLOOK_PHOTO_FORMATS[fmt]

    try:
        image = image.convert("RGB")
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=85)
    except OSError:
        return None
    return out.getvalue(), "image/jpeg"


# MSAL's token cache lives on the application object, so a fresh
# ConfidentialClientApplication per call means acquire_token_silent always
# misses and every Graph operation pays a round trip to login.microsoftonline.com.
# Cache one app per (tenant, client) and let MSAL handle expiry.
_MSAL_APP_CACHE = {}
_MSAL_APP_LOCK = threading.Lock()


def _get_msal_app(tenant_id: str, client_id: str, client_secret: str):
    """Return a process-wide cached MSAL confidential client application."""
    key = (tenant_id, client_id)
    app = _MSAL_APP_CACHE.get(key)
    if app is not None:
        return app

    with _MSAL_APP_LOCK:
        # Re-check: another thread may have built it while we waited.
        app = _MSAL_APP_CACHE.get(key)
        if app is None:
            try:
                import msal
            except ImportError:
                raise ImportError(
                    "msal package is required for Graph API contact sync. "
                    "Install with: pip install msal"
                )

            app = msal.ConfidentialClientApplication(
                client_id,
                authority=f"https://login.microsoftonline.com/{tenant_id}",
                client_credential=client_secret,
            )
            _MSAL_APP_CACHE[key] = app

    return app


def is_sync_enabled(request=None) -> bool:
    """
    Check if Outlook contact sync is enabled for this environment.

    Returns True only in production when explicitly enabled AND for Crush.lu only.
    This prevents test data from syncing to Outlook contacts and ensures sync
    only happens for the Crush.lu platform, not other platforms in the multi-domain app.

    Args:
        request: Optional HttpRequest object. If provided, uses request.urlconf
                 to determine the platform. If not provided, assumes Crush.lu.

    Returns:
        bool: True if sync is enabled, False otherwise
    """
    import sys

    # NEVER sync during tests (check for actual test execution, not just imported modules)
    # pytest sets sys._called_from_test, Django sets DJANGO_TEST_PROCESSES during testing
    if hasattr(sys, "_called_from_test") or os.getenv("DJANGO_TEST_PROCESSES"):
        return False

    # Never sync in DEBUG mode (local development)
    if settings.DEBUG:
        return False

    # ONLY sync for Crush.lu platform (not VinsDelux, Entreprinder, etc.)
    # Check request.urlconf (set by DomainURLRoutingMiddleware) or fallback to ROOT_URLCONF
    if request is not None:
        current_urlconf = getattr(request, "urlconf", None) or getattr(
            settings, "ROOT_URLCONF", ""
        )
    else:
        # When called without request (e.g., from management command or Azure Function),
        # assume it's for Crush.lu since this is the crush_lu app
        current_urlconf = "azureproject.urls_crush"

    if "urls_crush" not in current_urlconf:
        return False

    # Explicit opt-in required via environment variable
    return os.getenv("OUTLOOK_CONTACT_SYNC_ENABLED", "").lower() == "true"


class GraphContactsService:
    """
    Sync Crush.lu profiles to Outlook contacts via Microsoft Graph API.

    Uses the same credentials as the Graph email backend to access
    the noreply@crush.lu shared mailbox contacts.
    """

    def __init__(self, retry_budget: float = MAX_RETRY_SLEEP_TOTAL):
        """
        Initialize with Graph API credentials from environment or settings.

        Args:
            retry_budget: Maximum total seconds to spend sleeping between 429
                retries within a single request. Callers on the web request
                thread should pass INTERACTIVE_RETRY_SLEEP_TOTAL.
        """
        self.retry_budget = retry_budget

        # Try environment variables first (for local dev with .env),
        # then fall back to settings (for production)
        self.tenant_id = os.getenv("GRAPH_TENANT_ID") or getattr(
            settings, "GRAPH_TENANT_ID", None
        )
        self.client_id = os.getenv("GRAPH_CLIENT_ID") or getattr(
            settings, "GRAPH_CLIENT_ID", None
        )
        self.client_secret = os.getenv("GRAPH_CLIENT_SECRET") or getattr(
            settings, "GRAPH_CLIENT_SECRET", None
        )
        self.mailbox = (
            os.getenv("GRAPH_FROM_EMAIL")
            or getattr(settings, "GRAPH_FROM_EMAIL", None)
            or "noreply@crush.lu"
        )

        if not all([self.tenant_id, self.client_id, self.client_secret]):
            raise ValueError(
                "Microsoft Graph credentials not configured. "
                "Set GRAPH_TENANT_ID, GRAPH_CLIENT_ID, and GRAPH_CLIENT_SECRET."
            )

    def get_access_token(self) -> str:
        """
        Get access token using client credentials flow (app-only authentication).

        Same pattern as graph_email_backend.py for consistency.

        Returns:
            str: Access token for Graph API calls

        Raises:
            ImportError: If msal package is not installed
            Exception: If token acquisition fails
        """
        scope = ["https://graph.microsoft.com/.default"]

        app = _get_msal_app(self.tenant_id, self.client_id, self.client_secret)

        # Try to get token from cache first. The app object is process-cached,
        # so this genuinely hits MSAL's token cache rather than always missing.
        result = app.acquire_token_silent(scope, account=None)
        if not result:
            # No cached token, acquire new one
            result = app.acquire_token_for_client(scopes=scope)

        if "access_token" in result:
            return result["access_token"]
        else:
            error = result.get(
                "error_description", result.get("error", "Unknown error")
            )
            logger.error(f"Failed to acquire Graph API access token: {error}")
            raise Exception(f"Failed to acquire access token: {error}")

    def _request_with_retry(self, method, url, **kwargs) -> "requests.Response":
        """
        Make an HTTP request with automatic retry on 429 (Too Many Requests).

        Reads the Retry-After header from Graph API and sleeps before retrying,
        up to a total of self.retry_budget seconds. The budget matters because
        this can be called from a signal on the web request thread, where an
        unbounded Retry-After would hold the thread for the whole wait.

        Args:
            method: HTTP method ('get', 'post', 'patch', 'put', 'delete')
            url: Request URL
            **kwargs: Passed to requests.request()

        Returns:
            requests.Response: The final response, which may still be a 429 if
                retries or the sleep budget were exhausted.
        """
        import requests

        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        slept = 0.0

        for attempt in range(MAX_RETRIES + 1):
            response = requests.request(method, url, **kwargs)

            if response.status_code != 429:
                return response

            # Parse Retry-After header (seconds)
            retry_after = DEFAULT_RETRY_AFTER
            retry_header = response.headers.get("Retry-After")
            if retry_header:
                try:
                    retry_after = int(retry_header)
                except (ValueError, TypeError):
                    pass

            if attempt >= MAX_RETRIES:
                # All retries exhausted, return the 429 response
                return response

            if slept + retry_after > self.retry_budget:
                logger.warning(
                    f"Graph API throttled (429); Retry-After {retry_after}s would "
                    f"exceed the {self.retry_budget}s sleep budget, giving up after "
                    f"{attempt} retries"
                )
                return response

            logger.warning(
                f"Graph API throttled (429), retry {attempt + 1}/{MAX_RETRIES} "
                f"after {retry_after}s"
            )
            time.sleep(retry_after)
            slept += retry_after

        return response  # Should not reach here

    def _request_stored_contact(self, method, url, headers, **kwargs):
        """
        Request a contact by its stored ID, tolerating the legacy ID dialect.

        A stored outlook_contact_id is only an immutable ID once
        backfill_outlook_immutable_ids has run against this database. Asserting
        the immutable dialect on a row that still holds a legacy restId risks a
        404 for a contact that is perfectly alive -- and every 404 path here
        clears the stored ID, so the next sync would create a *second* contact
        for that member. That is precisely the duplication this change exists to
        prevent, and it would hit every pre-existing profile at once on the
        first nightly run after deploy.

        Rather than make correctness depend on someone remembering to run a
        management command, a 404 is re-checked once without the Prefer header
        before it is believed. Costs nothing when the ID is already immutable
        (no 404, no second call), and self-heals when it is not.

        Args:
            method: HTTP method
            url: Request URL containing the stored contact ID
            headers: Headers WITHOUT the Prefer header; it is added here
            **kwargs: Passed through to the request

        Returns:
            requests.Response: from whichever dialect the contact answered to.
        """
        response = self._request_with_retry(
            method,
            url,
            headers={**headers, "Prefer": IMMUTABLE_ID_PREFER},
            **kwargs,
        )

        if response.status_code != 404:
            return response

        legacy_response = self._request_with_retry(
            method, url, headers=headers, **kwargs
        )

        if legacy_response.status_code != 404:
            logger.warning(
                "Outlook contact answered to the legacy restId dialect but not "
                "the immutable one. Stored IDs have not been migrated yet -- run "
                "`manage.py backfill_outlook_immutable_ids` so contacts survive "
                "being moved between folders."
            )

        return legacy_response

    def _build_contact_payload(self, profile) -> dict:
        """
        Build the contact JSON payload from a CrushProfile.

        Maps CrushProfile fields to Outlook contact fields.

        Args:
            profile: CrushProfile instance

        Returns:
            dict: Contact payload for Graph API
        """
        user = profile.user

        # Build display name with suffix for identification
        display_name = f"{user.first_name} {user.last_name}".strip()
        if display_name:
            display_name = f"{display_name} (Crush.lu)"
        else:
            display_name = f"{user.email} (Crush.lu)"

        # Build notes with profile information
        notes_parts = [
            "Crush.lu User",
            "━" * 20,
            f"Profile ID: {profile.pk}",
        ]

        # Profile status
        if profile.is_approved:
            notes_parts.append("Status: Approved")
        else:
            # Check submission status (only if profile has been saved)
            if profile.pk:
                from crush_lu.models import ProfileSubmission

                submission = ProfileSubmission.objects.filter(profile=profile).first()
                if submission:
                    notes_parts.append(f"Status: {submission.get_status_display()}")
                else:
                    notes_parts.append("Status: Not Submitted")
            else:
                notes_parts.append("Status: Not Submitted")

        # Gender
        if profile.gender:
            gender_display = dict(profile.GENDER_CHOICES).get(
                profile.gender, profile.gender
            )
            notes_parts.append(f"Gender: {gender_display}")

        # Age (with defensive check for corrupted date_of_birth data)
        try:
            if profile.age:
                notes_parts.append(f"Age: {profile.age}")
        except (AttributeError, TypeError):
            # date_of_birth might be corrupted (stored as string instead of date)
            logger.warning(
                f"Profile {profile.pk} has invalid date_of_birth: "
                f"{type(profile.date_of_birth).__name__}"
            )

        # Location
        if profile.location:
            notes_parts.append(f"Location: {profile.location}")

        notes_parts.append("━" * 20)

        # Admin URL
        admin_url = (
            f"https://crush.lu/crush-admin/crush_lu/crushprofile/{profile.pk}/change/"
        )
        notes_parts.append(f"Admin: {admin_url}")

        # Build the contact payload
        payload = {
            "displayName": display_name,
            "categories": [CRUSH_CATEGORY],
            "personalNotes": "\n".join(notes_parts),
            "businessHomePage": admin_url,
        }

        # Given name and surname
        if user.first_name:
            payload["givenName"] = user.first_name
        if user.last_name:
            payload["surname"] = user.last_name

        # Mobile phone (primary identifier for caller ID). Must be strict E.164
        # or Outlook/Teams will never match it against an inbound call.
        #
        # The key is always emitted, as null when there is no usable number.
        # Graph PATCH is a merge, so *omitting* it would leave whatever was
        # synced before in place: a member whose number becomes unusable would
        # keep resolving caller ID from their previous one, which by then may
        # have been reassigned to somebody else entirely.
        e164 = normalize_e164(profile.phone_number)
        payload["mobilePhone"] = e164

        if profile.phone_number and not e164:
            logger.warning(
                f"Profile {profile.pk} phone_number is not normalizable to "
                f"E.164; clearing the Outlook mobile number (caller ID cannot "
                f"match it)"
            )

        # Email
        if user.email:
            payload["emailAddresses"] = [
                {
                    "address": user.email,
                    "name": f"{user.first_name} {user.last_name}".strip() or user.email,
                }
            ]

        # Birthday (with defensive check for corrupted data)
        if profile.date_of_birth:
            try:
                # date_of_birth should be a date object, but may be corrupted as string
                if hasattr(profile.date_of_birth, "isoformat"):
                    payload["birthday"] = profile.date_of_birth.isoformat()
                else:
                    # It's already a string - try to use it directly
                    logger.warning(
                        f"Profile {profile.pk} date_of_birth is a string, not a date object"
                    )
                    payload["birthday"] = str(profile.date_of_birth)
            except (AttributeError, TypeError) as e:
                logger.warning(f"Profile {profile.pk} has invalid date_of_birth: {e}")

        # Location as business address city
        if profile.location:
            payload["businessAddress"] = {
                "city": profile.location,
                "countryOrRegion": "Luxembourg",
            }

        return payload

    def _upload_contact_photo(
        self, contact_id: str, profile, token: str, force: bool = False
    ) -> bool:
        """
        Upload profile photo to an Outlook contact, if it changed.

        Photos are the only large payload this sync moves, and Exchange caps a
        mailbox at 150 MB of PATCH/POST/PUT in any 5-minute window. Re-uploading
        every photo on every nightly pass is the most likely way to hit that
        ceiling, so uploads are gated on photo_1's storage key changing.
        user_photo_path() mints a fresh UUID filename per upload, which makes
        the key a reliable change marker and costs no I/O to compare.

        Args:
            contact_id: The Outlook contact ID
            profile: CrushProfile instance with photo_1
            token: Access token for Graph API
            force: Upload even if the photo key is unchanged

        Returns:
            bool: True if a photo was uploaded, False if skipped or failed
        """
        if not profile.photo_1:
            return False

        photo_key = profile.photo_1.name or ""
        if not force and photo_key and photo_key == profile.outlook_photo_key:
            logger.debug(f"Profile {profile.pk} photo unchanged, skipping photo upload")
            return False

        try:
            # Read the photo file
            photo_content = profile.photo_1.read()
            profile.photo_1.seek(0)  # Reset file pointer

            if not photo_content:
                logger.debug(f"Profile {profile.pk} photo_1 is empty")
                return False

            prepared = _outlook_compatible_photo(photo_content)
            if prepared is None:
                logger.warning(
                    f"Profile {profile.pk} photo_1 could not be read as an image, "
                    f"skipping photo upload"
                )
                return False
            photo_content, content_type = prepared

            # Upload photo via Graph API
            endpoint = f"{GRAPH_API_BASE}/users/{self.mailbox}/contacts/{contact_id}/photo/$value"
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": content_type,
            }

            # contact_id may be in either dialect depending on whether the
            # backfill has run, so the header is applied (and retried without)
            # by the helper rather than hardcoded here.
            response = self._request_stored_contact(
                "put",
                endpoint,
                headers,
                data=photo_content,
                timeout=PHOTO_TIMEOUT,
            )

            if response.status_code in [200, 204]:
                logger.info(f"Uploaded photo for contact {contact_id}")
                self._remember_photo_key(profile, photo_key)
                return True
            else:
                logger.warning(
                    f"Failed to upload photo for contact {contact_id}: "
                    f"HTTP {response.status_code} - {response.text}"
                )
                return False

        except Exception as e:
            logger.warning(f"Error uploading photo for contact {contact_id}: {e}")
            return False

    @staticmethod
    def _forget_contact_id(profile) -> None:
        """
        Drop a contact ID that Outlook no longer recognises.

        Clearing it is what lets sync_profile fall through to create_contact and
        rebuild the contact. Every 404 path must go through here: leaving a dead
        ID on the profile strands it permanently, because update_contact keeps
        being chosen over create_contact and keeps failing.

        outlook_photo_key is cleared alongside it, because it describes a photo
        on the contact that just went away. Leaving it set means that if the
        recreate's photo upload fails even once, the key still equals
        photo_1.name, so every later sync sees "photo unchanged" and skips the
        upload -- the contact would stay photo-less until the member happened to
        change their picture.
        """
        logger.warning(
            f"Outlook contact {profile.outlook_contact_id} not found for "
            f"profile {profile.pk}, will recreate"
        )
        profile.outlook_contact_id = ""
        profile.outlook_photo_key = ""
        profile.save(update_fields=["outlook_contact_id", "outlook_photo_key"])

    @staticmethod
    def _remember_photo_key(profile, photo_key: str) -> None:
        """
        Record which photo is currently live on the Outlook contact.

        Written with QuerySet.update() rather than save() so it can't re-enter
        the post_save sync signal.
        """
        from crush_lu.models import CrushProfile

        profile.outlook_photo_key = photo_key
        if profile.pk:
            CrushProfile.objects.filter(pk=profile.pk).update(
                outlook_photo_key=photo_key
            )

    def create_contact(self, profile, force: bool = False) -> Optional[str]:
        """
        Create a new contact in Outlook.

        Args:
            profile: CrushProfile instance
            force: If True, bypass environment check (for local testing)

        Returns:
            str: Outlook contact ID if successful, None otherwise
        """
        if not force and not is_sync_enabled():
            logger.debug("Outlook contact sync disabled for this environment")
            return None

        try:
            token = self.get_access_token()
            payload = self._build_contact_payload(profile)

            endpoint = f"{GRAPH_API_BASE}/users/{self.mailbox}/contacts"
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                # Ask for an ID that survives the contact being moved between
                # folders -- we persist it on the profile indefinitely.
                "Prefer": IMMUTABLE_ID_PREFER,
            }

            response = self._request_with_retry(
                "post", endpoint, headers=headers, json=payload
            )

            if response.status_code in [200, 201]:
                data = response.json()
                contact_id = data.get("id")
                logger.info(
                    f"Created Outlook contact for profile {profile.pk}: {contact_id}"
                )

                # Upload photo if available. force=True because this is a brand
                # new contact with no photo on it, even if outlook_photo_key is
                # still set from a previous contact that was deleted.
                if profile.photo_1:
                    self._upload_contact_photo(contact_id, profile, token, force=True)

                return contact_id
            else:
                logger.error(
                    f"Failed to create Outlook contact for profile {profile.pk}: "
                    f"HTTP {response.status_code} - {response.text}"
                )
                return None

        except Exception as e:
            logger.error(
                f"Error creating Outlook contact for profile {profile.pk}: {e}"
            )
            return None

    def update_contact(self, profile, force: bool = False) -> bool:
        """
        Update an existing contact in Outlook.

        Args:
            profile: CrushProfile instance with outlook_contact_id set
            force: If True, bypass environment check (for local testing)

        Returns:
            bool: True if successful, False otherwise
        """
        if not force and not is_sync_enabled():
            logger.debug("Outlook contact sync disabled for this environment")
            return False

        if not profile.outlook_contact_id:
            logger.warning(
                f"Cannot update contact for profile {profile.pk}: no outlook_contact_id"
            )
            return False

        try:
            token = self.get_access_token()
            payload = self._build_contact_payload(profile)

            endpoint = f"{GRAPH_API_BASE}/users/{self.mailbox}/contacts/{profile.outlook_contact_id}"
            auth_header = {"Authorization": f"Bearer {token}"}

            # Fetch current ETag to avoid 412 concurrency conflicts
            get_response = self._request_stored_contact(
                "get",
                endpoint,
                auth_header,
                params={"$select": "id"},
            )
            if get_response.status_code == 404:
                self._forget_contact_id(profile)
                return False
            if get_response.status_code == 429:
                logger.error(
                    f"Failed to update Outlook contact for profile {profile.pk}: "
                    f"throttled after retries"
                )
                return False
            etag = get_response.headers.get("ETag")

            headers = {
                **auth_header,
                "Content-Type": "application/json",
            }
            if etag:
                headers["If-Match"] = etag

            response = self._request_stored_contact(
                "patch", endpoint, headers, json=payload
            )

            if response.status_code in [200, 204]:
                logger.info(
                    f"Updated Outlook contact for profile {profile.pk}: "
                    f"{profile.outlook_contact_id}"
                )

                # Update photo only if it actually changed
                if profile.photo_1:
                    self._upload_contact_photo(
                        profile.outlook_contact_id, profile, token
                    )

                return True
            elif response.status_code == 404:
                # Contact no longer exists - clear the ID and try to create
                self._forget_contact_id(profile)
                return False
            elif response.status_code == 412:
                # ETag mismatch - contact was modified concurrently, retry once
                logger.warning(
                    f"Concurrency conflict updating contact for profile "
                    f"{profile.pk}, retrying"
                )
                get_response = self._request_stored_contact(
                    "get",
                    endpoint,
                    auth_header,
                    params={"$select": "id"},
                )
                # The contact can be deleted between the conflicting write and
                # this retry. Without this the dead ID is never cleared and the
                # profile is stuck: update is chosen over create forever.
                if get_response.status_code == 404:
                    self._forget_contact_id(profile)
                    return False

                etag = get_response.headers.get("ETag")
                if etag:
                    headers["If-Match"] = etag
                response = self._request_stored_contact(
                    "patch", endpoint, headers, json=payload
                )
                if response.status_code == 404:
                    self._forget_contact_id(profile)
                    return False
                if response.status_code in [200, 204]:
                    logger.info(
                        f"Updated Outlook contact for profile {profile.pk} "
                        f"on retry: {profile.outlook_contact_id}"
                    )
                    if profile.photo_1:
                        self._upload_contact_photo(
                            profile.outlook_contact_id, profile, token
                        )
                    return True
                logger.error(
                    f"Failed to update Outlook contact for profile {profile.pk} "
                    f"after retry: HTTP {response.status_code} - {response.text}"
                )
                return False
            else:
                logger.error(
                    f"Failed to update Outlook contact for profile {profile.pk}: "
                    f"HTTP {response.status_code} - {response.text}"
                )
                return False

        except Exception as e:
            logger.error(
                f"Error updating Outlook contact for profile {profile.pk}: {e}"
            )
            return False

    def delete_contact(self, outlook_contact_id: str, force: bool = False) -> bool:
        """
        Delete a contact from Outlook.

        Args:
            outlook_contact_id: The Outlook contact ID to delete
            force: If True, bypass environment check (for local testing)

        Returns:
            bool: True if successful, False otherwise
        """
        if not force and not is_sync_enabled():
            logger.debug("Outlook contact sync disabled for this environment")
            return False

        try:
            token = self.get_access_token()

            endpoint = (
                f"{GRAPH_API_BASE}/users/{self.mailbox}/contacts/{outlook_contact_id}"
            )
            headers = {"Authorization": f"Bearer {token}"}

            # Routed through the dialect-tolerant helper for two reasons: the ID
            # may be immutable (from create/backfill/list) and needs the Prefer
            # header, or it may still be a legacy restId and must not be given
            # one. Getting it wrong here is the worst case in this module --
            # 404 is treated as success below, so a dialect mismatch would
            # report a clean deletion while leaving the contact and its PII
            # sitting in the shared mailbox.
            response = self._request_stored_contact("delete", endpoint, headers)

            if response.status_code in [200, 204]:
                logger.info(f"Deleted Outlook contact: {outlook_contact_id}")
                return True
            elif response.status_code == 404:
                # Already deleted
                logger.info(f"Outlook contact already deleted: {outlook_contact_id}")
                return True
            else:
                logger.error(
                    f"Failed to delete Outlook contact {outlook_contact_id}: "
                    f"HTTP {response.status_code} - {response.text}"
                )
                return False

        except Exception as e:
            logger.error(f"Error deleting Outlook contact {outlook_contact_id}: {e}")
            return False

    def translate_ids_to_immutable(self, contact_ids: list) -> dict:
        """
        Translate default-format Outlook IDs into immutable IDs.

        Used once, to migrate outlook_contact_id values that were stored before
        this service started sending Prefer: IdType="ImmutableId". Graph accepts
        up to 1000 IDs per call.
        https://learn.microsoft.com/graph/outlook-immutable-id#updating-existing-data

        Args:
            contact_ids: Default-format ("restId") contact IDs, max 1000.

        Returns:
            dict: {source_id: immutable_id} for the IDs that translated cleanly.
                IDs Graph reported an error for are omitted and logged -- most
                often because they are already immutable.
        """
        if not contact_ids:
            return {}

        if len(contact_ids) > 1000:
            raise ValueError("translateExchangeIds accepts at most 1000 IDs per call")

        token = self.get_access_token()
        endpoint = f"{GRAPH_API_BASE}/users/{self.mailbox}/translateExchangeIds"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        payload = {
            "inputIds": list(contact_ids),
            "sourceIdType": "restId",
            "targetIdType": "restImmutableEntryId",
        }

        response = self._request_with_retry(
            "post", endpoint, headers=headers, json=payload
        )

        if response.status_code != 200:
            raise RuntimeError(
                f"translateExchangeIds failed: HTTP {response.status_code} - "
                f"{response.text}"
            )

        translated = {}
        for item in response.json().get("value", []):
            source_id = item.get("sourceId")
            target_id = item.get("targetId")
            error = item.get("errorDetails")

            if error or not target_id or not source_id:
                logger.warning(
                    f"Could not translate contact ID {str(source_id)[:24]}...: "
                    f"{error or 'no targetId returned'}"
                )
                continue

            translated[source_id] = target_id

        return translated

    def sync_profile(self, profile, force: bool = False) -> Optional[str]:
        """
        Sync a single profile to Outlook contacts.

        Creates a new contact if outlook_contact_id is empty,
        otherwise updates the existing contact.

        Args:
            profile: CrushProfile instance
            force: If True, bypass environment check (for local testing)

        Returns:
            str: Outlook contact ID if successful, None otherwise
        """
        if not force and not is_sync_enabled():
            logger.debug("Outlook contact sync disabled for this environment")
            return None

        # Skip profiles without phone numbers (can't identify callers)
        if not profile.phone_number:
            logger.debug(f"Skipping profile {profile.pk} - no phone number")
            return None

        if profile.outlook_contact_id:
            # Update existing contact
            success = self.update_contact(profile, force=force)
            if success:
                return profile.outlook_contact_id
            # If update failed (e.g., contact deleted), try to create
            if not profile.outlook_contact_id:
                # ID was cleared by update_contact due to 404
                contact_id = self.create_contact(profile, force=force)
                if contact_id:
                    profile.outlook_contact_id = contact_id
                    profile.save(update_fields=["outlook_contact_id"])
                    return contact_id
            return None
        else:
            # Create new contact
            contact_id = self.create_contact(profile, force=force)
            if contact_id:
                profile.outlook_contact_id = contact_id
                profile.save(update_fields=["outlook_contact_id"])
                return contact_id
            return None

    def remove_stale_contact(self, profile, reason: str) -> bool:
        """
        Delete the contact of a profile that should no longer have one, and
        clear its stored ID -- but only once the contact is actually gone.

        delete_contact() returns False for a throttle that outlasted the retry
        budget, a 5xx, or an auth failure. Clearing the ID on those would drop
        the only DB handle to a contact still holding PII in the shared
        mailbox, so it is kept for the next attempt.

        Returns:
            bool: True if the contact is gone and the ID was cleared.
        """
        from crush_lu.models import CrushProfile

        contact_id = profile.outlook_contact_id
        if not contact_id:
            return True

        if not self.delete_contact(contact_id):
            logger.warning(
                f"Failed to delete Outlook contact for profile {profile.pk} "
                f"({reason}); keeping the ID so it can be retried"
            )
            return False

        # update() rather than save() so this cannot re-enter the post_save sync.
        CrushProfile.objects.filter(pk=profile.pk).update(outlook_contact_id="")
        profile.outlook_contact_id = ""
        logger.info(f"Deleted Outlook contact for profile {profile.pk} ({reason})")
        return True

    def sync_all_profiles(self, dry_run: bool = False) -> dict:
        """
        Sync all phone-verified CrushProfiles to Outlook contacts.

        Syncs profiles with verified phone numbers to enable caller ID,
        regardless of approval status.

        Args:
            dry_run: If True, only preview what would be synced

        Returns:
            dict: Statistics about the sync operation
                {
                    'total': int,
                    'synced': int,
                    'skipped': int,
                    'errors': int,
                    'dry_run': bool
                }
        """
        from crush_lu.models import CrushProfile
        from crush_lu.signals import is_test_user

        stats = {
            "total": 0,
            "synced": 0,
            "skipped": 0,
            "errors": 0,
            "removed": 0,
            "dry_run": dry_run,
        }

        if not is_sync_enabled() and not dry_run:
            logger.warning("Outlook contact sync disabled for this environment")
            return stats

        # Only sync phone-verified profiles (caller ID requires verified phone)
        # Exclude inactive/deleted users as a safety net
        profiles = (
            CrushProfile.objects.select_related("user")
            .filter(
                phone_verified=True,
                phone_number__isnull=False,
                user__is_active=True,
            )
            .exclude(phone_number="")
        )
        stats["total"] = profiles.count()

        for profile in profiles:
            # Skip test users
            if is_test_user(profile.user):
                stats["skipped"] += 1
                if dry_run:
                    logger.info(
                        f"[DRY RUN] Would skip profile {profile.pk} "
                        f"({profile.user.email}) - test user"
                    )
                continue

            # Skip profiles without phone numbers
            if not profile.phone_number:
                stats["skipped"] += 1
                if dry_run:
                    logger.info(
                        f"[DRY RUN] Would skip profile {profile.pk} "
                        f"({profile.user.email}) - no phone number"
                    )
                continue

            if dry_run:
                action = "update" if profile.outlook_contact_id else "create"
                # Log without PII - only use profile ID and user ID
                logger.info(
                    f"[DRY RUN] Would {action} contact for profile {profile.pk} (user ID: {profile.user.id})"
                )
                stats["synced"] += 1
            else:
                try:
                    result = self.sync_profile(profile)
                    if result:
                        stats["synced"] += 1
                    else:
                        stats["errors"] += 1
                except Exception as e:
                    logger.error(f"Error syncing profile {profile.pk}: {e}")
                    stats["errors"] += 1

                # Rate limit: pause between profiles to avoid Graph API throttling
                time.sleep(SYNC_DELAY_BETWEEN_PROFILES)

        self._remove_stale_contacts(stats, dry_run)

        return stats

    def _remove_stale_contacts(self, stats: dict, dry_run: bool) -> None:
        """
        Backstop for contacts the signals did not remove.

        The loop above only visits profiles that should have a contact, so a
        profile that drops out of that set keeps its contact forever unless a
        signal deleted it at the time. That happens: deactivating a user (ban,
        account deletion, duplicate merge) never saves the profile, writes via
        QuerySet.update() send no signal, and a failed delete keeps the ID on
        purpose. A prod audit on 2026-11-29 found 12 such contacts.
        """
        from django.db.models import Q

        from crush_lu.models import CrushProfile

        stale = (
            CrushProfile.objects.exclude(outlook_contact_id="")
            .exclude(outlook_contact_id__isnull=True)
            .filter(
                Q(user__is_active=False)
                | Q(phone_verified=False)
                | Q(phone_number__isnull=True)
                | Q(phone_number="")
            )
        )

        for profile in stale.select_related("user"):
            if not profile.user.is_active:
                reason = "user inactive"
            elif not profile.phone_number:
                reason = "phone cleared"
            else:
                reason = "phone unverified"

            if dry_run:
                logger.info(
                    f"[DRY RUN] Would delete Outlook contact for profile "
                    f"{profile.pk} ({reason})"
                )
                stats["removed"] += 1
                continue

            try:
                if self.remove_stale_contact(profile, reason):
                    stats["removed"] += 1
                else:
                    stats["errors"] += 1
            except Exception as e:
                logger.error(
                    f"Error deleting stale contact for profile {profile.pk}: {e}"
                )
                stats["errors"] += 1

            time.sleep(SYNC_DELAY_BETWEEN_PROFILES)

    def list_all_contacts_from_outlook(self) -> list:
        """
        List all contacts from Outlook mailbox via Graph API.

        Only the fields the callers actually read are requested -- without
        $select, Graph returns every property of every contact, which on a
        mailbox of a few thousand rows is a large multiple of the payload we
        need and counts fully against the mailbox request budget.

        Returns:
            list: List of contact objects with id, displayName, categories,
                personalNotes, emailAddresses and mobilePhone
        """
        if not is_sync_enabled():
            logger.warning("Outlook contact sync disabled for this environment")
            return []

        try:
            token = self.get_access_token()
            endpoint = f"{GRAPH_API_BASE}/users/{self.mailbox}/contacts"
            headers = {
                "Authorization": f"Bearer {token}",
                "Prefer": IMMUTABLE_ID_PREFER,
            }
            params = {
                "$select": (
                    "id,displayName,categories,personalNotes,"
                    "emailAddresses,mobilePhone"
                ),
                "$top": "100",
            }

            contacts = []
            next_link = endpoint

            # Handle pagination. Only the first request carries params -- the
            # nextLink already encodes them.
            while next_link:
                response = self._request_with_retry(
                    "get",
                    next_link,
                    headers=headers,
                    params=params if next_link == endpoint else None,
                )

                if response.status_code != 200:
                    logger.error(
                        f"Failed to list Outlook contacts: "
                        f"HTTP {response.status_code} - {response.text}"
                    )
                    break

                data = response.json()
                contacts.extend(data.get("value", []))
                next_link = data.get("@odata.nextLink")

            logger.info(f"Found {len(contacts)} contacts in Outlook mailbox")
            return contacts

        except Exception as e:
            logger.error(f"Error listing Outlook contacts: {e}")
            return []

    def delete_all_contacts_from_outlook(self, include_foreign: bool = False) -> dict:
        """
        Delete the contacts this service created from the Outlook mailbox.

        This deletes contacts directly from Outlook, regardless of database state.
        Use with extreme caution - this is a destructive operation!

        By default only contacts carrying the 'Crush.lu' category are removed.
        noreply@crush.lu is a shared mailbox, so anything a human filed there is
        collateral damage if we delete indiscriminately -- and this method is
        reachable over HTTP via delete_all_contacts_endpoint.

        Args:
            include_foreign: Also delete contacts without the Crush.lu category.
                Off by default; this is the genuinely unbounded blast radius.

        Returns:
            dict: Statistics about the deletion
                {
                    'total': int,      # Contacts considered for deletion
                    'deleted': int,    # Successfully deleted
                    'errors': int,     # Failed deletions
                    'skipped': int,    # Foreign contacts left alone
                }
        """
        stats = {"total": 0, "deleted": 0, "errors": 0, "skipped": 0}

        if not is_sync_enabled():
            logger.warning("Outlook contact sync disabled for this environment")
            return stats

        # Get all contacts from Outlook
        all_contacts = self.list_all_contacts_from_outlook()

        if include_foreign:
            contacts = all_contacts
        else:
            contacts = [
                c for c in all_contacts if CRUSH_CATEGORY in (c.get("categories") or [])
            ]
            stats["skipped"] = len(all_contacts) - len(contacts)
            if stats["skipped"]:
                logger.warning(
                    f"Leaving {stats['skipped']} contact(s) without the "
                    f"'{CRUSH_CATEGORY}' category untouched in {self.mailbox}"
                )

        stats["total"] = len(contacts)

        logger.warning(f"Deleting {stats['total']} contacts from Outlook mailbox...")

        # Delete each contact
        for contact in contacts:
            contact_id = contact.get("id")
            display_name = contact.get("displayName", "Unknown")

            try:
                success = self.delete_contact(contact_id)
                if success:
                    stats["deleted"] += 1
                    logger.info(f"Deleted: {display_name} ({contact_id})")
                else:
                    stats["errors"] += 1
                    logger.error(f"Failed to delete: {display_name} ({contact_id})")
            except Exception as e:
                logger.error(f"Error deleting contact {display_name}: {e}")
                stats["errors"] += 1

            # Same pacing as sync_all_profiles. A mailbox with a lot of stray
            # contacts would otherwise burst far harder than the nightly sync
            # against the 10,000-requests-per-10-minutes mailbox budget, and
            # this is an admin cleanup where wall-clock does not matter.
            time.sleep(SYNC_DELAY_BETWEEN_PROFILES)

        logger.info(
            f"Deletion complete: {stats['deleted']} deleted, "
            f"{stats['errors']} errors out of {stats['total']} total"
        )

        return stats

    def delete_all_contacts(self) -> dict:
        """
        Delete all Crush.lu contacts from Outlook.

        Use with caution - this removes all synced contacts.

        Returns:
            dict: Statistics about the deletion
                {
                    'total': int,
                    'deleted': int,
                    'errors': int,
                }
        """
        from crush_lu.models import CrushProfile

        stats = {"total": 0, "deleted": 0, "errors": 0}

        if not is_sync_enabled():
            logger.warning("Outlook contact sync disabled for this environment")
            return stats

        profiles = CrushProfile.objects.exclude(
            outlook_contact_id__isnull=True
        ).exclude(outlook_contact_id="")
        stats["total"] = profiles.count()

        for profile in profiles:
            try:
                success = self.delete_contact(profile.outlook_contact_id)
                if success:
                    profile.outlook_contact_id = ""
                    profile.save(update_fields=["outlook_contact_id"])
                    stats["deleted"] += 1
                else:
                    stats["errors"] += 1
            except Exception as e:
                logger.error(f"Error deleting contact for profile {profile.pk}: {e}")
                stats["errors"] += 1

        return stats
