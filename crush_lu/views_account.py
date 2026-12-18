from django.shortcuts import render, redirect
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.urls import reverse
from urllib.parse import urlencode
from django.utils.http import url_has_allowed_host_and_scheme
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, HttpResponsePermanentRedirect, JsonResponse
from django.views.decorators.http import require_GET, require_http_methods
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters
from django.conf import settings
from django.core.cache import cache
import logging
import uuid
import json
import base64
import hashlib
import hmac

from powerup_identity import services as identity

from .models import (
    CrushProfile,
    ProfileSubmission,
    EventRegistration,
    EventConnection,
    ConnectionMessage,
    CoachSession,
    EmailPreference,
)
from .forms import CrushSignupForm
from .decorators import crush_login_required, ratelimit
from .rate_limit_utils import add_rate_limited_error, humanize_wait_seconds
from .services import event_intent
from .referrals import (
    capture_referral,
    capture_referral_from_request,
)

# LuxID connect-URL resolution lives in crush_lu.luxid so the Crush Connect
# teaser can share it. Re-exported here under the original private name for the
# account drill-down (views.py).
from crush_lu.luxid import luxid_connect_url as _luxid_connect_url  # noqa: F401

logger = logging.getLogger(__name__)


def oauth_complete(request):
    """
    PWA OAuth completion handler.

    When OAuth (Facebook, etc.) completes on Android, it typically opens in the
    system browser instead of returning to the PWA. This view provides:

    1. A landing page that confirms login success
    2. An automatic redirect attempt back to the PWA
    3. A manual "Open in Crush.lu App" button as fallback

    The page uses multiple strategies to return to the PWA:
    - Android Intent URL scheme
    - window.open with target _self
    - Meta refresh as fallback
    """
    if not request.user.is_authenticated:
        # Not logged in - redirect to login
        return redirect("crush_lu:login")

    # Get the intended destination from session, or default to dashboard
    final_destination = request.session.pop("oauth_final_destination", "/dashboard/")

    # Route users who haven't finished onboarding through the smart-resume
    # entry, which lands them on the correct step (welcome / phone / coach
    # intro / build profile / …) based on CrushProfile state.
    try:
        profile = request.user.crushprofile
        from . import onboarding

        # Steps 1-4 (welcome → build profile) resume in the onboarding flow;
        # once the profile is submitted (step 5, pending/verified) land on the
        # dashboard, where the get-verified card guides them.
        if onboarding.get_current_step(profile) < 5:
            final_destination = "/onboarding/"
    except CrushProfile.DoesNotExist:
        final_destination = "/onboarding/"

    context = {
        "final_destination": final_destination,
        "user": request.user,
    }
    return render(request, "crush_lu/oauth_complete.html", context)


# SEC-03: @csrf_exempt is intentional here. Authentication is provided by
# Facebook's signed_request (HMAC-SHA256 with app_secret, verified below via
# parse_facebook_signed_request). Facebook cannot fetch and return our CSRF
# token, so standard Django CSRF protection is not applicable — the signed
# request IS the CSRF-equivalent authenticity proof. Do not remove.
@csrf_exempt
@require_http_methods(["POST"])
def facebook_data_deletion_callback(request):
    """
    Facebook Data Deletion Callback URL.

    Facebook sends a signed request when a user requests to delete their data.
    This endpoint:
    1. Verifies the signed request using app secret
    2. Finds and deletes/anonymizes the user's data
    3. Returns a JSON response with confirmation URL and code

    Facebook docs: https://developers.facebook.com/docs/development/create-an-app/app-dashboard/data-deletion-callback
    """
    try:
        signed_request = request.POST.get("signed_request")
        if not signed_request:
            logger.error("Facebook data deletion: No signed_request provided")
            return JsonResponse({"error": "No signed_request"}, status=400)

        # Parse and verify the signed request
        data = parse_facebook_signed_request(signed_request)
        if not data:
            logger.error("Facebook data deletion: Invalid signed_request")
            return JsonResponse({"error": "Invalid signed_request"}, status=400)

        facebook_user_id = data.get("user_id")
        if not facebook_user_id:
            logger.error("Facebook data deletion: No user_id in signed_request")
            return JsonResponse({"error": "No user_id"}, status=400)

        # Find the user by their Facebook social account
        from allauth.socialaccount.models import SocialAccount

        try:
            social_account = SocialAccount.objects.get(
                provider="facebook", uid=facebook_user_id
            )
            user = social_account.user

            # Generate a unique confirmation code
            confirmation_code = str(uuid.uuid4())

            # Log the deletion request
            logger.info(
                f"Facebook data deletion request for user {user.id} (FB ID: {facebook_user_id})"
            )

            # Delete/anonymize user data
            delete_full_account(user)

            # Build the status URL where user can check deletion status
            status_url = request.build_absolute_uri(
                f"/data-deletion/status/?code={confirmation_code}"
            )

            # Return the required JSON response
            return JsonResponse(
                {"url": status_url, "confirmation_code": confirmation_code}
            )

        except SocialAccount.DoesNotExist:
            # User not found - still return success (data already doesn't exist)
            logger.warning(
                f"Facebook data deletion: No user found for FB ID {facebook_user_id}"
            )
            confirmation_code = str(uuid.uuid4())
            status_url = request.build_absolute_uri(
                f"/data-deletion/status/?code={confirmation_code}"
            )
            return JsonResponse(
                {"url": status_url, "confirmation_code": confirmation_code}
            )

    except Exception as e:
        logger.exception(f"Facebook data deletion error: {str(e)}")
        return JsonResponse({"error": "Server error"}, status=500)


def parse_facebook_signed_request(signed_request):
    """
    Parse and verify a Facebook signed request.

    Args:
        signed_request: The signed_request string from Facebook

    Returns:
        dict: The decoded payload if valid, None otherwise
    """
    try:
        # Get app secret from settings
        from allauth.socialaccount.models import SocialApp

        try:
            facebook_app = SocialApp.objects.get(provider="facebook")
            app_secret = facebook_app.secret
        except SocialApp.DoesNotExist:
            logger.error("Facebook app not configured in SocialApp")
            return None

        # Split the signed request
        parts = signed_request.split(".")
        if len(parts) != 2:
            return None

        encoded_sig, payload = parts

        # Decode the signature
        # Facebook uses URL-safe base64, add padding if needed
        encoded_sig += "=" * (4 - len(encoded_sig) % 4)
        sig = base64.urlsafe_b64decode(encoded_sig)

        # Decode the payload
        payload += "=" * (4 - len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))

        # Verify the signature
        expected_sig = hmac.new(
            app_secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
        ).digest()

        if not hmac.compare_digest(sig, expected_sig):
            logger.error("Facebook signed request signature mismatch")
            return None

        return data

    except Exception as e:
        logger.exception(f"Error parsing Facebook signed request: {str(e)}")
        return None


def _mark_deletion_in_progress(user):
    """Revoke consent and set the retryable ``deletion_in_progress`` tombstone.

    Idempotent. Full-account deletion calls it FIRST, before the erased phone
    number is recorded, so the ErasedPhoneNumber live-owner exemption never
    mistakes the member being erased for a legitimate current owner.
    """
    from crush_lu.models.profiles import UserDataConsent

    with transaction.atomic():
        consent, _created = UserDataConsent.objects.select_for_update().get_or_create(
            user=user
        )
        consent.crushlu_consent_given = False
        consent.crushlu_consent_date = None
        consent.crushlu_banned = True
        consent.crushlu_ban_date = timezone.now()
        consent.crushlu_ban_reason = "deletion_in_progress"
        consent.save(
            update_fields=[
                "crushlu_consent_given",
                "crushlu_consent_date",
                "crushlu_banned",
                "crushlu_ban_date",
                "crushlu_ban_reason",
            ]
        )


def _retire_event_checkouts_before_profile_deletion(user):
    """Close every event checkout before its registration can be erased.

    The deletion-in-progress ban is committed first. New member- or
    staff-opened event checkouts then fail their locked eligibility check,
    while an already-running creator is serialized through its event row and
    leaves either a durable claim or PaymentTransaction for this sweep to see.
    Provider I/O runs between short database phases; ambiguous deactivation
    aborts deletion rather than orphaning a possible late card capture.
    """

    from crush_lu.models.payments import (
        EventCheckoutCreationClaim,
        PaymentTransaction,
    )
    from crush_lu.models import MeetupEvent
    from crush_lu.services.sumup import SumUpClient

    _mark_deletion_in_progress(user)

    registration_rows = list(
        EventRegistration.objects.filter(user=user)
        .order_by("pk")
        .values_list("pk", "event_id")
    )
    registration_ids = [
        registration_id for registration_id, _event_id in registration_rows
    ]
    event_ids = sorted({event_id for _registration_id, event_id in registration_rows})

    # Pre-PR production rows may already have lost their registration through
    # an ordinary cascade. PENDING event checkouts intentionally have no event
    # attribution yet, so ownership is the only remaining way to find them.
    # Include those legacy orphans in the same provider-retirement proof rather
    # than letting profile erasure strand a still-payable widget.
    payment_scope = Q(event_registration_id__in=registration_ids) | Q(
        user_id=user.pk,
        status=PaymentTransaction.Status.PENDING,
    )

    with transaction.atomic():
        payments = list(
            PaymentTransaction.objects.select_for_update(of=("self",))
            .filter(
                payment_scope,
                purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
            )
            .order_by("pk")
        )
        event_ids = sorted(
            {
                *event_ids,
                *(payment.event_id for payment in payments if payment.event_id),
            }
        )
        list(
            MeetupEvent.objects.select_for_update()
            .filter(pk__in=event_ids)
            .order_by("pk")
        )
        list(
            EventRegistration.objects.select_for_update()
            .filter(event_id__in=event_ids)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        claims = list(
            EventCheckoutCreationClaim.objects.select_for_update()
            .filter(
                Q(registration_id__in=registration_ids)
                | Q(registration_id_snapshot__in=registration_ids)
            )
            .order_by("pk")
        )
        payment_snapshot = {
            payment.pk: (
                payment.status,
                payment.provider,
                payment.sumup_checkout_id,
                payment.event_registration_id,
                payment.user_id,
                payment.event_id,
                str(payment.transaction_reference),
            )
            for payment in payments
        }
        claim_snapshot = {
            claim.pk: (
                claim.token,
                claim.provider_checkout_id,
                claim.state,
                claim.transaction_reference,
                claim.registration_id,
                claim.registration_id_snapshot,
                claim.event_id_snapshot,
            )
            for claim in claims
        }
        if any(
            not claim.provider_checkout_id
            and claim.state != EventCheckoutCreationClaim.State.RETIRED
            for claim in claims
        ):
            raise RuntimeError(
                "Account deletion paused because an event checkout is still "
                "being created and its provider outcome is not yet known. "
                "Retry after payment reconciliation."
            )
        if any(
            claim.state == EventCheckoutCreationClaim.State.RETIRING for claim in claims
        ):
            raise RuntimeError(
                "Account deletion paused because an event checkout is already "
                "being retired. Retry after payment reconciliation."
            )
        checkout_ids = {
            checkout_id
            for checkout_id in (
                *(
                    payment.sumup_checkout_id
                    for payment in payments
                    if payment.status == PaymentTransaction.Status.PENDING
                    if payment.provider == PaymentTransaction.Provider.SUMUP
                ),
                *(
                    claim.provider_checkout_id
                    for claim in claims
                    if claim.state == EventCheckoutCreationClaim.State.ACTIVE
                ),
            )
            if checkout_id
        }
        pending_mollie = [
            payment
            for payment in payments
            if payment.provider == PaymentTransaction.Provider.MOLLIE
            and payment.status == PaymentTransaction.Status.PENDING
        ]
        if any(not payment.mollie_payment_id for payment in pending_mollie):
            raise RuntimeError(
                "Account deletion paused because a Mollie event checkout is "
                "still being created. Retry after payment reconciliation."
            )
        mollie_ids = sorted(payment.mollie_payment_id for payment in pending_mollie)

    if mollie_ids:
        from crush_lu.services.mollie import MollieClient, MollieError

        try:
            mollie_client = MollieClient()
        except MollieError as exc:
            raise RuntimeError(
                "Account deletion paused because Mollie cannot be reached to "
                "close an event checkout. Retry after payment reconciliation."
            ) from exc
        if not all(mollie_client.ensure_not_payable(pid) for pid in mollie_ids):
            raise RuntimeError(
                "Account deletion paused because a Mollie event checkout could "
                "not be safely closed (it may already be paid). Retry after "
                "payment reconciliation."
            )

    client = SumUpClient()
    deactivated = {
        checkout_id: client.ensure_checkout_not_payable(checkout_id)
        for checkout_id in sorted(checkout_ids)
    }
    failed_ids = [
        checkout_id for checkout_id, accepted in deactivated.items() if not accepted
    ]
    if failed_ids:
        raise RuntimeError(
            "Account deletion paused because an event card checkout could not "
            "be safely deactivated. Retry after payment reconciliation."
        )

    with transaction.atomic():
        current_payments = list(
            PaymentTransaction.objects.select_for_update(of=("self",))
            .filter(
                payment_scope,
                purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
            )
            .order_by("pk")
        )
        list(
            MeetupEvent.objects.select_for_update()
            .filter(pk__in=event_ids)
            .order_by("pk")
        )
        list(
            EventRegistration.objects.select_for_update()
            .filter(event_id__in=event_ids)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        current_claims = list(
            EventCheckoutCreationClaim.objects.select_for_update()
            .filter(
                Q(registration_id__in=registration_ids)
                | Q(registration_id_snapshot__in=registration_ids)
            )
            .order_by("pk")
        )

        current_payment_snapshot = {
            payment.pk: (
                payment.status,
                payment.provider,
                payment.sumup_checkout_id,
                payment.event_registration_id,
                payment.user_id,
                payment.event_id,
                str(payment.transaction_reference),
            )
            for payment in current_payments
        }
        current_claim_snapshot = {
            claim.pk: (
                claim.token,
                claim.provider_checkout_id,
                claim.state,
                claim.transaction_reference,
                claim.registration_id,
                claim.registration_id_snapshot,
                claim.event_id_snapshot,
            )
            for claim in current_claims
        }
        if (
            current_payment_snapshot != payment_snapshot
            or current_claim_snapshot != claim_snapshot
        ):
            raise RuntimeError(
                "Account deletion paused because event payment state changed "
                "during checkout retirement. Retry after reconciliation."
            )

        for payment in current_payments:
            if payment.status != PaymentTransaction.Status.PENDING:
                continue
            payment.status = PaymentTransaction.Status.CANCELLED
            payment.failure_reason = (
                "Checkout retired before Crush.lu profile deletion; the card "
                "checkout was deactivated before registration erasure."
            )
            payment.save(update_fields=["status", "failure_reason", "updated_at"])
        for claim in current_claims:
            # Keep a durable tombstone for any creator that was already past
            # provider I/O and waiting on our event lock.  It must learn that
            # this exact remote checkout was proven closed, rather than
            # publishing a new PENDING row after the retirement sweep.
            claim.state = EventCheckoutCreationClaim.State.RETIRED
            claim.claimed_at = timezone.now()
            claim.save(update_fields=["state", "claimed_at"])


# Account erasure registry (#1183, GDPR Art. 17).
#
# The User row survives account deletion (it is anonymised, not deleted), so
# every ``on_delete=CASCADE`` foreign key pointing at User never fires. These
# are the User-keyed crush_lu models that hold personal content or device /
# contact identifiers; each entry is purged explicitly. ORDER MATTERS: parents
# a PROTECT/CASCADE chain hangs off go after their children where it applies
# (chat messages and chats before the weekly requests that own them).
# A tuple lists every field whose value may be the erased user.
ACCOUNT_ERASURE_PURGE = (
    # Crush Connect weekly cycle: chat text, requests, cards, answers.
    ("ConnectChatMessage", ("sender",)),
    ("ConnectCoffeeDate", ("proposer",)),
    ("ConnectTemporaryChat", ("participant_1", "participant_2")),
    ("ConnectWeeklyRequest", ("requester", "recipient")),
    ("ConnectCycleCard", ("target_user",)),
    ("ConnectCycleFeedback", ("user",)),
    ("ConnectWeekSession", ("user",)),
    ("ConnectCoachPick", ("member", "candidate")),
    ("CoachPresentation", ("member",)),
    ("CoachChangeRequest", ("user",)),
    ("ConnectPairExclusion", ("user_a", "user_b")),
    ("CrushConnectMembership", ("user",)),
    ("CrushConnectWaitlist", ("user",)),
    ("MatchScore", ("user_a", "user_b")),
    # Free text and event interaction authored by the member.
    ("CrushSpark", ("sender",)),
    ("JourneyGift", ("sender",)),
    ("EventFeedback", ("user",)),
    ("EventPollSuggestion", ("user",)),
    ("EventPollVote", ("user",)),
    ("EventActivityVote", ("user",)),
    ("PresentationRating", ("presenter", "rater")),
    ("PresentationQueue", ("user",)),
    ("IndividualScore", ("user",)),
    ("EventLobbyParticipation", ("user",)),
    ("JourneyProgress", ("user",)),
    ("AdventProgress", ("user",)),
    ("QRCodeToken", ("user",)),
    # Coach playground links (test.crush.lu only): the coach's crush.lu link
    # and the practice members they own. Without the link nobody can switch
    # into a practice member again.
    ("PlaygroundAccount", ("user", "owner")),
    ("PlaygroundMail", ("recipient",)),
    # Blocks (both directions) and "we met" records shared with another
    # member: decided 2026-10-15, they go with the account. Encounters that
    # carry a removal request are kept (moderation record; see the purge loop).
    ("UserBlock", ("blocker", "blocked")),
    ("EventMeetSignal", ("sender", "recipient")),
    # Post-event swipes (2026-11-20): private per-member decisions, same
    # treatment as lobby signals — they go with the account.
    ("EventSwipe", ("swiper", "target")),
    ("SwipeCampaignMessage", ("user",)),
    ("PastEventDeckOptOut", ("user",)),
    ("EventMeetingConfirmation", ("confirmer", "other_user")),
    ("ConfirmedEncounter", ("user_low", "user_high")),
    # Devices, push endpoints, phone numbers and activity tracking.
    ("PushSubscription", ("user",)),
    ("PWADeviceInstallation", ("user",)),
    ("IOSAppDevice", ("user",)),
    ("IOSNativeAuthCode", ("user",)),
    ("AndroidAppDevice", ("user",)),
    ("WalletPassProxy", ("user",)),
    ("Notification", ("user",)),
    ("PhoneOTP", ("user",)),
    ("ProfileReminder", ("user",)),
    ("UserActivity", ("user",)),
    ("DailyUserActivity", ("user",)),
    ("EmailPreference", ("user",)),
    # Quiz seating / roles are per-member participation data (#1183).
    ("QuizTableMembership", ("user",)),
    ("QuizRotationSchedule", ("user",)),
    # Single Parents Night table answers: free text the member typed for
    # their table, so it goes with the account like the other quiz rows.
    ("TableAnswer", ("submitted_by",)),
)

# Many-to-many relations to User. The User row survives, so their through rows
# are never cascaded: the member is removed from each explicitly.
# (QuizTable.members goes through QuizTableMembership, purged above.)
ACCOUNT_ERASURE_M2M_CRUSH = (("crush_lu", "MeetupEvent", "invited_users"),)
ACCOUNT_ERASURE_M2M_OTHER_APPS = (("hub", "HubResource", "audience"),)
ACCOUNT_ERASURE_M2M_VIA_PURGED_THROUGH = (("crush_lu", "QuizTable", "members"),)

# Scalar (non-FK) integer/char columns holding a user pk. They never cascade;
# the full-account path deletes the matching rows (session/OAuth bookkeeping
# with IP, user agent and serialised state).
ACCOUNT_ERASURE_SCALAR_USER_IDS = (("crush_lu", "OAuthState", "auth_user_id"),)

# Identifying payload blanked on the rows whose user link is severed below.
ACCOUNT_ERASURE_ANONYMIZE_BLANK = {
    "EventInvitation": (
        "guest_email",
        "guest_first_name",
        "guest_last_name",
        "approval_notes",
        "coach_notes",
    ),
    # first_name/last_name are tombstoned separately (unique constraint).
    "SpecialUserExperience": (
        "custom_welcome_title",
        "custom_welcome_title_en",
        "custom_welcome_title_de",
        "custom_welcome_title_fr",
        "custom_welcome_message",
        "custom_welcome_message_en",
        "custom_welcome_message_de",
        "custom_welcome_message_fr",
        "custom_landing_url",
    ),
    "JourneyGift": (
        "recipient_name",
        "recipient_email",
        "claim_error_message",
        "location_first_met",
    ),
    "CacheChallengeAttempt": ("last_answer",),
    # Sender's description of the recipient and the coach's notes about them.
    # The sender's own message text stays (clearly sender-authored).
    "CrushSpark": ("sender_description", "coach_notes"),
}

# Export completeness registries (GDPR Art. 15/20). Every concrete or
# many-to-many field of these models is either exported under the same key
# (ACCOUNT_EXPORT_KEY_ALIASES lists the renamed ones) or listed here with the
# reason it is not. test_gdpr_data_export fails when a new field is in neither.
ACCOUNT_EXPORT_KEY_ALIASES = {"interests_new": "interests_selected"}
ACCOUNT_EXPORT_PROFILE_EXCLUDED = {
    "id": "internal key",
    "user": "the account block already exports the account",
    "welcome_seen_at": "UI onboarding flag, not member data",
    "coach_intro_seen_at": "UI onboarding flag, not member data",
    "last_draft_saved": "draft bookkeeping",
    "draft_expires_at": "draft bookkeeping",
    "phone_verification_uid": "verification credential",
    "photo_1": "binary media; photos_uploaded reports the count",
    "photo_2": "binary media; photos_uploaded reports the count",
    "photo_3": "binary media; photos_uploaded reports the count",
    "photo_verification_key": "internal storage key",
    "photo_review_key": "internal storage key",
    "photo_reviewed_by": "staff identity",
    "photo_review_notes": "staff-written moderation note",
    "apple_pass_serial": "wallet pass identifier",
    "apple_auth_token": "wallet credential",
    "google_wallet_object_id": "wallet pass identifier",
    "outlook_contact_id": "staff CRM sync identifier",
    "outlook_photo_key": "staff CRM sync storage key",
}
ACCOUNT_EXPORT_CONSENT_EXCLUDED = {
    "id": "internal key",
    "user": "the account block already exports the account",
    "updated_at": "audit timestamp",
}
ACCOUNT_EXPORT_EMAIL_PREF_EXCLUDED = {
    "id": "internal key",
    "user": "the account block already exports the account",
    "unsubscribe_token": "bearer credential for the one-click unsubscribe link",
    "created_at": "audit timestamp",
    "updated_at": "audit timestamp",
}
ACCOUNT_EXPORT_COACH_EXCLUDED = {
    "id": "internal key",
    "user": "the account block already exports the account",
    "photo": "binary media; has_photo reports presence",
}
ACCOUNT_EXPORT_CONNECT_MEMBERSHIP_EXCLUDED = {
    "id": "internal key",
    "user": "the account block already exports the account",
    "excluded_by_coach": "moderation decision (safety tool, not disclosed)",
    "excluded_at": "moderation decision (safety tool, not disclosed)",
    "excluded_by": "staff identity",
    "exclusion_reason": "staff-written moderation note",
}
# Connect real-person check (spec 2026-10-24). The export shows the member
# their own part of it: the passed check (medium, date), their own declines, an
# open check (claim date) and the current badge. Everything a coach or staff
# member wrote or decided stays out, as does every storage key.
# test_real_person_check_gdpr fails when a field or status is in neither the
# export nor here.
ACCOUNT_EXPORT_REAL_PERSON_CHECK_EXCLUDED = {
    "check_fields": {
        "id": "internal key",
        "profile": "the account block already exports the account",
        "coach": "staff identity",
        "status": "expressed by the list a check appears in; see statuses",
        "lease_expires_at": "coach claim bookkeeping",
        "photo_key": "internal storage key",
        "checklist": "staff-written assessment",
        "notes": "staff-written note",
        "revoked_at": "staff moderation decision",
        "revoked_by": "staff identity",
        "revoke_reason": "staff-written moderation note",
        "purpose": "internal workflow routing; participation is exported by outcome",
        "admission_policy_version": "internal access-policy version",
        "admission_profile_approved_at": "internal validity snapshot",
        "admission_granted_at": "internal entitlement decision; passed call date is exported",
        "admission_invalidated_at": "internal validity/moderation decision",
        "requested_at": "request queue bookkeeping",
        "contact_requested_at": "when staff asked for contact details; bookkeeping",
        "contact_notice": "delivery bookkeeping of that request",
    },
    "badge_fields": {
        "profile": "the account block already exports the account",
        "source_check": "internal link to the staff-side check",
        "photo_key": "internal storage key",
        "profile_approved_at": "internal validity snapshot",
    },
    # Check statuses that are not exported as a list, and why.
    "statuses": {
        "released": "a claim a coach gave back or let lapse; no outcome",
        "unreachable": "a coach could not reach the member; staff bookkeeping",
        "suspected_fake": "staff safety assessment (not disclosed)",
        "revoked": "staff moderation decision (not disclosed)",
    },
}

# Erasure of the consent row. The FULL-account path sanitises the
# identity-layer fields; the Crush-specific ones are revoked on both paths.
# Retained fields and the reason (test-checked: every field is in one list).
ACCOUNT_ERASURE_CONSENT_SANITIZED = (
    "powerup_consent_given",
    "powerup_consent_date",
    "powerup_consent_ip",
    "crushlu_consent_given",
    "crushlu_consent_date",
    "crushlu_consent_ip",
    "marketing_consent",
    "marketing_consent_date",
)
ACCOUNT_ERASURE_CONSENT_RETAINED = {
    "id": "internal key",
    "user": "link to the anonymised account",
    "powerup_terms_version": "version string, not personal data",
    "crushlu_terms_version": "version string, not personal data",
    "crushlu_banned": "blocks profile re-creation; the minimal audit record",
    "crushlu_ban_date": "audit: when the ban/revocation happened",
    "crushlu_ban_reason": "audit: why (user_deletion, or the team's ban)",
    "created_at": "audit timestamp",
    "updated_at": "audit timestamp",
}
# CrushCoach erasure: fields reset to defaults/blank vs kept for the
# protected relationships (reviews, premium memberships, removal requests).
ACCOUNT_ERASURE_COACH_RESET = (
    "bio",
    "bio_en",
    "bio_de",
    "bio_fr",
    "specializations",
    "specializations_en",
    "specializations_de",
    "specializations_fr",
    "spoken_languages",
    "phone_number",
    # Unmapping the number sends its chats back to the shared admin inbox.
    "whatsapp_phone_number_id",
    "photo",
    "availability_windows",
    "is_active",
    "accepting_premium",
    "working_mode",
    "is_away",
    "away_until",
)
ACCOUNT_ERASURE_COACH_RETAINED = {
    "id": "internal key (referenced by protected relations)",
    "user": "link to the anonymised account",
    "max_active_reviews": "capacity setting, not personal data",
    "max_premium_members": "capacity setting, not personal data",
    "hybrid_features_enabled": "feature flag, not personal data",
    "created_at": "audit timestamp",
}

# Nullable (SET_NULL) links to the member. Account deletion anonymises the User
# instead of deleting it, so SET_NULL never fires either: sever the link in
# place (keeping the row for counts/audit) instead. (model, field) pairs.
ACCOUNT_ERASURE_ANONYMIZE = (
    ("CampaignClick", "user"),
    ("CrushSpark", "recipient"),
    ("JourneyGift", "claimed_by"),
    ("ReferralAttribution", "referred_user"),
    ("SpecialUserExperience", "linked_user"),
    ("EventInvitation", "created_user"),
    ("CacheChallengeAttempt", "answered_by"),
    ("ConnectWeekSession", "compatibility_highlight_user"),
)

# Other apps: personal data on the User that only the FULL account deletion
# removes (Crush.lu-profile-only deletion stays scoped to crush_lu).
ACCOUNT_ERASURE_PURGE_OTHER_APPS = (
    # Photo.post_delete schedules private blob cleanup after commit.
    ("maxlooking", "Photo", ("owner",)),
    ("maxlooking", "MaxLookingConsent", ("user",)),
    ("hub", "HubTimelineEvent", ("user",)),
    ("hub", "HubRequest", ("user",)),
    ("hub", "HubProfile", ("user",)),
    ("hub", "EventCoachAvailability", ("user",)),
    ("power_up", "UserPixelStats", ("user",)),
    ("power_up", "UserPixelCooldown", ("user",)),
)
# Tables left in the shared database by apps whose code moved to the
# power-up-platform repo (Oracle server). Django no longer knows these models,
# so nothing cascades or exports them: they are handled by raw SQL, and only
# while the table still exists. Remove an entry once its table is dropped.
# Each entry: (app key in the export, table, user column,
#              ((child table, column pointing at the parent's id), ...)).
ACCOUNT_LEGACY_USER_TABLES = (
    (
        "delegations",
        "delegations_delegationprofile",
        "user_id",
        (("delegations_accesslog", "profile_id"),),
    ),
    (
        "entreprinder",
        "entreprinder_entrepreneurprofile",
        "user_id",
        (("entreprinder_entrepreneurprofile_skills", "entrepreneurprofile_id"),),
    ),
)
ACCOUNT_ERASURE_ANONYMIZE_OTHER_APPS = (
    ("maxlooking", "Photo", "reviewed_by"),
    ("power_up", "Pixel", "placed_by"),
    ("power_up", "PixelHistory", "placed_by"),
)
# Deliberately NOT handled for other apps (listed in the PR for a decision):
# hub.SocialPost, hub.WhatsAppMessage (staff-authored business records),
# token_blacklist.OutstandingToken (deleting it would un-blacklist refresh
# tokens; the anonymised user is inactive), and staff-actor SET_NULL links
# (arborist.*, onboarding.*, hub.PartnerOnboardingStep.done_by).
# hub.Location.claimed_by is released instead (_release_venue_claims): the
# user row is anonymised, not deleted, so SET_NULL never fires and a departed
# coach's claim and account_manager name would otherwise stay on the venue,
# blocking other coaches with a 409 (decided 2026-11-21, #1364).

# User-keyed crush_lu models deliberately KEPT after account deletion, and why.
# ``test_account_deletion`` fails when a new User FK model is in neither list,
# so a new table cannot silently outlive an erasure request.
ACCOUNT_ERASURE_RETAINED = {
    # Money owed / paid: legal retention and the member's refund rights.
    "PaymentTransaction": "financial record",
    "CrushCredit": "refund rights; voided or kept by delete_crushlu_profile_only",
    "PremiumMembership": "financial record",
    "PremiumPaymentRecoveryCase": "financial record",
    # A sale; its wall name is cleared by _erase_crushlu_profile.
    "FounderContribution": "financial record, wall name cleared",
    # Merge alias: what ties a merged duplicate's retained history (and the
    # payments it bought) to the keeper. Holds no data of its own beyond the
    # two accounts, the time and the staff actor.
    "AccountMerge": "merge record linking a deactivated duplicate to its keeper",
    # Consent / ban record that stops the account being re-created.
    "UserDataConsent": "ban + consent audit record",
    # Safety records, decided 2026-10-15: reports by or about the member are
    # kept for safety and legal claims. After full-account deletion they point
    # only at the anonymised, inactive account; profile-only deletion leaves
    # the login account itself in place.
    "UserReport": "safety record (decided 2026-10-15)",
    "ConnectReport": "safety record (decided 2026-10-15)",
    # Moderation record; the encounter it is about is kept with it.
    "ConfirmedEncounterRemovalRequest": "PROTECT; moderation record",
    # Send logs are kept for aggregate audit but anonymised in place by
    # _anonymize_send_logs (email snapshot, error text, WhatsApp phone/params).
    "NewsletterRecipient": "send log, anonymised in place",
    "CampaignRecipient": "send log, anonymised in place",
    # Staff-actor references (the member is the staff user, not data subject).
    "CallAttempt": "staff actor reference",
    # revoked_by names the superuser who revoked a pass (staff actor). The
    # member's own checks and badge go with the profile (CASCADE).
    "ConnectRealPersonCheck": "staff actor reference (revoked_by)",
    "MeetupEvent": "staff actor reference",
    "CuratedEventGroup": "staff actor reference",
    "CuratedEventGroupMembership": "staff actor reference",
    "Newsletter": "staff actor reference",
    "Campaign": "staff actor reference",
    "CustomSmsBatch": "staff actor reference",
    # Handled by the profile/registration deletion in delete_crushlu_profile_only.
    "CrushProfile": "deleted explicitly",
    "CoachSession": "deleted explicitly",
    "EventRegistration": "deleted explicitly",
    "EventConnection": "deleted explicitly",
    "ConnectionMessage": "deleted explicitly",
    # Staff accounts and staff-owned objects (not member data).
    "CrushCoach": "anonymised in place by _anonymize_coach_record",
    "QuizEvent": "staff-created",
    "CacheHunt": "staff-created",
}


def _delete_files_of_cascade(queryset):
    """Delete the stored files of every object a delete of ``queryset`` removes."""
    from django.db.models.deletion import Collector

    collector = Collector(using=queryset.db)
    collector.collect(list(queryset))
    for fast in collector.fast_deletes:
        _delete_stored_files(fast)
    for model, instances in collector.data.items():
        _delete_stored_files(model.objects.filter(pk__in=[o.pk for o in instances]))


def _erase_special_experience_journeys(experiences):
    """Delete the personalised journey/advent graph of severed experiences.

    These are bespoke gifts written for the erased person (journey names,
    chapter text, final message, advent title/teasers, reward photos/audio/
    video, advent background). Files go first, then the rows (cascade).
    Not covered (deferred): journeys referenced only through JourneyGift.
    """
    from django.apps import apps

    journeys = apps.get_model("crush_lu", "JourneyConfiguration").objects.filter(
        special_experience__in=list(experiences)
    )
    if journeys.exists():
        _delete_files_of_cascade(journeys)
        journeys.delete()


def _erase_oauth_state(user):
    from django.apps import apps

    for app_label, model_name, field in ACCOUNT_ERASURE_SCALAR_USER_IDS:
        apps.get_model(app_label, model_name).objects.filter(
            **{field: user.pk}
        ).delete()


def _collect_user_email_addresses(user):
    """Lower-cased addresses the member has VERIFIED as theirs.

    allauth lets anyone add an arbitrary secondary address that is never
    verified, so unverified rows (and a never-verified ``user.email``) must
    not key erasure of records that belong to somebody else's mailbox.
    """
    from allauth.account.models import EmailAddress

    return {
        a.strip().lower()
        for a in EmailAddress.objects.filter(user=user, verified=True).values_list(
            "email", flat=True
        )
        if a
    }


def _anonymize_pending_recipient_records(addresses):
    """Blank pending invitations/gifts addressed to the member's verified email.

    An unaccepted ``EventInvitation`` and an unclaimed ``JourneyGift`` have no
    user FK yet (``created_user`` / ``claimed_by`` are set on acceptance), so
    the relation-based registry cannot find them; only the address can.
    """
    from django.db.models import FileField

    from crush_lu.models import EventInvitation, JourneyGift

    for address in {a.strip().lower() for a in addresses if a}:
        EventInvitation.objects.filter(
            guest_email__iexact=address, created_user__isnull=True
        ).update(
            **{name: "" for name in ACCOUNT_ERASURE_ANONYMIZE_BLANK["EventInvitation"]}
        )
        gifts = JourneyGift.objects.filter(
            recipient_email__iexact=address, claimed_by__isnull=True
        )
        # Read before blanking: the update removes the rows from the filter.
        created = list(gifts.values_list("pk", "created_at"))
        # Personalised media first, while the address still finds the rows.
        _delete_stored_files(gifts)
        gifts.update(
            **{
                **{
                    f.name: ""
                    for f in JourneyGift._meta.concrete_fields
                    if isinstance(f, FileField)
                },
                **{name: "" for name in ACCOUNT_ERASURE_ANONYMIZE_BLANK["JourneyGift"]},
            }
        )
        for pk, created_at in created:
            JourneyGift.objects.filter(pk=pk).update(date_first_met=created_at.date())


def _anonymize_email_delivery(addresses):
    """Strip personal text from delivery-health records for given addresses.

    Deliverability choice: the EmailSuppression row KEEPS its address (the
    lookup key) so a hard-bounced mailbox is not mailed again, e.g. if another
    account later uses it; only the free-text diagnostic is cleared. Bounce
    events keep classification and ids for dedupe but lose recipient, subject
    and diagnostic.
    """
    from crush_lu.models import EmailBounceEvent, EmailSuppression

    addresses = {a.strip().lower() for a in addresses if a}
    if not addresses:
        return
    EmailSuppression.objects.filter(email__in=addresses).update(diagnostic="")
    for address in addresses:
        EmailBounceEvent.objects.filter(recipient__iexact=address).update(
            recipient="", subject="", diagnostic=""
        )


def _remove_user_from_m2m(app_label, model_name, field_name, user):
    """Delete the through rows linking ``user`` through a M2M ``field_name``."""
    from django.apps import apps

    field = apps.get_model(app_label, model_name)._meta.get_field(field_name)
    field.remote_field.through.objects.filter(
        **{field.m2m_reverse_field_name(): user.pk}
    ).delete()


def _anonymize_coach_record(user):
    """Erase a coach's personal data while keeping operational integrity.

    The CrushCoach row is referenced by reviews, premium memberships and
    removal requests (some PROTECT), so it is anonymised in place: contact and
    bio blanked, photo deleted, deactivated. Push subscriptions (endpoints,
    keys, fingerprints) are deleted outright.
    """
    from django.apps import apps

    coach_model = apps.get_model("crush_lu", "CrushCoach")
    coaches = coach_model.objects.filter(user=user)
    if not coaches.exists():
        return
    _delete_stored_files(coaches)
    blank_text = {}
    for field in coach_model._meta.concrete_fields:
        if field.name.split("_")[0] in ("bio", "specializations") and (
            field.get_internal_type() in ("TextField", "CharField")
        ):
            blank_text[field.name] = ""
    resets = {
        name: coach_model._meta.get_field(name).get_default()
        for name in ("working_mode", "is_away", "away_until")
    }
    coaches.update(
        **blank_text,
        **resets,
        phone_number="",
        whatsapp_phone_number_id="",
        photo="",
        spoken_languages=[],
        availability_windows=[],
        is_active=False,
        accepting_premium=False,
    )
    apps.get_model("crush_lu", "CoachPushSubscription").objects.filter(
        coach__user=user
    ).delete()


# Denormalised JSON lists of user primary keys (no FK, so nothing cascades).
ACCOUNT_ERASURE_ID_LISTS = (("crush_lu", "CustomSmsBatch", "manual_user_ids"),)


def _remove_user_from_id_lists(user):
    """Drop the erased user's pk from retained JSON id-list columns."""
    from django.apps import apps

    for app_label, model_name, field in ACCOUNT_ERASURE_ID_LISTS:
        model = apps.get_model(app_label, model_name)
        for row in model.objects.exclude(**{field: []}).iterator():
            ids = getattr(row, field) or []
            kept = [value for value in ids if value != user.pk]
            if kept != ids:
                model.objects.filter(pk=row.pk).update(**{field: kept})


def _anonymize_send_logs(user, sever=False):
    """Strip identifiers from mail/WhatsApp send logs, keeping the audit rows.

    NewsletterRecipient snapshots the address; a WhatsApp CampaignRecipient
    points at a WhatsAppMessage holding the phone number and merged
    name/email template parameters. Counts and statuses are preserved.

    ``sever=True`` (profile-only deletion, where the shared User stays active
    with its real email and names) also deletes the member's recipient rows:
    their ``user`` FK would otherwise still identify them and expose their
    per-campaign delivery history. Full-account deletion keeps the rows, since
    the User they point at is anonymised.
    """
    from crush_lu.models import CampaignRecipient
    from crush_lu.newsletter_service import anonymize_newsletter_receipts
    from hub.models import WhatsAppMessage

    anonymize_newsletter_receipts(user)
    message_ids = list(
        CampaignRecipient.objects.filter(
            user=user, whatsapp_message__isnull=False
        ).values_list("whatsapp_message_id", flat=True)
    )
    if message_ids:
        WhatsAppMessage.objects.filter(pk__in=message_ids).update(
            recipient="", parameters={}, status_history=[]
        )
    CampaignRecipient.objects.filter(user=user).update(error_message="")
    if sever:
        from crush_lu.models import NewsletterRecipient

        NewsletterRecipient.objects.filter(user=user).delete()
        CampaignRecipient.objects.filter(user=user).delete()


class StorageErasureError(RuntimeError):
    """A stored personal file could not be deleted: erasure must not go on.

    Fail closed: the caller's transaction rolls back (or the tombstone stays
    ``deletion_in_progress``), so the database keeps the key that locates the
    file and the member can retry. Dropping the key after a failed delete would
    leave a personal file in storage that nothing can find again.
    """


def _delete_stored_files(queryset):
    """Delete every FileField/ImageField file of the rows in ``queryset``.

    QuerySet.delete() removes rows only, and delete_user_storage() sweeps just
    users/<id>/, so files stored elsewhere (e.g. journey_gifts/qr/<code>.png,
    gift and spark chapter media, wallet-proxy photos) would be orphaned.
    A file that is already missing is fine (storage.delete is idempotent); any
    other storage error raises StorageErasureError AFTER every file has been
    attempted, and BEFORE the caller removes or blanks the reference.
    """
    from django.db import models as dj_models

    file_fields = [
        f
        for f in queryset.model._meta.concrete_fields
        if isinstance(f, dj_models.FileField)
    ]
    if not file_fields:
        return 0
    deleted = 0
    failures = []
    for row in queryset.iterator():
        for field in file_fields:
            name = getattr(row, field.attname, None)
            if not name:
                continue
            try:
                field.storage.delete(str(name))
                deleted += 1
            except Exception as exc:  # noqa: BLE001 - re-raised below
                logger.error(
                    "Could not delete %s.%s file %r: %s",
                    queryset.model.__name__,
                    field.name,
                    name,
                    exc,
                )
                failures.append(f"{queryset.model.__name__}.{field.name}")
    if failures:
        raise StorageErasureError(
            "Could not delete stored files for: " + ", ".join(sorted(set(failures)))
        )
    return deleted


def _purge_user_keyed_personal_data(user, full_account=False):
    """Delete the User-keyed personal rows listed in ACCOUNT_ERASURE_PURGE."""
    from django.apps import apps

    summary = {}
    # Revoke consent and set the ban BEFORE anything is purged, in its own
    # short transaction, so an overlapping newsletter/campaign send sees the
    # revocation (has_current_consent) before EmailPreference disappears and
    # can_send_email() could re-create default-enabled preferences.
    with transaction.atomic():
        apps.get_model("crush_lu", "UserDataConsent").objects.filter(user=user).update(
            crushlu_consent_given=False,
            crushlu_consent_date=None,
            crushlu_consent_ip=None,
            crushlu_banned=True,
            crushlu_ban_date=timezone.now(),
            crushlu_ban_reason="deletion_in_progress",
        )
    with transaction.atomic():
        _anonymize_send_logs(user, sever=not full_account)
        for model_name, fields in ACCOUNT_ERASURE_PURGE:
            model = apps.get_model("crush_lu", model_name)
            condition = Q()
            for field in fields:
                condition |= Q(**{field: user})
            rows = model.objects.filter(condition)
            if model_name == "EmailPreference" and not full_account:
                # Profile-only deletion leaves an active account that can still
                # be mailed refund notices, so a master opt-out must outlive
                # it. Full-account deletion removes it with the account.
                rows = rows.exclude(unsubscribed_all=True)
            if model_name == "ConfirmedEncounter":
                # A removal request (open or decided) cascades from its
                # encounter, so deleting the encounter would delete the
                # moderation record too. Both stay; the rest go.
                rows = rows.exclude(
                    pk__in=apps.get_model(
                        "crush_lu", "ConfirmedEncounterRemovalRequest"
                    ).objects.values("encounter_id")
                )
            _delete_stored_files(rows)
            deleted, _ = rows.delete()
            if deleted:
                summary[model_name] = deleted
        # IP / user agent / landing page of the member's referral visit.
        apps.get_model("crush_lu", "ReferralAttribution").objects.filter(
            referred_user=user
        ).update(ip_address="", user_agent="", session_key="", landing_path="")
        for model_name, field in ACCOUNT_ERASURE_ANONYMIZE:
            model = apps.get_model("crush_lu", model_name)
            rows = model.objects.filter(**{field: user})
            if model_name == "JourneyGift":
                # Gifts the erased member CLAIMED (sent by someone else): the
                # gift row stays with its sender, but media tied to the
                # recipient's claim and the recipient-personal first-meeting
                # details go. The sender's own message text stays (clearly
                # sender-authored); judgment listed in the PR body.
                from django.db import models as dj_models

                _delete_stored_files(rows)
                rows.update(
                    **{
                        f.name: ""
                        for f in model._meta.concrete_fields
                        if isinstance(f, dj_models.FileField)
                    }
                )
                for row in rows:
                    model.objects.filter(pk=row.pk).update(
                        date_first_met=row.created_at.date()
                    )
            if model_name == "CrushSpark":
                # Sparks SENT TO the erased member: the row stays with its
                # sender, but the personalised chapter images/video/audio
                # made for the recipient are removed from storage and cleared.
                from django.db import models as dj_models

                _delete_stored_files(rows)
                rows.update(
                    **{
                        f.name: ""
                        for f in model._meta.concrete_fields
                        if isinstance(f, dj_models.FileField)
                    }
                )
            if model_name == "CacheChallengeAttempt":
                # The answer photo is the member's own upload.
                _delete_stored_files(rows)
                rows.update(photo="")
            if model_name == "SpecialUserExperience":
                _erase_special_experience_journeys(rows)
                # (first_name, last_name) is unique while unlinked, so each
                # erased row gets a distinct non-identifying tombstone.
                for row in rows:
                    model.objects.filter(pk=row.pk).update(
                        first_name="Erased", last_name=f"user-{row.pk}"
                    )
            blank = {
                name: "" for name in ACCOUNT_ERASURE_ANONYMIZE_BLANK.get(model_name, ())
            }
            rows.update(**blank, **{field: None})
        for app_label, model_name, field in ACCOUNT_ERASURE_M2M_CRUSH:
            _remove_user_from_m2m(app_label, model_name, field, user)
        _remove_user_from_id_lists(user)
    # Final sweep AFTER the consent revocation and purge committed: an
    # in-flight sender that wrote a receipt before it saw the revocation is
    # cleaned up here (write_receipt covers writers that start afterwards).
    _anonymize_send_logs(user, sever=not full_account)
    if summary:
        logger.info("Erased User-keyed personal data for user %s: %s", user.id, summary)
    return summary


def _finalize_deletion(user):
    """Write the lasting reason once every erasure stage has succeeded.

    Until then the reason is ``deletion_in_progress``, which lets a member
    whose deletion failed part-way retry through the deletion endpoints.

    "user_deletion" is the member's own doing and never a ban: they may come
    back by themselves (``account_rejoin``). An account the team had banned
    keeps a staff reason instead. Its fingerprint was recorded before the
    erasure began (``return_blocks.record_for_deletion``), and that record is
    what still says so here, also on a retry, long after
    ``deletion_in_progress`` replaced the original reason. Only the
    fingerprint of this very account counts: a coach whose phone number once
    belonged to a banned member was never banned, and has only left.

    Which staff reason depends on the login. An administrator's ban switches
    it off, and so does erasing the whole account. Where it still works, the
    ban came from a match (``returned_after_ban``) and the member deleted only
    their profile: they keep that reason, because it is the one that still
    lets them open the data page and delete the login account too.
    """
    from django.contrib.auth import get_user_model

    from crush_lu.models.profiles import UserDataConsent
    from crush_lu.services import return_blocks

    if not return_blocks.recorded_as_banned(user):
        reason = "user_deletion"
    elif get_user_model().objects.filter(pk=user.pk, is_active=True).exists():
        reason = return_blocks.RETURNED_AFTER_BAN
    else:
        reason = "admin_action"
    UserDataConsent.objects.filter(user=user).update(crushlu_ban_reason=reason)


def _accounts_to_erase(user):
    """``user``, then every account merged into it (``AccountMerge``).

    ``merge_accounts`` leaves Premium memberships, payments and the Connect,
    spark, gift, safety and lobby rows on the deactivated duplicate, and the
    merge is staff's assertion that both accounts are one person. So the kept
    account's erasure request covers each duplicate with the same rules, the
    way ``export_user_data`` includes them. Transitive, oldest merge first.
    Merges done before the AccountMerge record existed cannot be followed.
    """
    from crush_lu.models import AccountMerge

    return [
        user,
        *(merge.duplicate for merge in AccountMerge.merged_duplicates(user.pk)),
    ]


def _leave_crush(request):
    if identity.enabled():
        identity.leave_current_platform(request, identity.Platform.CRUSH)
    else:
        delete_crushlu_profile_only(request.user)


def delete_crushlu_profile_only(user, finalize=True, full_account=False):
    """
    Delete ONLY Crush.lu profile data, keeping PowerUp account intact.

    Deletes:
    - CrushProfile
    - Profile photos (Azure Blob)
    - Cached social login photos (users/<id>/social_cache/)
    - Event registrations
    - Connections and messages
    - Journey progress
    - Crush.lu consent flag

    KEEPS:
    - Django User record
    - EmailAddress records
    - SocialAccount/SocialToken records: the account survives and the member
      may keep signing in with that provider (login use only)
    - PowerUp consent flag

    Leaves the account shut out of Crush.lu ("user_deletion") until the
    member decides to come back: leaving never bans (``account_rejoin``). A
    member the team had banned or rejected keeps that decision through the
    deletion (``services.return_blocks``).

    Every account merged into ``user`` gets the same erasure (see
    ``_accounts_to_erase``). No account is finalized until all of them have
    succeeded, so a failure on a duplicate leaves the member's own ban at
    ``deletion_in_progress`` and the whole request retryable.
    """
    accounts = _accounts_to_erase(user)

    if not full_account:
        # First of all, while the ban reason and the profile's rejection can
        # still be read (delete_full_account does it for its own path).
        from crush_lu.services import return_blocks

        return_blocks.record_for_deletion(accounts)

    # First make every event checkout non-payable and retire provider state,
    # on every account. Nothing personal is erased until this succeeds: a late
    # SumUp capture must always retain its registration long enough to receive
    # a seat or the automatic full-value group remedy.
    for account in accounts:
        _retire_event_checkouts_before_profile_deletion(account)

    for account in accounts:
        _erase_crushlu_profile(account, full_account=full_account)

    if finalize:
        for account in accounts:
            _finalize_deletion(account)
    logger.info(f"Crush.lu profile deleted for user {user.id} (PowerUp account kept)")


def _erase_crushlu_profile(user, full_account=False):
    """One account's part of ``delete_crushlu_profile_only``.

    Its event checkouts must already be retired. Does not finalize.
    """
    from crush_lu.storage import delete_user_storage

    logger.info(f"Starting Crush.lu profile deletion for user {user.id}")

    # Fetch from the database instead of the reverse OneToOne cache.  A retry
    # can reuse the same in-memory User after an earlier attempt already
    # deleted the profile, leaving ``user.crushprofile`` cached and stale.
    profile = CrushProfile.objects.filter(user=user).first()

    # Delete profile photos from Azure Blob
    if profile is not None:

        # Delete profile photos from storage
        for photo_field in ["photo_1", "photo_2", "photo_3"]:
            photo = getattr(profile, photo_field, None)
            if photo:
                try:
                    photo.delete(save=False)
                except Exception as e:
                    logger.error(f"Could not delete {photo_field}: {e}")
                    raise StorageErasureError(
                        f"Could not delete profile {photo_field}"
                    ) from e
        # An approved photo still shown while its replacement waits for review
        # is a separate file; the folder sweep below would find it too, but
        # erasure must not depend on where the file happens to live.
        from crush_lu.services.photo_publication import held_photo_keys

        for photo_field, key in held_photo_keys(profile):
            try:
                profile._meta.get_field(photo_field).storage.delete(key)
            except Exception as e:
                logger.error(f"Could not delete held {photo_field}: {e}")
                raise StorageErasureError(
                    f"Could not delete held profile {photo_field}"
                ) from e

        # Delete the profile (cascades to related data via Django's on_delete)
        profile.delete()
        logger.info(f"Deleted CrushProfile for user {user.id}")

    # Persisted Facebook/Google/Microsoft photos (users/<id>/social_cache/).
    # Written at login whether or not a profile exists, and only kept to offer
    # the member their provider photo for this profile. The folder sweep below
    # would find them too, but erasure must not depend on that.
    from allauth.socialaccount.models import SocialAccount
    from crush_lu.social_photos import delete_social_photo_cache

    for social_account in SocialAccount.objects.filter(user=user):
        try:
            delete_social_photo_cache(social_account)
        except Exception as e:
            logger.error(
                f"Could not delete cached {social_account.provider} photo: {e}"
            )
            raise StorageErasureError(
                f"Could not delete cached {social_account.provider} photo"
            ) from e

    # Clean up blob storage folder (users/{user_id}/)
    success, deleted_count = delete_user_storage(user.id)
    if not success:
        raise StorageErasureError(f"Could not sweep users/{user.id}/ storage")
    if deleted_count > 0:
        logger.info(f"Deleted {deleted_count} blob(s) from storage for user {user.id}")

    # The founders' wall shows a name the member chose. The contribution
    # itself is a financial record and stays.
    from crush_lu.models.founders import FounderContribution

    FounderContribution.objects.filter(user=user).update(
        show_on_wall=False, wall_name=""
    )

    # Delete ProfileSubmissions (in case profile was deleted manually)
    ProfileSubmission.objects.filter(profile__user=user).delete()

    # Close out spendable-only Crush Credit BEFORE the registrations go.
    #
    # Credit hangs off User, not CrushProfile, so nothing here cascades it: a
    # member with a balance would leave it sitting `active` in the ledger on an
    # account that has left Crush.lu and cannot reach an event checkout to
    # spend it (the member may come back later, but deleting is an explicit
    # withdrawal from what Crush.lu owed them in kind). That is worse than
    # either honest outcome — the ledger would keep reporting a live liability
    # that cannot be discharged, and any "outstanding credit" figure read off
    # it would be wrong.
    #
    # Voided rather than deleted, with the reason on the row: this is an
    # append-only ledger, and "the holder deleted their account" is exactly the
    # kind of thing it exists to still be able to answer a year later.
    #
    # One class must survive: an unexpired, wholly unspent organiser-
    # cancellation award still represents the member's unclaimed cash-refund
    # right. Profile deletion is not a waiver of that cash remedy. Keep those
    # rows active in the staff refund queue; the retained/anonymised User and
    # immutable payment record preserve the financial liability without
    # keeping the deleted Crush profile.
    #
    # Ordered before the registration delete only for tidiness of the log line;
    # CreditRedemption is SET_NULL on registration, so the spend history
    # survives either way.
    from crush_lu.models.credits import CrushCredit
    from crush_lu.services.credits import void_credit

    # A replacement can still carry a contingent 50% obligation to this user.
    # Account deletion is an explicit withdrawal from future Crush.lu value:
    # clear those claims before inspecting active credits so a concurrent
    # replacement capture either settles first (and is voided below) or sees
    # no beneficiary after this short row lock commits.
    with transaction.atomic():
        pending_replacement_ids = list(
            EventRegistration.objects.select_for_update()
            .filter(resale_beneficiary=user)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if pending_replacement_ids:
            EventRegistration.objects.filter(pk__in=pending_replacement_ids).update(
                resale_source_registration=None,
                resale_source_payment=None,
                resale_beneficiary=None,
            )
    if pending_replacement_ids:
        logger.info(
            "Withdrew %s pending resale claim(s) for deleted user %s",
            len(pending_replacement_ids),
            user.id,
        )

    active_credits = CrushCredit.objects.filter(
        user=user, status=CrushCredit.Status.ACTIVE
    )
    preserved_refund_ids = list(
        active_credits.filter(
            cash_refund_eligible=True,
            expires_at__gt=timezone.now(),
            redemptions__isnull=True,
        ).values_list("pk", flat=True)
    )
    forfeited = active_credits.exclude(pk__in=preserved_refund_ids)
    forfeited_count = forfeited.count()
    if forfeited_count:
        for credit in forfeited:
            void_credit(
                credit.pk,
                note=(
                    "— voided on Crush.lu account deletion "
                    f"({timezone.now():%Y-%m-%d})."
                ),
                require_unspent=False,
            )
        logger.info(
            "Voided %s active Crush Credit row(s) for deleted user %s",
            forfeited_count,
            user.id,
        )
    if preserved_refund_ids:
        logger.info(
            "Preserved %s unclaimed cash-refund right(s) for deleted user %s",
            len(preserved_refund_ids),
            user.id,
        )

    # Delete EventRegistrations
    EventRegistration.objects.filter(user=user).delete()

    # Delete ConnectionMessages
    ConnectionMessage.objects.filter(
        Q(sender=user) | Q(connection__requester=user) | Q(connection__recipient=user)
    ).delete()

    # Delete EventConnections (both as requester and recipient)
    EventConnection.objects.filter(Q(requester=user) | Q(recipient=user)).delete()

    # Delete CoachSessions
    CoachSession.objects.filter(user=user).delete()

    # Purge everything else keyed on the User (chats, Connect data, devices,
    # push endpoints, phone OTPs, ...): the User row survives, so none of it
    # cascades on its own (#1183).
    _purge_user_keyed_personal_data(user, full_account=full_account)

    # Clear Crush.lu consent and shut the account out of Crush.lu
    if hasattr(user, "data_consent"):
        consent = user.data_consent
        consent.crushlu_consent_given = False
        consent.crushlu_consent_date = None
        consent.crushlu_consent_ip = None
        consent.crushlu_banned = True
        consent.crushlu_ban_date = timezone.now()
        # Stays retryable (ConsentMiddleware lets the deletion endpoints
        # through) until every stage has succeeded; see _finalize_deletion.
        consent.crushlu_ban_reason = "deletion_in_progress"
        consent.save()
        logger.info(f"Set Crush.lu ban for user {user.id}")

    # After the revocation has committed: blank any newsletter receipt an
    # in-flight sender wrote before it saw the revocation.
    from crush_lu.newsletter_service import anonymize_newsletter_receipts

    anonymize_newsletter_receipts(user)
    # A click attributed in the window between the redirect's consent check and
    # its insert is cleaned here (the redirect itself takes no lock).
    from crush_lu.models import CampaignClick

    CampaignClick.objects.filter(user=user).update(user=None)


def _purge_other_apps_personal_data(user):
    """Full-account deletion only: purge profile-type data from other apps."""
    from django.apps import apps

    with transaction.atomic():
        for app_label, model_name, fields in ACCOUNT_ERASURE_PURGE_OTHER_APPS:
            model = apps.get_model(app_label, model_name)
            condition = Q()
            for field in fields:
                condition |= Q(**{field: user})
            _delete_stored_files(model.objects.filter(condition))
            model.objects.filter(condition).delete()
        for app_label, model_name, field in ACCOUNT_ERASURE_M2M_OTHER_APPS:
            _remove_user_from_m2m(app_label, model_name, field, user)
        for app_label, model_name, field in ACCOUNT_ERASURE_ANONYMIZE_OTHER_APPS:
            model = apps.get_model(app_label, model_name)
            model.objects.filter(**{field: user}).update(**{field: None})
        _purge_legacy_user_tables(user)
        _release_venue_claims(user)


def _existing_legacy_user_tables():
    """ACCOUNT_LEGACY_USER_TABLES entries whose table is still in the DB."""
    from django.db import connection

    present = set(connection.introspection.table_names())
    return [entry for entry in ACCOUNT_LEGACY_USER_TABLES if entry[1] in present]


def _purge_legacy_user_tables(user):
    """Delete a member's rows from tables of apps that left this codebase."""
    from django.db import connection

    qn = connection.ops.quote_name
    with connection.cursor() as cursor:
        for _key, table, user_column, children in _existing_legacy_user_tables():
            for child_table, parent_column in children:
                cursor.execute(
                    f"DELETE FROM {qn(child_table)} WHERE {qn(parent_column)} IN "
                    f"(SELECT id FROM {qn(table)} WHERE {qn(user_column)} = %s)",
                    [user.pk],
                )
            cursor.execute(
                f"DELETE FROM {qn(table)} WHERE {qn(user_column)} = %s", [user.pk]
            )


def _export_legacy_user_tables(user):
    """A member's rows in tables of apps that left this codebase, as dicts."""
    from django.db import connection

    def rows(cursor):
        columns = [col[0] for col in cursor.description]
        return [
            {
                column: (
                    value.isoformat()
                    if hasattr(value, "isoformat")
                    else (
                        value
                        if value is None or isinstance(value, (bool, int, float, str))
                        else str(value)
                    )
                )
                for column, value in zip(columns, row)
            }
            for row in cursor.fetchall()
        ]

    exported = {}
    qn = connection.ops.quote_name
    with connection.cursor() as cursor:
        for key, table, user_column, children in _existing_legacy_user_tables():
            cursor.execute(
                f"SELECT * FROM {qn(table)} WHERE {qn(user_column)} = %s", [user.pk]
            )
            parents = rows(cursor)
            if not parents:
                continue
            for parent in parents:
                for child_table, parent_column in children:
                    cursor.execute(
                        f"SELECT * FROM {qn(child_table)} "
                        f"WHERE {qn(parent_column)} = %s",
                        [parent["id"]],
                    )
                    parent[child_table] = rows(cursor)
            exported[key] = parents
    return exported


def _release_venue_claims(user):
    """Release a departing coach's Hub venue claims, as a release would.

    ``claimed_by``, ``claimed_at`` and ``account_manager`` are cleared
    together: nulling only the FK leaves the name behind, and the claim
    endpoint's legacy-owner check would still refuse every other coach.
    """
    from django.utils import timezone

    from hub.models import Location

    return Location.objects.filter(claimed_by=user).update(
        claimed_by=None, claimed_at=None, account_manager="", updated_at=timezone.now()
    )


def _phone_digits(value):
    """Digits-only form of a phone number (how Meta reports ``from``)."""
    return "".join(ch for ch in (value or "") if ch.isdigit())


def _collect_user_phone_numbers(user):
    """Normalised verified phone number(s) for this user.

    Must run BEFORE the profile is deleted, while the number can still be
    correlated with WhatsApp inbound messages (which carry no user FK).
    """
    numbers = set()
    # Only the profile's currently verified number. PhoneOTP rows prove
    # nothing: an OTP can be requested for someone else's number, and issuing
    # a new code marks the previous row consumed without any verification.
    profile = CrushProfile.objects.filter(user=user, phone_verified=True).first()
    if profile is not None:
        numbers.add(_phone_digits(profile.phone_number))
    numbers.discard("")
    return numbers


def _anonymize_whatsapp_inbound(phone_digits):
    """Blank the member's identifying data on matching inbound messages."""
    from hub.models import WhatsAppInboundMessage

    if not phone_digits:
        return 0
    candidates = set(phone_digits) | {f"+{d}" for d in phone_digits}
    return WhatsAppInboundMessage.objects.filter(from_number__in=candidates).update(
        from_number="erased", contact_name="", text="", payload={}
    )


def _anonymize_whatsapp_outbound(phone_digits):
    """Blank recipient payload and text on WhatsApp messages sent TO the member.

    ``WhatsAppMessage.user`` is the sending admin and the recipient is only a
    phone string, so rows sent directly from the Hub CRM (no CampaignRecipient)
    are reachable by number alone. Sender, template and audit fields stay.
    """
    from hub.models import WhatsAppMessage

    if not phone_digits:
        return 0
    # The Hub send endpoint stores the admin-typed recipient verbatim
    # ("+352 621 777 777", "+352/621/777/777", non-breaking spaces...), so
    # compare digits-only, the same rule as _phone_digits(). Done in Python:
    # there is no database-portable "strip every non-digit" expression, and
    # this runs once per full-account deletion over a small CRM table.
    wanted = set(phone_digits)
    matching = [
        pk
        for pk, recipient in WhatsAppMessage.objects.exclude(recipient="")
        .values_list("pk", "recipient")
        .iterator(chunk_size=2000)
        if _phone_digits(recipient) in wanted
    ]
    total = 0
    for start in range(0, len(matching), 500):
        total += WhatsAppMessage.objects.filter(
            pk__in=matching[start : start + 500]
        ).update(recipient="", parameters={}, text="", status_history=[])
    return total


def _sanitize_identity_consent(user):
    """Full-account deletion: revoke/clear every identity-layer consent field.

    Keeps only the minimal audit fields (ban flag/date/reason, versions,
    timestamps) listed in ACCOUNT_ERASURE_CONSENT_RETAINED.
    """
    from crush_lu.models.profiles import UserDataConsent

    UserDataConsent.objects.filter(user=user).update(
        powerup_consent_given=False,
        powerup_consent_date=None,
        powerup_consent_ip=None,
        marketing_consent=False,
        marketing_consent_date=None,
    )


def delete_full_account(user):
    """
    Delete ENTIRE PowerUp account including User model and all platform data.

    Deletes:
    - ALL Crush.lu data (via delete_crushlu_profile_only)
    - Django User record (anonymized, not deleted)
    - EmailAddress records
    - SocialAccount/SocialToken records
    - All photos across all platforms

    Anonymizes:
    - Email → deleted_{user_id}@deleted.crush.lu
    - Username → deleted_user_{user_id}
    - First/last names cleared
    - Password set to unusable
    - is_active = False

    Every account merged into ``user`` (see ``_accounts_to_erase``) is
    deleted and anonymised the same way, each under its own id.
    """
    logger.info(f"Starting full account deletion for user {user.id}")
    accounts = _accounts_to_erase(user)

    # A member the team banned or rejected keeps that decision: fingerprint
    # what they have proven to be theirs before any of it is erased, and
    # before the tombstone below replaces the ban reason. This deletion is
    # the one that frees the email address, the phone number and the LuxID
    # identity for a new signup.
    from crush_lu.services import return_blocks

    return_blocks.record_for_deletion(accounts)

    # WhatsApp inbound messages have no User FK; correlate by phone number
    # while the profile still holds it.
    phone_numbers = set().union(*map(_collect_user_phone_numbers, accounts))
    # Addresses must be captured before the User row is anonymised.
    addresses = set().union(*map(_collect_user_email_addresses, accounts))

    # Persist the numbers' erasure BEFORE the fallible profile deletion: on a
    # retry the profile (and so the number) is gone, so a failure after it would
    # otherwise lose the number for good. Record first, then sweep, so an
    # inbound webhook or a Hub send that lands later is stored sanitised.
    from hub.models import ErasedPhoneNumber

    for account in accounts:
        _mark_deletion_in_progress(account)
    ErasedPhoneNumber.record(phone_numbers)
    _anonymize_whatsapp_inbound(phone_numbers)
    _anonymize_whatsapp_outbound(phone_numbers)

    # First delete Crush.lu profile (it covers the merged accounts itself)
    delete_crushlu_profile_only(user, finalize=False, full_account=True)
    # Pending gifts/invitations may need stored-file deletion, which can fail:
    # do it while the member can still sign in to retry.
    _anonymize_pending_recipient_records(addresses)

    for account in accounts:
        # Then the other platforms' personal data on this account (hub,
        # Pixel War, leftover delegations/entreprinder rows): the User row survives, so it never
        # cascades. A stored-file delete here can fail, so this runs for every
        # account before any User row below is tombstoned: a tombstoned member
        # can no longer sign in to retry.
        _purge_other_apps_personal_data(account)
        _sanitize_identity_consent(account)
        _erase_oauth_state(account)
        # Coach record (full-account deletion only; profile-only keeps coaching).
        _anonymize_coach_record(account)

    for account in accounts:
        _anonymize_login_account(account)

    _anonymize_email_delivery(addresses)
    for account in accounts:
        _finalize_deletion(account)

    logger.info(f"Full account deleted for user {user.id} (all platforms)")


def _anonymize_login_account(user):
    """Tombstone the User row and remove its allauth email and social logins."""
    from allauth.account.models import EmailAddress
    from allauth.socialaccount.models import SocialAccount, SocialToken

    # Anonymize User record (instead of deleting to preserve referential integrity)
    user.email = f"deleted_{user.id}@deleted.crush.lu"
    user.username = f"deleted_user_{user.id}"
    user.first_name = ""
    user.last_name = ""
    user.set_unusable_password()
    user.is_active = False
    user.save()

    # Delete email addresses (allauth)
    EmailAddress.objects.filter(user=user).delete()

    # Delete social accounts and tokens (allauth). Their cached provider
    # photos were erased, fail closed, by delete_crushlu_profile_only above
    # while the member could still sign in to retry; the pre_delete hook's
    # storage pass is skipped here so an outage now cannot strand an
    # anonymised, inactive account half-deleted.
    from crush_lu.social_photos import already_erased_social_photo_cache

    SocialToken.objects.filter(account__user=user).delete()
    with already_erased_social_photo_cache():
        SocialAccount.objects.filter(user=user).delete()


def data_deletion_status(request):
    """
    Page where users can check the status of their data deletion request.
    """
    confirmation_code = request.GET.get("code", "")
    return render(
        request,
        "crush_lu/data_deletion_status.html",
        {"confirmation_code": confirmation_code},
    )


@login_required
def dev_simulate_luxid_connect(request):
    """Dev-only: simulate LuxID OAuth callback and verify a pending profile.

    No ProfileSubmission required — mirrors the new free-path flow where
    LuxId verification is direct and independent of coach review.
    Only reachable when DEBUG=True.
    """
    from django.http import Http404

    if not settings.DEBUG:
        raise Http404

    from allauth.socialaccount.models import SocialAccount
    from crush_lu.models import CrushProfile
    from crush_lu.models.profiles import ProfileSubmission
    from crush_lu.signals import _execute_luxid_direct_verify

    user = request.user

    try:
        profile = CrushProfile.objects.get(user=user)
    except CrushProfile.DoesNotExist:
        messages.warning(request, "No CrushProfile found for your account.")
        return redirect("crush_lu:profile_submitted")

    if profile.verification_status == "verified":
        messages.info(request, "[Dev] Profile is already verified.")
        return redirect("crush_lu:dashboard")

    if profile.verification_status == "incomplete":
        messages.warning(
            request, "[Dev] Profile is incomplete — finish the wizard first."
        )
        return redirect("crush_lu:create_profile")

    # Create a stub SocialAccount so the user appears LuxId-linked
    SocialAccount.objects.get_or_create(
        user=user,
        provider="openid_connect",
        defaults={"uid": f"dev-luxid-{user.pk}"},
    )

    # Use any pending submission opportunistically (revision / paid-coach path)
    submission = (
        ProfileSubmission.objects.filter(profile=profile, status="pending")
        .order_by("-submitted_at")
        .first()
    )

    _execute_luxid_direct_verify(user, profile, submission, request)

    return redirect("crush_lu:dashboard")


def account_settings_url(sub="", anchor=""):
    """Path of the account drill-down that replaced /account/settings/ (8-08).

    ``sub`` picks a sub-section (settings, notifications, danger); ``anchor``
    is appended as a #fragment.
    """
    url = reverse("crush_lu:edit_profile") + "?section=account"
    if sub:
        url += f"&sub={sub}"
    if anchor:
        url += f"#{anchor}"
    return url


@crush_login_required
def legacy_account_settings(request):
    """Retired /account/settings/ monolith: 301 to the account drill-down.

    Old links, bookmarks and already-sent emails keep working. A #fragment
    never reaches the server; the browser re-applies it after the redirect and
    the drill-down's ``legacySettingsAnchor`` component maps it to ``sub=``.
    ``?apple_link=1`` (Apple relay banner) carries over to the settings card.
    """
    if request.GET.get("apple_link") == "1":
        return HttpResponsePermanentRedirect(
            account_settings_url("settings") + "&apple_link=1"
        )
    return HttpResponsePermanentRedirect(account_settings_url())


def _whatsapp_preference_redirect(request):
    """Send the member back to the WhatsApp card in the account drill-down."""
    return redirect(account_settings_url("notifications", "whatsapp-notifications"))


@login_required
@require_http_methods(["POST"])
def update_whatsapp_preference(request):
    """Update only the WhatsApp opt-in preference without touching email settings."""
    from .models import EmailPreference

    wants_opt_in = "whatsapp_opt_in" in request.POST

    # Server-side guard: opt-in requires a verified phone number regardless of
    # what the UI shows — the form toggle is hidden for unverified users but
    # a crafted POST must not create inconsistent state.
    if wants_opt_in:
        try:
            profile = request.user.crushprofile
            has_verified_phone = bool(profile.phone_number and profile.phone_verified)
        except Exception:
            has_verified_phone = False

        if not has_verified_phone:
            messages.error(
                request,
                _(
                    "A verified phone number is required to enable WhatsApp notifications."
                ),
            )
            return _whatsapp_preference_redirect(request)

    email_prefs = EmailPreference.get_or_create_for_user(request.user)
    email_prefs.whatsapp_opt_in = wants_opt_in
    email_prefs.save(update_fields=["whatsapp_opt_in"])

    messages.success(request, _("WhatsApp notification preference updated."))
    return _whatsapp_preference_redirect(request)


@login_required
@require_http_methods(["POST"])
def api_update_email_preference(request):
    """
    JSON API endpoint for updating a single email preference toggle.
    Called from Alpine.js emailPreferences component via fetch(), which sends
    the X-CSRFToken header — standard Django CSRF protection applies (SEC-10).
    """
    from .models import EmailPreference

    VALID_KEYS = {
        "unsubscribed_all",
        "email_profile_updates",
        "email_event_reminders",
        "email_new_connections",
        "email_new_messages",
        "email_marketing",
        "email_newsletter",
        "whatsapp_opt_in",
    }

    try:
        data = json.loads(request.body)
        key = data.get("key", "")
        value = bool(data.get("value", False))
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    if key not in VALID_KEYS:
        return JsonResponse(
            {"success": False, "error": "Invalid preference key"}, status=400
        )

    if key == "whatsapp_opt_in" and value:
        try:
            profile = request.user.crushprofile
            has_verified_phone = bool(profile.phone_number and profile.phone_verified)
        except Exception:
            has_verified_phone = False
        if not has_verified_phone:
            return JsonResponse(
                {"success": False, "error": "Verified phone number required"},
                status=400,
            )

    email_prefs = EmailPreference.get_or_create_for_user(request.user)
    setattr(email_prefs, key, value)
    update_fields = [key]
    if key == "email_marketing":
        # The "Marketing & Promotions" toggle is described as covering
        # newsletters, so it must also drive the flag the newsletter and
        # campaign senders actually read (#1185).
        email_prefs.email_newsletter = value
        update_fields.append("email_newsletter")
    email_prefs.save(update_fields=update_fields)
    return JsonResponse({"success": True})


def email_unsubscribe(request, token):
    """
    One-click unsubscribe view.
    Accessible without login - uses secure token for authentication.

    GET: Show unsubscribe confirmation page
    POST: Process unsubscribe action
    """
    from .models import EmailPreference

    try:
        email_prefs = EmailPreference.objects.get(unsubscribe_token=token)
    except EmailPreference.DoesNotExist:
        messages.error(
            request,
            _("Invalid unsubscribe link. Please check your email or contact support."),
        )
        return render(
            request,
            "crush_lu/email_unsubscribe.html",
            {
                "error": True,
                "token": token,
            },
        )

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "unsubscribe_all":
            # Unsubscribe from ALL emails
            email_prefs.unsubscribed_all = True
            email_prefs.save()
            messages.success(
                request, _("You have been unsubscribed from all Crush.lu emails.")
            )

        elif action == "unsubscribe_marketing":
            # Only unsubscribe from marketing emails
            # Also clear email_newsletter: that is the flag newsletters and
            # campaigns read, so clearing email_marketing alone did nothing.
            email_prefs.email_marketing = False
            email_prefs.email_newsletter = False
            email_prefs.save()
            messages.success(
                request, _("You have been unsubscribed from marketing emails.")
            )

        elif action == "resubscribe":
            # Re-enable all emails
            email_prefs.unsubscribed_all = False
            email_prefs.email_profile_updates = True
            email_prefs.email_event_reminders = True
            email_prefs.email_new_connections = True
            email_prefs.email_new_messages = True
            email_prefs.save()
            messages.success(
                request, _("You have been re-subscribed to Crush.lu emails.")
            )

        return render(
            request,
            "crush_lu/email_unsubscribe.html",
            {
                "success": True,
                "email_prefs": email_prefs,
                "token": token,
            },
        )

    # GET request - show unsubscribe form
    return render(
        request,
        "crush_lu/email_unsubscribe.html",
        {
            "email_prefs": email_prefs,
            "token": token,
            # NOT "user": that key would override the auth context processor
            # and render the token owner's logged-in chrome for the visitor.
            "prefs_user": email_prefs.user,
        },
    )


@crush_login_required
@require_http_methods(["GET", "POST"])
def set_password(request):
    """
    Allow Facebook-registered users to set a password for email/password login.

    Only available to users who:
    1. Are logged in via social account (Facebook)
    2. Don't have a usable password set

    This enables dual login (Facebook OR email+password).
    """
    from django.contrib.auth import update_session_auth_hash
    from .forms import CrushSetPasswordForm

    # Check if user has social account
    has_social = request.user.socialaccount_set.exists()
    has_password = request.user.has_usable_password()

    # Only allow if user has social account but no password
    if not has_social:
        messages.info(
            request, _("This feature is only for users who signed up with Facebook.")
        )
        return redirect(account_settings_url("settings"))

    if has_password:
        messages.info(
            request,
            _('You already have a password set. Use "Change Password" to update it.'),
        )
        return redirect(account_settings_url("settings"))

    if request.method == "POST":
        form = CrushSetPasswordForm(request.user, request.POST)
        if form.is_valid():
            form.save()

            # Keep user logged in after password change
            update_session_auth_hash(request, request.user)

            messages.success(
                request,
                "Password set successfully! You can now log in with your email and password.",
            )
            return redirect(account_settings_url("settings"))
    else:
        form = CrushSetPasswordForm(request.user)

    return render(
        request,
        "crush_lu/set_password.html",
        {
            "form": form,
            "social_accounts": request.user.socialaccount_set.all(),
        },
    )


@crush_login_required
@require_http_methods(["POST"])
def disconnect_social_account(request, social_account_id):
    """
    Disconnect a linked social account.

    Security checks:
    - User must have at least one other login method (password OR another social account)
    - Only the account owner can disconnect their social accounts
    """
    from allauth.socialaccount.models import SocialAccount

    try:
        social_account = SocialAccount.objects.get(
            id=social_account_id, user=request.user
        )
    except SocialAccount.DoesNotExist:
        messages.error(request, _("Social account not found."))
        return redirect(account_settings_url("settings"))

    # Security check: ensure user has another login method
    other_social_accounts = request.user.socialaccount_set.exclude(
        id=social_account_id
    ).count()
    has_password = request.user.has_usable_password()

    if not has_password and other_social_accounts == 0:
        messages.error(
            request,
            f"Cannot disconnect {social_account.provider.title()} - you need at least one login method. "
            "Set a password first or connect another social account.",
        )
        return redirect(account_settings_url("settings"))

    provider_name = social_account.provider.title()

    # The OAuth tokens go with the account (SocialToken.account is CASCADE)
    # and the persisted provider photo with it (pre_delete hook in signals.py).
    # If storage fails the delete rolls back, so the member can retry instead
    # of losing track of the copy. A photo the member already imported into
    # photo_N stays: it is their own profile photo now, under coach review.
    try:
        with transaction.atomic():
            social_account.delete()
    except Exception:
        logger.exception(
            f"Could not disconnect {provider_name} for user {request.user.id}; "
            f"account left connected"
        )
        messages.error(request, _("An error occurred. Please try again."))
        return redirect(account_settings_url("settings"))

    logger.info(f"User {request.user.id} disconnected {provider_name} account")

    messages.success(
        request,
        _("%(provider_name)s account has been disconnected.")
        % {"provider_name": provider_name},
    )
    return redirect(account_settings_url("settings"))


@crush_login_required
def apple_relay_link_prompt(request):
    """
    One-time prompt for Apple "Hide My Email" users to link an existing account.

    Shown after a new signup with an Apple relay email. Offers two options:
    1. Link existing account (log out and log in with other method)
    2. Continue as new user
    """
    # Clear the session flag so it doesn't show again
    request.session.pop("apple_relay_needs_linking", None)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "link_existing":
            # Log out and redirect to login with ?next pointing to account settings
            logout(request)
            login_url = reverse("crush_lu:login")
            settings_url = account_settings_url("settings") + "&apple_link=1"
            return redirect(f"{login_url}?{urlencode({'next': settings_url})}")
        else:
            # Continue as new user
            has_profile = hasattr(request.user, "crushprofile")
            if has_profile:
                return redirect("crush_lu:dashboard")
            return redirect("crush_lu:create_profile")

    return render(request, "crush_lu/apple_link_prompt.html")


@crush_login_required
@require_http_methods(["GET", "POST"])
def delete_crushlu_profile_view(request):
    """
    Simplified view for deleting Crush.lu profile only (default action).
    The data is gone for good; the member may come back later and starts
    again with a new, unverified profile (``account_rejoin``).
    """
    from crush_lu.forms_account import DeletionEmailConfirmForm
    from crush_lu.models.profiles import UserDataConsent
    from crush_lu.services import return_blocks

    profile = CrushProfile.objects.filter(user=request.user).first()
    deletion_retry_in_progress = (
        profile is None
        and UserDataConsent.objects.filter(
            user=request.user,
            crushlu_banned=True,
            crushlu_ban_reason="deletion_in_progress",
        ).exists()
    )

    # A partially completed deletion may already have removed CrushProfile.
    # Only the transient, payment-blocking deletion state may resume without
    # one; ordinary profile-less accounts keep the existing safe redirect.
    if profile is None and not deletion_retry_in_progress:
        messages.info(request, _("You do not have a Crush.lu profile to delete."))
        return redirect(account_settings_url("danger"))

    if request.method == "POST":
        confirm_email = request.POST.get("confirm_email", "").strip()

        if confirm_email != request.user.email:
            messages.error(request, _("Email confirmation does not match"))
            return redirect("crush_lu:delete_crushlu_profile")

        # Delete the Crush.lu profile. The account is shut out of Crush.lu
        # until the member comes back by themselves (account_rejoin).
        try:
            _leave_crush(request)
            messages.success(
                request,
                _("Your Crush.lu profile and its data have been permanently deleted."),
            )
            # Straight to the page that says what happens now and offers the
            # way back. Every other page would only redirect there.
            return redirect("crush_lu:account_banned")
        except Exception as e:
            logger.exception(
                f"Error deleting Crush.lu profile for user {request.user.id}: {e}"
            )
            messages.error(
                request,
                _("An error occurred while deleting your profile. Please try again."),
            )
            return redirect("crush_lu:delete_crushlu_profile")

    context = {
        "profile": profile,
        "confirm_form": DeletionEmailConfirmForm(),
        # Said before the member confirms: what stays after this deletion.
        "keeps_fingerprint": return_blocks.keeps_fingerprint(request.user),
    }
    return render(request, "crush_lu/delete_crushlu_profile_confirm.html", context)


@crush_login_required
@require_http_methods(["GET", "POST"])
def take_a_break_view(request):
    """Self-service, reversible pause (UX Wave 3 · WP13).

    GET shows a confirm step (Danger Zone entry point); POST applies it via
    CrushProfile.take_a_break(), which also mirrors the pause onto Crush
    Connect matching. Existing event registrations are left untouched.
    """
    profile = CrushProfile.objects.filter(user=request.user).first()
    if profile is None:
        messages.info(request, _("You do not have a Crush.lu profile to pause."))
        return redirect(account_settings_url("danger"))

    if profile.is_on_break:
        messages.info(request, _("You're already taking a break."))
        return redirect(account_settings_url("danger"))

    if request.method == "POST":
        profile.take_a_break()
        messages.success(
            request,
            _(
                "You're taking a break. You're hidden from events, Connect "
                "matching and marketing emails until you resume."
            ),
        )
        return redirect("crush_lu:dashboard")

    return render(request, "crush_lu/take_a_break_confirm.html", {"profile": profile})


@crush_login_required
@require_http_methods(["POST"])
def resume_from_break_view(request):
    """Undo `take_a_break()` from the dashboard banner button."""
    profile = CrushProfile.objects.filter(user=request.user).first()
    if profile is not None and profile.is_on_break:
        profile.resume_from_break()
        messages.success(request, _("Welcome back! Your profile is visible again."))
    return redirect("crush_lu:dashboard")


@crush_login_required
@require_http_methods(["GET", "POST"])
def gdpr_data_management(request):
    """
    GDPR data management dashboard.
    Shows two deletion options:
    1. Delete Crush.lu profile only (keeps the shared login account)
    2. Delete the entire login account (erases everything)
    """
    from crush_lu.forms_account import DeletionEmailConfirmForm
    from crush_lu.models.profiles import UserDataConsent
    from crush_lu.services import return_blocks

    consent, created = UserDataConsent.objects.get_or_create(
        user=request.user,
        defaults={
            "powerup_consent_given": True,
            "powerup_consent_date": timezone.now(),
        },
    )
    # A member who deleted their profile and now wants the login account gone
    # too (the consent middleware lets this page through for them). There is
    # no profile left to delete, so only the whole-account option is offered.
    left_crushlu = consent.crushlu_banned and consent.crushlu_ban_reason in (
        "user_deletion",
        "deletion_in_progress",
    )

    if request.method == "POST":
        deletion_type = request.POST.get("deletion_type")
        confirm_email = request.POST.get("confirm_email", "").strip()

        if confirm_email != request.user.email:
            messages.error(request, _("Email confirmation does not match"))
            return redirect("crush_lu:gdpr_data_management")

        if deletion_type == "crushlu_only":
            # Delete Crush.lu profile only
            try:
                _leave_crush(request)
                messages.success(
                    request,
                    _(
                        "Your Crush.lu profile has been deleted. Your login account remains active."
                    ),
                )
                return redirect("crush_lu:account_banned")
            except Exception as e:
                logger.exception(
                    f"Error deleting Crush.lu profile for user {request.user.id}: {e}"
                )
                messages.error(request, _("An error occurred. Please try again."))
                return redirect("crush_lu:gdpr_data_management")

        elif deletion_type == "full_account":
            # Delete entire PowerUp account
            try:
                delete_full_account(request.user)
                logout(request)
                messages.success(
                    request,
                    _(
                        "Your account has been deleted. We keep only what we need to: payment and credit records, a record of this deletion, and safety reports."
                    ),
                )
                return redirect("crush_lu:home")
            except Exception as e:
                logger.exception(
                    f"Error deleting full account for user {request.user.id}: {e}"
                )
                messages.error(request, _("An error occurred. Please try again."))
                return redirect("crush_lu:gdpr_data_management")

    context = {
        "consent": consent,
        "has_crushlu_profile": hasattr(request.user, "crushprofile")
        and not left_crushlu,
        "keeps_fingerprint": return_blocks.keeps_fingerprint(request.user),
        "profile_confirm_form": DeletionEmailConfirmForm(auto_id="id_profile_%s"),
        "account_confirm_form": DeletionEmailConfirmForm(auto_id="id_account_%s"),
    }
    return render(request, "crush_lu/gdpr_data_management.html", context)


@login_required
@require_http_methods(["GET", "POST"])
def consent_confirm(request):
    """
    Consent confirmation page for users who signed up before consent system.

    This page is shown to authenticated users who don't have Crush.lu consent.
    Typically this only applies to users who signed up before the consent tracking
    was implemented.
    """
    from crush_lu.models.profiles import UserDataConsent

    # The page the consent gate interrupted (CrushConsentMiddleware), if safe.
    next_url = _safe_consent_next(
        request, request.POST.get("next") or request.GET.get("next")
    )

    def _done():
        return redirect(next_url) if next_url else redirect("crush_lu:dashboard")

    # Block banned users from re-consenting
    if (
        hasattr(request.user, "data_consent")
        and request.user.data_consent.crushlu_banned
    ):
        return redirect("crush_lu:account_banned")

    # Check if user already has consent (shouldn't happen, but be safe)
    if (
        hasattr(request.user, "data_consent")
        and request.user.data_consent.crushlu_consent_given
    ):
        messages.info(request, _("You have already given consent."))
        return _done()

    if request.method == "POST":
        # Get consent checkboxes
        crushlu_consent = request.POST.get("crushlu_consent") == "on"
        marketing_consent = request.POST.get("marketing_consent") == "on"

        if not crushlu_consent:
            messages.error(request, _("You must consent to continue using Crush.lu."))
            retry = reverse("crush_lu:consent_confirm")
            if next_url:
                retry = f"{retry}?{urlencode({'next': next_url})}"
            return redirect(retry)

        # Update or create consent record
        consent, created = UserDataConsent.objects.get_or_create(user=request.user)
        _give_crushlu_consent(request, consent, marketing_consent)

        logger.info(f"User {request.user.id} retroactively gave Crush.lu consent")
        messages.success(request, _("Thank you for confirming your consent!"))
        return _done()

    # GET request - show consent form
    context = {"next_url": next_url}
    return render(request, "crush_lu/consent_confirm.html", context)


def _give_crushlu_consent(request, consent, marketing_consent):
    """Record on ``consent`` that the member agreed just now, and their choice
    about marketing mail. Shared by the consent page and by the "come back"
    button of a member who had deleted their profile."""
    from crush_lu.oauth_statekit import get_client_ip

    consent.crushlu_consent_given = True
    consent.crushlu_consent_date = timezone.now()
    consent.crushlu_consent_ip = get_client_ip(request)
    consent.marketing_consent = marketing_consent
    consent.marketing_consent_date = timezone.now() if marketing_consent else None
    consent.save()
    # Newsletters need both flags (newsletter_service.NEWSLETTER_OPT_IN), so
    # an explicit opt-in here must switch the newsletter flag on as well.
    preference_defaults = {"email_marketing": marketing_consent}
    if marketing_consent:
        preference_defaults["email_newsletter"] = True
    EmailPreference.objects.update_or_create(
        user=request.user, defaults=preference_defaults
    )


def _safe_consent_next(request, candidate):
    """A same-host path to return to after consent, or ``""``.

    Never the consent page itself, so a stale link cannot loop.
    """
    if (
        not isinstance(candidate, str)
        or not candidate.startswith("/")
        or candidate.startswith("//")
        or "/consent/confirm/" in candidate
        or not url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        return ""
    return candidate


@login_required
def account_banned(request):
    """
    Where an account that is shut out of Crush.lu lands, whatever the reason.

    Three different situations share the ``crushlu_banned`` flag, and this
    page used to tell all three "Account Suspended" (verification review of
    2026-12-13, findings M15 and L18):

    - the member deleted their own profile ("user_deletion"): they left, and
      may come back with one button, or delete the login account as well;
    - a deletion stopped half-way ("deletion_in_progress"): they can finish it;
    - the team banned the account: the only one that is a suspension.
    """
    from crush_lu.models.profiles import UserDataConsent
    from crush_lu.services import return_blocks

    consent = UserDataConsent.objects.filter(user=request.user).first()
    if consent is None or not consent.crushlu_banned:
        return redirect("crush_lu:dashboard")

    reason = consent.crushlu_ban_reason
    if reason == "user_deletion":
        state = "left"
    elif reason == "deletion_in_progress":
        state = "deleting"
    else:
        state = "suspended"

    reason_display = {
        "admin_action": _("Your account was suspended by an administrator."),
        "terms_violation": _(
            "Your account was suspended due to a terms of service violation."
        ),
        "returned_after_ban": _(
            "Our team suspended an earlier account that used the same email "
            "address, phone number or LuxID. That decision also applies to "
            "this account."
        ),
    }

    context = {
        "state": state,
        "ban_reason": reason_display.get(reason, _("Your account has been suspended.")),
        "ban_date": consent.crushlu_ban_date,
        # This suspension leaves the login on (it was applied by a match, not
        # by an administrator), so the data page is within reach: say so.
        "can_manage_data": reason == "returned_after_ban",
        # A member whose profile the team had rejected reads, before they
        # press the button, that coming back does not clear it.
        "rejection_on_record": state == "left"
        and return_blocks.REJECTED in return_blocks.blocks_that_apply(request.user),
    }
    return render(request, "crush_lu/account_banned.html", context)


@login_required
@require_http_methods(["POST"])
def account_rejoin(request):
    """A member who deleted their own profile comes back.

    Owner decision D7 of 2026-12-13: leaving never bans. Deleting only the
    profile used to shut the account out for good, until an administrator
    unbanned it by hand, while deleting the whole account allowed an
    immediate new signup: the milder choice had the harsher consequence.

    Coming back and agreeing again are one step. The consent ended with the
    deletion, so the form carries the same two boxes as the consent page; an
    account that has come back but not agreed would be a third state nobody
    needs. The member then starts with the same blank, unverified profile a
    first sign-in creates.

    What the team decided stays decided (``services.return_blocks``): a ban
    on record turns this account's "left" into a ban instead, and a rejection
    on record lands on the new profile the moment it exists.
    """
    from crush_lu.models.profiles import UserDataConsent
    from crush_lu.services import return_blocks
    from crush_lu.utils.i18n import validate_language

    return_blocks.enforce(request.user)

    agreed = request.POST.get("crushlu_consent") == "on"
    marketing_consent = request.POST.get("marketing_consent") == "on"

    with transaction.atomic():
        consent = (
            UserDataConsent.objects.select_for_update()
            .filter(user=request.user, crushlu_banned=True)
            .first()
        )
        if consent is None:
            return redirect("crush_lu:dashboard")
        if consent.crushlu_ban_reason != "user_deletion":
            # Suspended by the team, or a deletion that has not finished:
            # the page explains which, and neither is cleared from here.
            return redirect("crush_lu:account_banned")
        if not agreed:
            messages.error(request, _("You must consent to continue using Crush.lu."))
            return redirect("crush_lu:account_banned")
        consent.crushlu_banned = False
        consent.crushlu_ban_reason = ""
        consent.crushlu_ban_date = None
        _give_crushlu_consent(request, consent, marketing_consent)
        CrushProfile.objects.get_or_create(
            user=request.user,
            defaults={
                "completion_status": "not_started",
                "preferred_language": validate_language(
                    getattr(request, "LANGUAGE_CODE", "en"), default="en"
                ),
            },
        )

    logger.info(
        "User %s came back to Crush.lu after deleting their profile", request.user.id
    )
    # A member the team had rejected lands on the page that says so, as the
    # page they came from announced. "You start again" would contradict it.
    if not CrushProfile.objects.filter(
        user=request.user, verification_status="rejected"
    ).exists():
        messages.success(
            request,
            _(
                "Welcome back! Your earlier profile was deleted, so you start "
                "again with a new one."
            ),
        )
    # The first step of a new profile, or the rejected page
    # (onboarding.get_current_step).
    return redirect("crush_lu:onboarding_entry")


# Onboarding
@require_GET
def referral_redirect(request, code):
    """
    Referral landing route. GET-only.

    Stores referral attribution and redirects to signup with code preserved.
    Restricted to GET so that messenger link-unfurlers and scanners sending POST
    requests get an immediate 405 instead of tripping the CSRF middleware and
    producing ERROR-level log noise.
    """
    referral = capture_referral(request, code, source="link")
    # A shared event link (build_referral_url(next_url=...), 4-18) lands on
    # the event; the captured code still credits a later signup.
    # Only a valid code earns the event landing; an unknown/inactive one keeps
    # the plain signup redirect.
    next_url = request.GET.get("next")
    if (
        referral
        and next_url
        and url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        return redirect(next_url)
    signup_url = reverse("crush_lu:signup")
    if referral:
        return redirect(f"{signup_url}?ref={referral.code}")
    return redirect(signup_url)


# Outermost, so the passwords are masked in error reports even on the
# throttled branch below, which renders a full template.
@sensitive_post_parameters("password1", "password2")
@ensure_csrf_cookie
# UX Wave 3 · WP3 (finding 2-04): block=False so a rate-limited POST still
# reaches this view instead of the decorator's bare 429 text page - it's
# re-rendered inline below, on the same auth.html the user was already on.
@ratelimit(key="ip", rate="5/h", method="POST", block=False)
def signup(request):
    """
    User registration with Allauth integration
    Supports both manual signup and social login (LinkedIn, Google, etc.)
    Uses unified auth template with login/signup tabs
    """
    from allauth.account.forms import LoginForm

    signup_form = CrushSignupForm()
    login_form = LoginForm()
    status_code = 200
    limited = request.method == "POST" and getattr(request, "limited", False)

    # UX Wave 3 · WP3 review (P2): a throttled POST must not reach
    # capture_referral_from_request()'s get_or_create() - block=False lets
    # every request past the limit still enter this view, so a client
    # cycling fresh sessions with a valid `?ref=` could keep writing
    # ReferralAttribution rows after its IP was throttled, defeating the
    # point of the rate limit for this write path. GET requests (the
    # initial landing with `?ref=`) are never rate-limited, so they still
    # capture normally.
    if not limited:
        capture_referral_from_request(request)
        if request.method == "GET":
            # A11: "Sign up" on an event page; the event is remembered by ID.
            event_intent.remember_from_request(request)

    if limited:
        signup_form = CrushSignupForm(request.POST)
        add_rate_limited_error(
            signup_form,
            _("Too many signup attempts. Please try again in %(wait)s.")
            % {
                "wait": humanize_wait_seconds(
                    getattr(request, "limited_retry_after", 3600)
                )
            },
        )
        status_code = 429
    elif request.method == "POST":
        signup_form = CrushSignupForm(request.POST)
        bot_reason = signup_form.bot_signal()
        if bot_reason:
            email = (request.POST.get("email") or "").strip().lower()
            logger.warning(
                "[SIGNUP-BOT] blocked reason=%s email_domain=%s",
                bot_reason,
                email.rpartition("@")[2][:100] or "-",
            )
        if bot_reason == "honeypot":
            # Look exactly like a successful signup, so the bot has nothing to
            # learn from - but create no account and send no email.
            return redirect("account_email_verification_sent")
        if bot_reason:
            # The timing check can catch a person too (a page opened before a
            # deploy, a tab left open overnight): ask them to submit again on
            # the re-rendered form, which carries a fresh token.
            signup_form.add_error(
                None,
                _(
                    "Sorry, we couldn't create your account just now. "
                    "Please check your details and press Create Account again."
                ),
            )
        elif signup_form.is_valid():
            try:
                # Allauth's save() method handles EmailAddress creation automatically
                # This will raise IntegrityError if email/username already exists
                user = signup_form.save(request)
                # The verification link may open in another browser: keep the
                # event for this user until they log in there.
                event_intent.persist_for_user(request, user)

                messages.success(
                    request,
                    _("Account created! Check your email and complete your profile."),
                )

                # Hand off to allauth's complete_signup so ACCOUNT_EMAIL_VERIFICATION
                # is honored: in "mandatory" mode allauth renders the verification-sent
                # page and does NOT log the user in until they confirm their email.
                from allauth.account import app_settings as allauth_account_settings
                from allauth.account.utils import complete_signup

                pending_gift_code = request.session.get("pending_gift_code")
                if pending_gift_code:
                    success_url = reverse(
                        "crush_lu:gift_claim", kwargs={"gift_code": pending_gift_code}
                    )
                else:
                    success_url = reverse("crush_lu:onboarding_entry")

                return complete_signup(
                    request,
                    user,
                    allauth_account_settings.EMAIL_VERIFICATION,
                    success_url,
                )

            except Exception as e:
                # Handle duplicate email/username errors
                logger.error(f"❌ Signup failed for email: {e}", exc_info=True)

                # Check if it's a duplicate email error
                error_msg = str(e).lower()
                if (
                    "unique" in error_msg
                    or "duplicate" in error_msg
                    or "already exists" in error_msg
                ):
                    messages.error(
                        request,
                        _(
                            "An account with this email already exists. "
                            "Please login or use a different email."
                        ),
                    )
                else:
                    messages.error(
                        request,
                        _(
                            "An error occurred while creating your account. "
                            "Please try again."
                        ),
                    )

    context = {
        "signup_form": signup_form,
        "login_form": login_form,
        "mode": "signup",
        "signup_intent": event_intent.current(request),
    }
    response = render(request, "crush_lu/auth.html", context, status=status_code)
    if status_code == 429:
        response["Retry-After"] = str(getattr(request, "limited_retry_after", 3600))
    return response


# Match allauth's per-address confirm_email limiter (the send goes through
# it), so the button never re-enables while a retry would silently not send.
RESEND_VERIFICATION_COOLDOWN_SECONDS = getattr(
    settings, "ACCOUNT_EMAIL_CONFIRMATION_COOLDOWN", 3 * 60
)


def _email_digest(email):
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def claim_resend_cooldown(email, force=False):
    """Claim the resend cooldown for ``email`` (#1059).

    ``cache.add`` is atomic, so of two overlapping POSTs (a double-click
    during the synchronous send) only one gets to send. Keyed on the
    normalised address, not the session: a corrected address is not held
    back by the typo's cooldown, and rotating cookies does not reset it.
    ``force`` records a send that already happened (the social pre_login
    hold). ``None`` means the cache backend swallowed an error: fail open
    like ``_may_ask_sumup``; the 3/h IP limit and allauth's per-address
    limiter still bound the sends. The claim is taken before the address
    is looked up (so the response cannot reveal whether it exists): anyone
    can therefore hold back a resend to an address for one cooldown by
    posting it first, a small cost bounded by the 3/h IP limit.
    """
    key = _resend_cooldown_key(email)
    until = int(timezone.now().timestamp()) + RESEND_VERIFICATION_COOLDOWN_SECONDS
    if force:
        cache.set(key, until, RESEND_VERIFICATION_COOLDOWN_SECONDS)
        return True
    return cache.add(key, until, RESEND_VERIFICATION_COOLDOWN_SECONDS) is not False


def _resend_cooldown_key(email):
    return f"crush:resend-verification:{_email_digest(email)}"


def resend_cooldown_until(email):
    """Unix time the address's cooldown ends, or ``None`` if unknown/expired.

    The claim stores its own deadline, so a session that lost the claim to
    another one (or to a reload) can still show the real countdown.
    """
    until = cache.get(_resend_cooldown_key(email))
    now = int(timezone.now().timestamp())
    if (
        isinstance(until, int)
        and now < until <= now + RESEND_VERIFICATION_COOLDOWN_SECONDS
    ):
        return until
    return None


def start_resend_cooldown_display(request, email, until=None):
    """Session copy of the cooldown, only for the page's countdown."""
    request.session["resend_verification_cooldown_until"] = (
        until or int(timezone.now().timestamp()) + RESEND_VERIFICATION_COOLDOWN_SECONDS
    )
    request.session["resend_verification_cooldown_hash"] = _email_digest(email)


# How long the social pre_login hold may rewrite its account's address. The
# session itself lives for weeks; a shared device must not inherit this.
SOCIAL_ADDRESS_REWRITE_WINDOW_SECONDS = getattr(
    settings, "CRUSH_SOCIAL_ADDRESS_REWRITE_WINDOW_SECONDS", 30 * 60
)


def _drop_social_hold(request):
    request.session.pop("pending_verification_user_id", None)
    request.session.pop("pending_verification_user_id_at", None)


def _held_social_user_id(request):
    """The social pre_login hold's user id, only while it still owns the
    session's pending address (an unverified row of that user). A stale id
    (another signup or login in the same browser since) is dropped, so it
    can never rewrite a different account than the one being verified.
    So is one older than SOCIAL_ADDRESS_REWRITE_WINDOW_SECONDS, or without
    an issued-at (a hold that was already used is cleared)."""
    from allauth.account.models import EmailAddress

    user_id = request.session.get("pending_verification_user_id")
    if not user_id:
        return None
    issued_at = request.session.get("pending_verification_user_id_at")
    age = timezone.now().timestamp() - (issued_at or 0)
    if not issued_at or not 0 <= age <= SOCIAL_ADDRESS_REWRITE_WINDOW_SECONDS:
        _drop_social_hold(request)
        return None
    email = request.session.get("pending_verification_email") or ""
    if EmailAddress.objects.filter(
        user_id=user_id, email__iexact=email, verified=False
    ).exists():
        return user_id
    _drop_social_hold(request)
    return None


def _replace_pending_social_address(request, typed_email):
    """Swap a held social account's unverified address for ``typed_email``.

    Only for the account the social pre_login hold stashed in this session
    (the visitor just proved the provider login), and only while it has no
    verified address. The old row is deleted rather than edited: HMAC
    confirmation keys sign the row's pk, so an edited row would let the
    link already mailed to the typo confirm the corrected address. An
    address another account uses is skipped silently, so the caller's
    response stays identical (ACCOUNT_UNIQUE_EMAIL, no enumeration).
    """
    from allauth.account.models import EmailAddress
    from django.contrib.auth.models import User
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    user_id = _held_social_user_id(request)
    if not user_id:
        return None
    # Stored lower-case like the signup form (forms.py): allauth lowercases
    # login and reset input and then matches exactly.
    typed_email = typed_email.strip().lower()
    try:
        validate_email(typed_email)
    except ValidationError:
        return None
    # validate_email allows 320 characters; the columns are varchar(254), so
    # a longer address would raise DataError (a 500) on Postgres at the save.
    if len(typed_email) > min(
        User._meta.get_field("email").max_length,
        EmailAddress._meta.get_field("email").max_length,
    ):
        return None
    session_email = (request.session.get("pending_verification_email") or "").lower()
    with transaction.atomic():
        # EmailAddress before User: allauth's confirmation writes the address
        # row and then the user, so the opposite order could deadlock on
        # Postgres when the old link is confirmed mid-correction (#1116).
        rows = list(
            EmailAddress.objects.select_for_update()
            .filter(user_id=user_id)
            .order_by("pk")
        )
        user = User.objects.select_for_update().filter(pk=user_id).first()
        if user is None or any(row.verified for row in rows):
            return None
        pending = [row for row in rows if not row.verified]
        if any(row.email.lower() == typed_email for row in pending):
            return None
        # Only the held row (the address this session was sent to) goes; any
        # other unverified row of the account is not the visitor's to drop.
        held_rows = [row for row in pending if row.email.lower() == session_email]
        if not held_rows:
            return None
        taken = (
            EmailAddress.objects.filter(email__iexact=typed_email)
            .exclude(user=user)
            .exists()
            or User.objects.filter(email__iexact=typed_email)
            .exclude(pk=user.pk)
            .exists()
        )
        if taken:
            return None
        held_pks = [row.pk for row in held_rows]
        EmailAddress.objects.filter(pk__in=held_pks).delete()
        keeps_primary = any(row.primary for row in rows if row.pk not in held_pks)
        user.email = typed_email
        user.save(update_fields=["email"])
        address = EmailAddress.objects.create(
            user=user, email=typed_email, primary=not keeps_primary, verified=False
        )
    # One rewrite per provider login: the authorization is spent.
    _drop_social_hold(request)
    return address


@require_http_methods(["POST"])
@ratelimit(
    key="ip",
    rate="3/h",
    method="POST",
    rate_limited_template="crush_lu/rate_limited.html",
)
def resend_verification_email(request):
    """Re-send the email-verification link for a pending signup.

    The user is not yet logged in (mandatory mode blocks login until the email
    is verified), so we cannot use allauth's built-in email-management page
    which requires authentication. Always returns the same generic message so
    we don't leak whether an account exists for a given address.

    The target email normally comes from the session key set when the user
    signed up (or last tried to log in unverified). That session can be
    empty -- a different device, or cookies cleared -- so this also accepts
    an ``email`` POST field from the visible form the template shows in that
    case. A per-address cooldown (``claim_resend_cooldown``, separate from
    the hourly IP rate limit above, which guards against abuse) stops a
    re-send on every reload/back-button; the response stays identical
    either way. For a social account held by pre_login, a typed address
    replaces the account's unverified one (#1059).
    """
    from allauth.account.models import EmailAddress

    # A typed address wins over the session one, so a member who mistyped
    # can correct it from the page's "Use a different address" field.
    typed = (request.POST.get("email") or "").strip()
    email = typed or request.session.get("pending_verification_email")

    if email and not claim_resend_cooldown(email):
        # Another session (or an earlier click) already holds this address's
        # cooldown, so nothing is sent -- but this page must still keep the
        # address and count down, or the button stays live while every
        # submit is silently dropped and burns the 3/h IP limit (#1116).
        held = _held_social_user_id(request) if typed else None
        held_email = request.session.get("pending_verification_email")
        if not held or (held_email and typed.lower() == held_email.lower()):
            request.session["pending_verification_email"] = email
            until = resend_cooldown_until(email)
            if until:
                start_resend_cooldown_display(request, email, until=until)
    elif email:
        held = _held_social_user_id(request) if typed else None
        held_email = request.session.get("pending_verification_email")
        email_address = (
            _replace_pending_social_address(request, typed) if typed else None
        )
        # A rejected correction (invalid, or another account's address)
        # keeps the session bound to the held account, so a later available
        # address can still repair it; the response below stays identical.
        keep_held_binding = bool(held) and email_address is None
        if email_address is None:
            email_address = EmailAddress.objects.filter(
                email__iexact=email, verified=False
            ).first()
        if email_address:
            # The response must not differ between a known and an unknown
            # address. A mail failure here would otherwise surface as an error
            # only for existing accounts, so it is logged and swallowed.
            # allauth's rate-limited send: a per-address confirm_email
            # cooldown, so rotating cookies or source IPs can't flood a
            # pending address through this public endpoint.
            from allauth.account.internal.flows.email_verification import (
                send_verification_email_to_address,
            )

            try:
                send_verification_email_to_address(request, email_address)
                logger.info("Resent verification email")
            except Exception:
                logger.exception("Resending the verification email failed")
        # Remember the address so this page can mask it and keep offering
        # resend without needing the visitor to retype it.
        if keep_held_binding:
            # The generic resend above may have re-stashed the typed address
            # (email_confirmation_sent signal), so restore the hold.
            request.session["pending_verification_email"] = held_email
            request.session["pending_verification_user_id"] = held
            # Retyping the held address itself resent to it and claimed its
            # cooldown, so the page's countdown must start for it too.
            if held_email and typed.lower() == held_email.lower():
                start_resend_cooldown_display(request, held_email)
        else:
            request.session["pending_verification_email"] = email
            _held_social_user_id(request)
            # Only for the address the page now shows: a rejected typed
            # address must not disable resend for the restored one.
            start_resend_cooldown_display(request, email)

    messages.success(
        request,
        _(
            "If an unverified account exists for that address, "
            "a new verification link has been sent."
        ),
    )
    return redirect("account_email_verification_sent")


def _iso_or_none(value):
    return value.isoformat() if value else None


def _export_connect_membership(membership):
    """Every membership field except ACCOUNT_EXPORT_CONNECT_MEMBERSHIP_EXCLUDED.

    Prompts and selections are exported by their readable text, never by id.
    """
    import datetime

    from django.db import models as dj_models

    block = {}
    for field in membership._meta.concrete_fields:
        if field.name in ACCOUNT_EXPORT_CONNECT_MEMBERSHIP_EXCLUDED:
            continue
        value = getattr(membership, field.name)
        if isinstance(field, dj_models.ForeignKey):
            value = getattr(value, "text", None) if value is not None else None
        elif isinstance(value, (datetime.datetime, datetime.date)):
            value = value.isoformat()
        block[field.name] = value
    for field in membership._meta.many_to_many:
        block[field.name] = [
            item.label for item in getattr(membership, field.name).all()
        ]
    return block


def _export_member_activity(user):
    """The member's own activity across Connect, sparks, gifts, payments,
    referrals, safety tools and the event lobby (GDPR Art. 15/20, #1194).

    One rule throughout: the member's own content, dates and status are
    exported; the other person's identity never is (no name, email, id or
    pseudonym), because a request, block, report or "we met" signal names
    someone else. Received sparks and meet signals stay out (the sender is
    secret until revealed), as do reports made about the member, staff notes
    and resolutions, payment-provider ids and responses, gift codes (bearer
    credentials), media files and Connect card guesses (they encode the other
    person's private answers).
    """
    from django.apps import apps

    def model(name):
        return apps.get_model("crush_lu", name)

    def display(row, field):
        """Readable label for a choices field, the raw value otherwise."""
        value = getattr(row, field)
        if not value:
            return None
        label = getattr(row, f"get_{field}_display", None)
        return str(label()) if label else value

    activity = {}

    # Crush Connect
    membership = model("CrushConnectMembership").objects.filter(user=user).first()
    requests = (
        model("ConnectWeeklyRequest")
        .objects.filter(Q(requester=user) | Q(recipient=user))
        .order_by("sent_at", "pk")
    )
    cards = (
        model("ConnectCycleCard")
        .objects.filter(session__user=user)
        .order_by("generated_date", "day_number", "card_index", "pk")
    )
    chats = list(
        model("ConnectTemporaryChat")
        .objects.filter(Q(participant_1=user) | Q(participant_2=user))
        .order_by("created_at", "pk")
    )
    own_messages = {}
    for message in (
        model("ConnectChatMessage")
        .objects.filter(chat__in=chats, sender=user)
        .order_by("sent_at", "pk")
    ):
        own_messages.setdefault(message.chat_id, []).append(
            {"text": message.message, "sent_at": _iso_or_none(message.sent_at)}
        )
    coffee_dates = (
        model("ConnectCoffeeDate")
        .objects.filter(chat__in=chats)
        .select_related("chat", "venue_location")
        .order_by("proposed_date", "pk")
    )
    sessions = (
        model("ConnectWeekSession")
        .objects.filter(user=user)
        .order_by("started_at", "pk")
    )
    waitlist = model("CrushConnectWaitlist").objects.filter(user=user).first()
    feedback = (
        model("ConnectCycleFeedback")
        .objects.filter(user=user)
        .select_related("session")
        .order_by("created_at", "pk")
    )
    activity["crush_connect"] = {
        "membership": _export_connect_membership(membership) if membership else None,
        # Beta waitlist and its out-of-band payment, which creates no
        # PaymentTransaction. ``confirmed_by`` (staff identity) stays out.
        "waitlist": (
            {
                "joined_at": _iso_or_none(waitlist.joined_at),
                "notification_preference": waitlist.notification_preference,
                "selected_as_tester": waitlist.selected_as_tester,
                "selected_at": _iso_or_none(waitlist.selected_at),
                "payment_confirmed": waitlist.payment_confirmed,
                "payment_date": _iso_or_none(waitlist.payment_date),
                "beta_invited_at": _iso_or_none(waitlist.beta_invited_at),
                "beta_invite_wave": waitlist.beta_invite_wave,
            }
            if waitlist
            else None
        ),
        # Coach picks presented to the member and their own answer. Picks in
        # which they were someone else's candidate, the candidate, the coach
        # and the coach's note (it describes the candidate) stay out.
        "coach_picks": [
            {
                "status": display(pick, "status"),
                "created_at": _iso_or_none(pick.created_at),
                "responded_at": _iso_or_none(pick.responded_at),
            }
            for pick in model("ConnectCoachPick")
            .objects.filter(member=user)
            .order_by("created_at", "pk")
        ],
        # Each Connect week the member ran, even one that produced no cards.
        # ``compatibility_highlight_user`` names another member, so it stays out.
        "sessions": [
            {
                "started_at": _iso_or_none(session.started_at),
                "current_day": session.current_day_number,
                "status": display(session, "status"),
                "review_open": session.is_review_open,
                "review_opened_at": _iso_or_none(session.review_opened_at),
                "review_expires_at": _iso_or_none(session.review_expires_at),
                "completed_at": _iso_or_none(session.completed_at),
            }
            for session in sessions
        ],
        # The member's own end-of-week answers, keyed by their week only.
        "cycle_feedback": [
            {
                "week_started_at": _iso_or_none(row.session.started_at),
                "sentiment": display(row, "sentiment"),
                "match_quality": display(row, "match_quality"),
                "comment": row.comment or None,
                "dismissed": row.dismissed,
                "created_at": _iso_or_none(row.created_at),
            }
            for row in feedback
        ],
        "requests": [
            {
                "direction": "sent" if r.requester_id == user.id else "received",
                "status": display(r, "status"),
                # Only the member's own message: a received one is the
                # sender's words.
                "your_message": (
                    r.message or None if r.requester_id == user.id else None
                ),
                "sent_at": _iso_or_none(r.sent_at),
                "expires_at": _iso_or_none(r.expires_at),
                "responded_at": _iso_or_none(r.responded_at),
            }
            for r in requests
        ],
        "cards": [
            {
                "day": card.day_number,
                "card": card.card_index,
                "generated_date": _iso_or_none(card.generated_date),
                # Exact presentation time (drives the repeat-candidate
                # cooldown); null on legacy cards.
                "generated_at": _iso_or_none(card.generated_at),
                "completed": card.is_completed,
                "completed_at": _iso_or_none(card.completed_at),
                "expired": card.is_expired,
            }
            for card in cards
        ],
        "chats": [
            {
                "status": display(chat, "status"),
                "created_at": _iso_or_none(chat.created_at),
                "expires_at": _iso_or_none(chat.expires_at),
                "closed_at": _iso_or_none(chat.closed_at),
                "close_reason": chat.close_reason or None,
                "messages_you_sent": own_messages.get(chat.pk, []),
            }
            for chat in chats
        ],
        "coffee_dates": [
            {
                "proposed_by_you": coffee.proposer_id == user.id,
                # A curated venue's address lives on the venue (the custom
                # address is cleared when one is picked), as in the chat UI.
                "venue": (
                    coffee.venue_location.name
                    if coffee.venue_location_id
                    else coffee.custom_venue_name or None
                ),
                "venue_address": (
                    coffee.venue_location.address or None
                    if coffee.venue_location_id
                    else coffee.custom_venue_address or None
                ),
                "date": _iso_or_none(coffee.proposed_date),
                "time_slot": coffee.proposed_time_slot or None,
                "status": display(coffee, "status"),
                "you_confirmed_at": _iso_or_none(
                    coffee.participant_1_confirmed_at
                    if coffee.chat.participant_1_id == user.id
                    else coffee.participant_2_confirmed_at
                ),
                "meeting_confirmed_at": _iso_or_none(coffee.meeting_confirmed_at),
            }
            for coffee in coffee_dates
        ],
    }

    # Sparks and journey gifts the member sent (their own text).
    activity["sparks_sent"] = [
        {
            "event": spark.event.title if spark.event_id else None,
            "status": display(spark, "status"),
            "your_description": spark.sender_description or None,
            "your_message": spark.sender_message or None,
            "revealed_to_recipient": spark.is_sender_revealed,
            "revealed_at": _iso_or_none(spark.revealed_at),
            "created_at": _iso_or_none(spark.created_at),
            # Lifecycle steps only; which coach took it on stays out.
            "coach_assigned_at": _iso_or_none(spark.coach_assigned_at),
            "journey_created_at": _iso_or_none(spark.journey_created_at),
            "delivered_at": _iso_or_none(spark.delivered_at),
            "completed_at": _iso_or_none(spark.completed_at),
            "expires_at": _iso_or_none(spark.expires_at),
        }
        for spark in model("CrushSpark")
        .objects.filter(sender=user)
        .select_related("event")
        .order_by("created_at", "pk")
    ]
    activity["journey_gifts_sent"] = [
        {
            "status": display(gift, "status"),
            "your_message": gift.sender_message or None,
            "date_first_met": _iso_or_none(gift.date_first_met),
            "location_first_met": gift.location_first_met or None,
            "claimed": gift.claimed_by_id is not None,
            "created_at": _iso_or_none(gift.created_at),
            "expires_at": _iso_or_none(gift.expires_at),
            "claimed_at": _iso_or_none(gift.claimed_at),
        }
        for gift in model("JourneyGift")
        .objects.filter(sender=user)
        .order_by("created_at", "pk")
    ]

    # Payments and Premium. No card data is stored, so none can be exported.
    # Ownership follows views_payments._payment_owner_ids (``bought_by`` is
    # ``owner_id()`` as a filter): the buyer stamped at checkout creation, not
    # ``user``, which is the staff account on a staff-opened checkout, and not
    # the registration alone, whose deletion SET_NULLs the link.
    def payment_event(payment):
        # ``event`` is stamped only once a payment is paid or refunded; until
        # then the registration still names it.
        if payment.event_id:
            return payment.event.title
        if payment.event_registration_id:
            return payment.event_registration.event.title
        return None

    activity["payments"] = [
        {
            "reference": payment.transaction_reference,
            "provider": display(payment, "provider"),
            "amount": str(payment.amount),
            "currency": payment.currency,
            "status": display(payment, "status"),
            "purpose": display(payment, "purpose"),
            "event": payment_event(payment),
            "created_at": _iso_or_none(payment.created_at),
            "paid_at": _iso_or_none(payment.paid_at),
        }
        for payment in model("PaymentTransaction")
        .objects.bought_by(user)
        .select_related("event", "event_registration__event")
        .order_by("created_at", "pk")
    ]
    activity["premium_memberships"] = [
        {
            "status": display(premium, "status"),
            "payment_confirmed": premium.payment_confirmed,
            "payment_date": _iso_or_none(premium.payment_date),
            # One-time onboarding fee in this membership's checkout; above zero
            # includes a coach review session (null: none recorded).
            "onboarding_fee": (
                str(premium.onboarding_fee)
                if premium.onboarding_fee is not None
                else None
            ),
            # Billing period: when Premium renews or ends, and whether the
            # member cancelled the renewal (null: never expires).
            "current_period_end": _iso_or_none(premium.current_period_end),
            "cancel_at_period_end": premium.cancel_at_period_end,
            # When an active membership was ended (null: never ended).
            "ended_at": _iso_or_none(premium.ended_at),
            "coach": (
                premium.coach.user.first_name or None if premium.coach_id else None
            ),
            "created_at": _iso_or_none(premium.created_at),
        }
        for premium in model("PremiumMembership")
        .objects.filter(user=user)
        .select_related("coach__user")
        .order_by("created_at", "pk")
    ]

    # Referrals: the member's own arrivals (an account merge can leave
    # several), and people they referred (counts and dates only, never who).
    activity["referrals"] = {
        # The member's own shareable codes (``referrer`` is their profile).
        "your_codes": [
            {
                "code": code.code,
                "active": code.is_active,
                "created_at": _iso_or_none(code.created_at),
                "last_used_at": _iso_or_none(code.last_used_at),
            }
            for code in model("ReferralCode")
            .objects.filter(referrer__user=user)
            .order_by("created_at", "pk")
        ],
        "you_were_referred": [
            {
                "status": display(arrival, "status"),
                "landing_path": arrival.landing_path or None,
                "ip_address": arrival.ip_address or None,
                "user_agent": arrival.user_agent or None,
                "created_at": _iso_or_none(arrival.created_at),
                "converted_at": _iso_or_none(arrival.converted_at),
            }
            for arrival in model("ReferralAttribution")
            .objects.filter(referred_user=user)
            .order_by("created_at", "pk")
        ],
        "people_you_referred": [
            {
                "status": display(row, "status"),
                "created_at": _iso_or_none(row.created_at),
                "converted_at": _iso_or_none(row.converted_at),
                "reward_points": row.reward_points,
                "reward_applied": row.reward_applied,
                "reward_applied_at": _iso_or_none(row.reward_applied_at),
            }
            # ``referrer`` is the referrer's CrushProfile, not the User.
            for row in model("ReferralAttribution")
            .objects.filter(referrer__user=user)
            .order_by("created_at", "pk")
        ],
    }

    # Safety tools the member used. Who they blocked or reported stays out,
    # as do staff handling and resolution notes.
    activity["safety"] = {
        "blocks_made": [
            {
                "reason": display(block, "reason"),
                "created_at": _iso_or_none(block.created_at),
            }
            for block in model("UserBlock")
            .objects.filter(blocker=user)
            .order_by("created_at", "pk")
        ],
        "reports_made": [
            {
                "reason": display(report, "reason"),
                "details": report.details or None,
                "source": report.source or None,
                "status": display(report, "status"),
                "created_at": _iso_or_none(report.created_at),
                "handled_at": _iso_or_none(report.handled_at),
            }
            for report in model("UserReport")
            .objects.filter(reporter=user)
            .order_by("created_at", "pk")
        ],
        "connect_reports_made": [
            {
                "reason": report.reason or None,
                "details": report.details or None,
                "status": display(report, "status"),
                "created_at": _iso_or_none(report.created_at),
                "reviewed_at": _iso_or_none(report.reviewed_at),
            }
            for report in model("ConnectReport")
            .objects.filter(reporter=user)
            .order_by("created_at", "pk")
        ],
    }

    # Event lobby: signals and confirmations the member sent, and active
    # encounters. Received signals stay secret until mutual; an encounter
    # under review is hidden in the app, so it stays out here too.
    activity["event_lobby"] = {
        # Lobbies the member entered: event and admission time only (no
        # lobby handle or internal ids).
        "lobbies_joined": [
            {
                "event": participation.event.title,
                "joined_at": _iso_or_none(participation.joined_at),
            }
            for participation in model("EventLobbyParticipation")
            .objects.filter(user=user)
            .select_related("event")
            .order_by("joined_at", "pk")
        ],
        "meet_signals_sent": [
            {
                "event": signal.event.title,
                "created_at": _iso_or_none(signal.created_at),
                "mutual": signal.mutual_revealed_at is not None,
                "mutual_revealed_at": _iso_or_none(signal.mutual_revealed_at),
            }
            for signal in model("EventMeetSignal")
            .objects.filter(sender=user)
            .select_related("event")
            .order_by("created_at", "pk")
        ],
        "meetings_you_confirmed": [
            {
                "event": confirmation.event.title,
                "created_at": _iso_or_none(confirmation.created_at),
            }
            for confirmation in model("EventMeetingConfirmation")
            .objects.filter(confirmer=user)
            .select_related("event")
            .order_by("created_at", "pk")
        ],
        # ``created_from_event`` is internal audit provenance that is never
        # shown to members, so an encounter exports its date only.
        "confirmed_encounters": [
            {"created_at": _iso_or_none(encounter.created_at)}
            for encounter in model("ConfirmedEncounter")
            .objects.filter(Q(user_low=user) | Q(user_high=user), status="active")
            .order_by("created_at", "pk")
        ],
        # Removal requests the member made (their reason and text). Requests
        # about them, reviewer identities and resolution notes stay out.
        "removal_requests_you_made": [
            {
                "reason": display(request, "reason"),
                "details": request.details or None,
                "status": display(request, "status"),
                "requested_at": _iso_or_none(request.requested_at),
                "reviewed_at": _iso_or_none(request.reviewed_at),
            }
            for request in model("ConfirmedEncounterRemovalRequest")
            .objects.filter(requested_by=user)
            .order_by("requested_at", "pk")
        ],
    }

    # Connect real-person check: what the member took part in. The coach's
    # checklist and notes, who the coach was, and any staff decision stay out
    # (ACCOUNT_EXPORT_REAL_PERSON_CHECK_EXCLUDED).
    checks = model("ConnectRealPersonCheck").objects.filter(profile__user=user)
    badge = (
        model("ConnectRealPersonBadge")
        .objects.select_related("profile__user")
        .filter(profile__user=user)
        .first()
    )
    activity["real_person_check"] = {
        "passed_checks": [
            {
                "medium": display(check, "medium"),
                "decided_at": _iso_or_none(check.decided_at),
            }
            for check in checks.filter(status="passed").order_by("decided_at", "pk")
        ],
        "declined_checks": [
            {"decided_at": _iso_or_none(check.decided_at)}
            for check in checks.filter(status="declined").order_by("decided_at", "pk")
        ],
        "open_checks": [
            {"claimed_at": _iso_or_none(check.claimed_at)}
            for check in checks.filter(status="open").order_by("claimed_at", "pk")
        ],
        # What the member told a coach about being reached (their own answer).
        "contact_answers": [
            {
                "contact_preference": display(check, "contact_preference"),
                "contact_availability": list(check.contact_availability or []),
                "contact_answered_at": _iso_or_none(check.contact_answered_at),
            }
            for check in checks.filter(contact_answered_at__isnull=False).order_by(
                "contact_answered_at", "pk"
            )
        ],
        "badge": (
            {
                "medium": display(badge, "medium"),
                "granted_at": _iso_or_none(badge.granted_at),
                # Whether other members see it right now (flags, validity and
                # an in-person badge taking precedence all apply).
                "shown_now": badge.profile.public_verification.kind
                in ("video", "voice"),
            }
            if badge
            else None
        ),
    }
    return activity


@crush_login_required
def export_user_data(request):
    """
    GDPR Article 20 - Data Portability.
    Export all user's personal data as a JSON file download.

    Accounts merged into this one (``AccountMerge``, followed through chains)
    each get their own block under ``merged_accounts``, built by the same
    ``_export_account`` with the same rules, relative to that account: the
    merge leaves memberships, payments and the Connect, spark, gift, safety
    and lobby rows on the deactivated duplicate, which can no longer sign in
    to download them. A separate block rather than one merged list keeps the
    one-per-account sections (Connect membership, waitlist, consent) whole and
    says which account each row was recorded on.
    """
    from crush_lu.models import AccountMerge

    user = request.user
    data = {"export_date": timezone.now().isoformat()}
    data.update(_export_account(user))
    merged = [
        {"merged_at": _iso_or_none(merge.merged_at), **_export_account(merge.duplicate)}
        for merge in AccountMerge.merged_duplicates(user.pk)
    ]
    if merged:
        data["merged_accounts"] = merged

    response = HttpResponse(
        json.dumps(data, indent=2, ensure_ascii=False),
        content_type="application/json",
    )
    response["Content-Disposition"] = (
        f'attachment; filename="crush_lu_data_{user.id}.json"'
    )
    return response


def _export_account(user):
    """Everything the export holds for one account (see ``export_user_data``)."""
    from crush_lu.models import (
        AndroidAppDevice,
        CrushCoach,
        EventFeedback,
        IOSAppDevice,
        JourneyProgress,
        PushSubscription,
        PWADeviceInstallation,
    )
    from crush_lu.models.crush_connect_questions import MemberGateQuestion
    from crush_lu.models.event_polls import EventPollSuggestion, EventPollVote
    from crush_lu.models.profiles import UserDataConsent
    from hub.models import HubProfile, HubRequest, HubTimelineEvent

    data = {
        "account": {
            "email": user.email,
            "username": user.username,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "date_joined": user.date_joined.isoformat(),
            "last_login": user.last_login.isoformat() if user.last_login else None,
        },
    }

    # Profile data
    if hasattr(user, "crushprofile"):
        profile = user.crushprofile
        data["profile"] = {
            "display_name": profile.display_name,
            "gender": profile.gender,
            "date_of_birth": (
                str(profile.date_of_birth) if profile.date_of_birth else None
            ),
            "phone_number": profile.phone_number or None,
            "phone_verified": profile.phone_verified,
            "location": profile.location or None,
            "bio": profile.bio,
            # Legacy free-text field (deprecated for Event Identity members).
            "interests": profile.interests,
            # Current curated selections, by readable name (all of them), and
            # the up-to-three highlighted ones resolved from their opaque ids.
            "interests_selected": [
                interest.label for interest in profile.interests_new.all()
            ],
            "qualities": [trait.label for trait in profile.qualities.all()],
            "defects": [trait.label for trait in profile.defects.all()],
            "sought_qualities": [
                trait.label for trait in profile.sought_qualities.all()
            ],
            "ask_me_about": [
                interest.label for interest in profile.ask_me_about_interests
            ],
            "event_vibe": profile.event_vibe,
            "event_languages": profile.event_languages,
            "preferred_age_min": profile.preferred_age_min,
            "preferred_age_max": profile.preferred_age_max,
            "preferred_genders": profile.preferred_genders,
            "preferred_language": profile.preferred_language,
            "show_full_name": profile.show_full_name,
            "show_exact_age": profile.show_exact_age,
            "completion_status": profile.completion_status,
            "verification_status": profile.verification_status,
            "membership_tier": profile.membership_tier,
            "referral_points": profile.referral_points,
            "is_community_supporter": profile.is_community_supporter,
            # Autosave stores newer bio/gender/trait values only here until the
            # form is submitted, so it is member-authored data.
            "draft_data": profile.draft_data or None,
            "verification_method": profile.verification_method,
            "submitted_for_verification_at": _iso_or_none(
                profile.submitted_for_verification_at
            ),
            "intent_probe": profile.get_intent_probe_display() or None,
            "first_step_preference": profile.get_first_step_preference_display(),
            "astro_enabled": profile.astro_enabled,
            "phone_verified_at": _iso_or_none(profile.phone_verified_at),
            "not_on_whatsapp": profile.not_on_whatsapp,
            "photo_verified_at": _iso_or_none(profile.photo_verified_at),
            "photo_review_status": profile.photo_review_status,
            "photo_reviewed_at": _iso_or_none(profile.photo_reviewed_at),
            "language_explicitly_set": profile.language_explicitly_set,
            "show_photo_on_wallet": profile.show_photo_on_wallet,
            "is_approved": profile.is_approved,
            "is_active": profile.is_active,
            "approved_at": _iso_or_none(profile.approved_at),
            "on_break_at": _iso_or_none(profile.on_break_at),
            "assigned_coach": (
                profile.assigned_coach.user.first_name
                if profile.assigned_coach_id
                else None
            ),
            "assigned_coach_at": _iso_or_none(profile.assigned_coach_at),
            "updated_at": _iso_or_none(profile.updated_at),
            "photos_uploaded": sum(
                1
                for photo in (profile.photo_1, profile.photo_2, profile.photo_3)
                if photo
            ),
            "created_at": (
                profile.created_at.isoformat()
                if hasattr(profile, "created_at") and profile.created_at
                else None
            ),
        }
        # Deliberately NOT exported: credentials and internal identifiers
        # (apple_auth_token, phone_verification_uid, wallet/outlook ids, photo
        # storage keys, draft_data) and staff-side photo review notes.

    # Profiles held by the other platforms on the same account (no tokens).
    other_platforms = {}
    hub_profile = HubProfile.objects.filter(user=user).first()
    if hub_profile is not None:
        other_platforms["hub"] = {
            "organization": hub_profile.organization,
            "primary_contact": hub_profile.primary_contact,
            "phone": hub_profile.phone,
            "created_at": hub_profile.created_at.isoformat(),
        }
    from power_up.pixel_war.models import Pixel, PixelHistory, UserPixelStats

    pixel_stats = list(
        UserPixelStats.objects.filter(user=user).values(
            "canvas_id", "total_pixels_placed", "last_pixel_placed", "created_at"
        )
    )
    pixel_history = list(
        PixelHistory.objects.filter(placed_by=user)
        .order_by("placed_at")
        .values("canvas_id", "x", "y", "color", "placed_at")
    )
    pixels = list(
        Pixel.objects.filter(placed_by=user)
        .order_by("placed_at")
        .values("canvas_id", "x", "y", "color", "placed_at")
    )
    if pixel_stats or pixel_history or pixels:
        other_platforms.setdefault("power_up", {})["pixel_canvas"] = {
            "stats": [
                {
                    **row,
                    "last_pixel_placed": _iso_or_none(row["last_pixel_placed"]),
                    "created_at": _iso_or_none(row["created_at"]),
                }
                for row in pixel_stats
            ],
            "placements": [
                {**row, "placed_at": _iso_or_none(row["placed_at"])}
                for row in pixel_history
            ],
            "current_pixels": [
                {**row, "placed_at": _iso_or_none(row["placed_at"])} for row in pixels
            ],
        }
    for key, legacy_rows in _export_legacy_user_tables(user).items():
        other_platforms.setdefault(key, {})["records"] = legacy_rows
    hub_requests = list(HubRequest.objects.filter(user=user).order_by("created_at"))
    if hub_requests:
        other_platforms.setdefault("hub", {})["requests"] = [
            {
                "subject": r.subject,
                "summary": r.summary,
                "category": r.category,
                "status": r.status,
                "priority": r.priority,
                "created_at": _iso_or_none(r.created_at),
                "updated_at": _iso_or_none(r.updated_at),
            }
            for r in hub_requests
        ]
    hub_events = list(
        HubTimelineEvent.objects.filter(user=user).order_by("occurred_at")
    )
    if hub_events:
        other_platforms.setdefault("hub", {})["timeline"] = [
            {
                "kind": e.kind,
                "title": e.title,
                "body": e.body,
                "occurred_at": _iso_or_none(e.occurred_at),
            }
            for e in hub_events
        ]
    if other_platforms:
        data["other_platforms"] = other_platforms

    # Coach record (staff members only).
    coach = CrushCoach.objects.filter(user=user).first()
    if coach is not None:
        data["coach_profile"] = {
            "bio": coach.bio,
            "bio_en": coach.bio_en,
            "bio_de": coach.bio_de,
            "bio_fr": coach.bio_fr,
            "specializations": coach.specializations,
            "specializations_en": coach.specializations_en,
            "specializations_de": coach.specializations_de,
            "specializations_fr": coach.specializations_fr,
            "spoken_languages": coach.spoken_languages,
            "phone_number": coach.phone_number or None,
            "whatsapp_phone_number_id": coach.whatsapp_phone_number_id or None,
            "has_photo": bool(coach.photo),
            "is_active": coach.is_active,
            "max_active_reviews": coach.max_active_reviews,
            "accepting_premium": coach.accepting_premium,
            "max_premium_members": coach.max_premium_members,
            "working_mode": coach.working_mode,
            "availability_windows": coach.availability_windows,
            "is_away": coach.is_away,
            "away_until": _iso_or_none(coach.away_until),
            "hybrid_features_enabled": coach.hybrid_features_enabled,
            "created_at": _iso_or_none(coach.created_at),
        }

    # Email / WhatsApp preferences
    email_prefs = EmailPreference.objects.filter(user=user).first()
    if email_prefs is not None:
        data["email_preferences"] = {
            "email_profile_updates": email_prefs.email_profile_updates,
            "email_event_reminders": email_prefs.email_event_reminders,
            "email_new_connections": email_prefs.email_new_connections,
            "email_new_messages": email_prefs.email_new_messages,
            "email_newsletter": email_prefs.email_newsletter,
            "email_marketing": email_prefs.email_marketing,
            "whatsapp_opt_in": email_prefs.whatsapp_opt_in,
            "unsubscribed_all": email_prefs.unsubscribed_all,
        }

    # Installed-app / app-device registrations: descriptive metadata only.
    # device_token, registration_token, device_id and fingerprints are
    # delivery or device identifiers and stay out of the file.
    def _iso(value):
        return value.isoformat() if value else None

    pwa = PWADeviceInstallation.objects.filter(user=user).order_by("installed_at")
    ios = IOSAppDevice.objects.filter(user=user).order_by("created_at")
    android = AndroidAppDevice.objects.filter(user=user).order_by("created_at")
    app_devices = [
        {
            "platform": "pwa",
            "os_type": d.os_type,
            "form_factor": d.form_factor,
            "device_category": d.device_category,
            "browser": d.browser,
            "user_agent": d.user_agent or None,
            "installed_at": _iso(d.installed_at),
            "last_used_at": _iso(d.last_used_at),
        }
        for d in pwa
    ]
    for platform, queryset in (("ios", ios), ("android", android)):
        app_devices.extend(
            {
                "platform": platform,
                "device_name": d.device_name or None,
                "system_version": d.system_version or None,
                "app_version": d.app_version or None,
                "app_build": d.app_build or None,
                "user_agent": d.user_agent or None,
                "enabled": d.enabled,
                "notify_new_messages": d.notify_new_messages,
                "notify_event_reminders": d.notify_event_reminders,
                "notify_new_connections": d.notify_new_connections,
                "notify_profile_updates": d.notify_profile_updates,
                "registered_at": _iso(d.created_at),
                "last_seen_at": _iso(d.last_seen_at),
            }
            for d in queryset
        )
    if app_devices:
        data["app_devices"] = app_devices

    # Push notification devices. The endpoint and keys are delivery secrets,
    # so only the descriptive fields are exported.
    push_devices = PushSubscription.objects.filter(user=user).order_by("created_at")
    if push_devices.exists():
        data["push_devices"] = [
            {
                "device_name": device.device_name or None,
                "user_agent": device.user_agent or None,
                "enabled": device.enabled,
                "notify_new_messages": device.notify_new_messages,
                "notify_event_reminders": device.notify_event_reminders,
                "notify_new_connections": device.notify_new_connections,
                "notify_profile_updates": device.notify_profile_updates,
                "registered_at": device.created_at.isoformat(),
                "last_used_at": (
                    device.last_used_at.isoformat() if device.last_used_at else None
                ),
            }
            for device in push_devices
        ]

    # Member-owned Connect selections, including questions retired from rotation.
    # Peer guesses/responders and coaching metadata belong to separate records.
    selections = (
        MemberGateQuestion.objects.filter(membership__user=user)
        .select_related("question")
        .order_by("position", "pk")
    )
    data["connect_question_selections"] = [
        {
            "question": selection.question.text,
            "owner_answer": selection.owner_answer,
            "position": selection.position,
            "created_at": _iso_or_none(selection.created_at),
        }
        for selection in selections
    ]

    # Export owned tracking history, including inactive/namesake legacy rows.
    # Playback access is narrower. Project scalars only: no journey resources.
    progress_rows = (
        JourneyProgress.objects.filter(user=user)
        .order_by("started_at", "pk")
        .values(
            "current_chapter",
            "total_points",
            "total_time_seconds",
            "is_completed",
            "completed_at",
            "started_at",
            "last_activity",
            "final_response",
            "final_response_at",
        )
    )
    data["journey_progress"] = [
        {
            "current_chapter": progress["current_chapter"],
            "total_points": progress["total_points"],
            "total_time_seconds": progress["total_time_seconds"],
            "is_completed": progress["is_completed"],
            "completed_at": _iso_or_none(progress["completed_at"]),
            "started_at": _iso_or_none(progress["started_at"]),
            "last_activity": _iso_or_none(progress["last_activity"]),
            "final_response": progress["final_response"],
            "final_response_at": _iso_or_none(progress["final_response_at"]),
        }
        for progress in progress_rows
    ]

    # Responses authored by this member. Only labels identify the event/poll;
    # other attendees, poll descriptions/options and staff review data stay out.
    feedback = (
        EventFeedback.objects.filter(user=user)
        .select_related("event")
        .order_by("created_at", "pk")
    )
    data["event_feedback"] = [
        {
            "event": response.event.title,
            "event_date": _iso_or_none(response.event.date_time),
            "nps_score": response.nps_score,
            "would_recommend": response.would_recommend,
            "what_worked": response.what_worked or None,
            "what_to_improve": response.what_to_improve or None,
            "created_at": _iso_or_none(response.created_at),
        }
        for response in feedback
    ]
    votes = (
        EventPollVote.objects.filter(user=user)
        .select_related("poll", "option")
        .order_by("voted_at", "pk")
    )
    data["poll_votes"] = [
        {
            "poll": vote.poll.title,
            "option": vote.option.name,
            "voter_gender": vote.voter_gender or None,
            "voted_at": _iso_or_none(vote.voted_at),
        }
        for vote in votes
    ]
    suggestions = (
        EventPollSuggestion.objects.filter(user=user)
        .select_related("poll")
        .order_by("created_at", "pk")
    )
    data["poll_suggestions"] = [
        {
            "poll": suggestion.poll.title,
            "text": suggestion.text,
            "language": suggestion.language or None,
            "created_at": _iso_or_none(suggestion.created_at),
        }
        for suggestion in suggestions
    ]
    # Event registrations
    registrations = (
        EventRegistration.objects.filter(user=user)
        .select_related("event", "preference")
        .prefetch_related(
            "curated_group_memberships__group",
            "curated_pairing_participations__pairing",
        )
    )
    if registrations.exists():
        registration_entries = []
        for reg in registrations:
            entry = {
                "event": reg.event.title,
                "event_date": (
                    reg.event.date_time.isoformat() if reg.event.date_time else None
                ),
                "status": reg.status,
                "registered_at": (
                    reg.created_at.isoformat()
                    if hasattr(reg, "created_at") and reg.created_at
                    else None
                ),
                # The "are you still coming?" check and the member's own answer.
                "attendance_check_sent_at": (
                    reg.attendance_check_sent_at.isoformat()
                    if reg.attendance_check_sent_at
                    else None
                ),
                "attendance_confirmed_at": (
                    reg.attendance_confirmed_at.isoformat()
                    if reg.attendance_confirmed_at
                    else None
                ),
            }
            # Speed-dating applications carry a preference snapshot (preferred
            # genders / age range / languages), mixer registrations the genders
            # alone. It is the member's own answer and Art. 9-adjacent, so it
            # belongs in an export that promises "all of your personal data";
            # nested under its registration because that is the only context in
            # which it means anything. The key keeps its speed-dating name for
            # both. Absent for every other event type, and gone from later
            # exports once the retention sweep prunes the row.
            pref = getattr(reg, "preference", None)
            if pref is not None:
                entry["speed_dating_preferences"] = {
                    "preferred_genders": pref.preferred_genders,
                    "preferred_age_min": pref.preferred_age_min,
                    "preferred_age_max": pref.preferred_age_max,
                    "languages": pref.languages,
                    "submitted_at": (
                        pref.created_at.isoformat() if pref.created_at else None
                    ),
                    "updated_at": (
                        pref.updated_at.isoformat() if pref.updated_at else None
                    ),
                }
            # When the waitlist gave this member the seat and which channel
            # told them: their history, kept for the coach event page.
            if reg.waitlist_promoted_at:
                entry["waitlist_promotion"] = {
                    "promoted_at": reg.waitlist_promoted_at.isoformat(),
                    "notice": reg.promotion_notice or None,
                }
            group_history = []
            own_pairings = list(reg.curated_pairing_participations.all())
            for membership in reg.curated_group_memberships.all():
                group = membership.group
                schedule = [
                    {
                        "round": participant.round_number,
                        "table": participant.pairing.table_number,
                        "seat": participant.seat,
                    }
                    for participant in sorted(
                        (
                            participant
                            for participant in own_pairings
                            if participant.group_id == group.pk
                        ),
                        key=lambda participant: (
                            participant.round_number,
                            participant.pairing.table_number,
                            participant.pk,
                        ),
                    )
                ]
                group_history.append(
                    {
                        "generation": group.generation,
                        "group_number": group.group_number,
                        "status": group.status,
                        "position": membership.position,
                        "assigned_at": membership.assigned_at.isoformat(),
                        "released_at": (
                            membership.released_at.isoformat()
                            if membership.released_at
                            else None
                        ),
                        # A member receives their own timetable, not another
                        # participant's name/email. The relational rows remain
                        # in the export without disclosing third-party PII.
                        "schedule": schedule,
                    }
                )
            if group_history:
                entry["curated_group_history"] = group_history
            registration_entries.append(entry)
        data["event_registrations"] = registration_entries

    # Crush Credit
    #
    # This endpoint promises "all of your personal data", and a credit ledger
    # is both personal data and money owed — arguably the single entry a member
    # is most likely to want a record of. Every field is included except the
    # staff ``note``: that is an internal free-text field where a coach writes
    # why goodwill was given, it can name other people and other incidents, and
    # portability of the member's own data does not extend to it.
    #
    # Redemptions are nested under the credit they came off rather than listed
    # separately, because "what happened to my €20" is only answerable in that
    # shape. The seat is named where it still exists; a redemption outlives a
    # deleted registration (SET_NULL), and reads "deleted event registration".
    from crush_lu.models.credits import CrushCredit
    from crush_lu.utils.formatting import format_cents

    credits = (
        CrushCredit.objects.filter(user=user)
        .prefetch_related("redemptions__event_registration__event")
        .order_by("issued_at")
    )
    credit_rows = list(credits)
    if credit_rows:
        exported_credits = []
        now = timezone.now()
        for credit in credit_rows:
            redemptions = list(credit.redemptions.all())
            redeemed_cents = sum(item.amount_cents for item in redemptions)
            effectively_expired = (
                credit.status == CrushCredit.Status.ACTIVE and credit.expires_at <= now
            )
            exported_credits.append(
                {
                    "amount": format_cents(credit.amount_cents),
                    "currency": credit.currency,
                    "reason": credit.get_reason_display(),
                    "status": (
                        str(CrushCredit.Status.EXPIRED.label)
                        if effectively_expired
                        else credit.get_status_display()
                    ),
                    "issued_at": credit.issued_at.isoformat(),
                    "expires_at": credit.expires_at.isoformat(),
                    "remaining": format_cents(
                        0
                        if effectively_expired
                        else max(0, credit.amount_cents - redeemed_cents)
                    ),
                    # The EFFECTIVE answer, not the issuance flag. Once any of the
                    # credit is spent — or it expires, or is voided after a cash
                    # refund has already been paid — the offer is closed, and the
                    # staff queue treats it as closed. Exporting the raw flag told
                    # the member they could still ask for money back when they
                    # could not.
                    "cash_refund_available_on_request": bool(
                        credit.cash_refund_eligible
                        and credit.status == CrushCredit.Status.ACTIVE
                        and credit.expires_at > now
                        and not redemptions
                    ),
                    "spent_on": [
                        {
                            "amount": format_cents(redemption.amount_cents),
                            "redeemed_at": redemption.redeemed_at.isoformat(),
                            "event": (
                                redemption.event_registration.event.title
                                if redemption.event_registration
                                else "deleted event registration"
                            ),
                        }
                        for redemption in redemptions
                    ],
                }
            )
        data["crush_credit"] = exported_credits

    # Connections
    connections = EventConnection.objects.filter(
        Q(requester=user) | Q(recipient=user)
    ).select_related(
        "requester",
        "recipient",
        "event",
        "requester__crushprofile",
        "recipient__crushprofile",
    )
    # Privacy ("My Crush!", spec §5): a recipient's export must not name
    # their secret admirer — incoming pre-`shared` crush rows are suppressed
    # entirely. The requester's own export keeps their own outgoing
    # declaration (data portability for what THEY did), but its status is
    # normalized pre-`shared` so a coach-recorded decline or in-progress
    # review never leaks through the payload.
    #
    # The visible rows are built BEFORE the key is added: keying off
    # `connections.exists()` would emit `"connections": []` for a recipient
    # whose only row was the suppressed crush, while a member with no rows at
    # all gets no key — an empty array is then a reliable tell that a hidden
    # row exists. Byte-identical to the pre-declaration export either way.
    visible_connections = []
    for conn in connections:
        is_unshared_crush = (
            conn.flow == EventConnection.FLOW_CRUSH and conn.status != "shared"
        )
        if is_unshared_crush and conn.recipient_id == user.id:
            continue
        is_requester = conn.requester_id == user.id
        counterpart = conn.recipient if is_requester else conn.requester
        counterpart_shared_email = conn.status == "shared" and (
            conn.recipient_shares_email if is_requester else conn.requester_shares_email
        )
        counterpart_shared_phone = conn.status == "shared" and (
            conn.recipient_shares_phone if is_requester else conn.requester_shares_phone
        )
        counterpart_profile = getattr(counterpart, "crushprofile", None)
        visible_connections.append(
            {
                "event": conn.event.title if conn.event else None,
                # The other member's email is theirs, not the requester's: it
                # is exported only once they shared it with this member (the
                # connection is shared and they ticked email at consent), the
                # same rule connection_detail.html shows it by (UX Wave 4,
                # decision I). Otherwise it never appears, in any status.
                "connected_with": (
                    counterpart.email if counterpart_shared_email else None
                ),
                # Same opt-in rule as email: the counterpart's phone is
                # exported only once they chose to share it (UX Wave 5 WP4).
                "connected_with_phone": (
                    (counterpart_profile.phone_number or None)
                    if counterpart_shared_phone and counterpart_profile
                    else None
                ),
                # What THIS member chose to share with the counterpart.
                "you_shared_email": (
                    conn.requester_shares_email
                    if is_requester
                    else conn.recipient_shares_email
                ),
                "you_shared_phone": (
                    conn.requester_shares_phone
                    if is_requester
                    else conn.recipient_shares_phone
                ),
                "status": ("with your coach" if is_unshared_crush else conn.status),
                "created_at": (
                    conn.created_at.isoformat()
                    if hasattr(conn, "created_at") and conn.created_at
                    else None
                ),
            }
        )
    if visible_connections:
        data["connections"] = visible_connections

    # Messages
    sent_messages = ConnectionMessage.objects.filter(sender=user)
    if sent_messages.exists():
        data["messages_sent"] = [
            {
                "content": msg.content,
                "sent_at": (
                    msg.created_at.isoformat()
                    if hasattr(msg, "created_at") and msg.created_at
                    else None
                ),
            }
            for msg in sent_messages
        ]

    data.update(_export_member_activity(user))

    # Consent records
    try:
        consent = UserDataConsent.objects.get(user=user)
        data["consent"] = {
            "powerup_consent_given": consent.powerup_consent_given,
            "powerup_consent_date": _iso_or_none(consent.powerup_consent_date),
            "powerup_consent_ip": consent.powerup_consent_ip,
            "powerup_terms_version": consent.powerup_terms_version,
            "crushlu_consent_given": consent.crushlu_consent_given,
            "crushlu_consent_date": _iso_or_none(consent.crushlu_consent_date),
            "crushlu_consent_ip": consent.crushlu_consent_ip,
            "crushlu_terms_version": consent.crushlu_terms_version,
            "crushlu_banned": consent.crushlu_banned,
            "crushlu_ban_date": _iso_or_none(consent.crushlu_ban_date),
            "crushlu_ban_reason": consent.crushlu_ban_reason,
            "marketing_consent": consent.marketing_consent,
            "marketing_consent_date": _iso_or_none(consent.marketing_consent_date),
            "created_at": _iso_or_none(consent.created_at),
        }
    except UserDataConsent.DoesNotExist:
        pass

    return data
