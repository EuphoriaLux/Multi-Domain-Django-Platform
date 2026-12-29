"""
Context processors for Crush.lu app
These make variables available to all templates
"""

import logging
import time

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from azureproject.domains import DOMAINS, get_urlconf_for_host
from .models import (
    EventConnection,
    SpecialUserExperience,
    JourneyProgress,
    ProfileSubmission,
    Notification,
)

from crush_lu import onboarding
from crush_lu.services.event_payments import (
    online_payments_paused,
    premium_payments_paused,
)
from crush_lu.services.mollie import mollie_configured
from crush_lu.services.member_context import member_context_data

logger = logging.getLogger(__name__)

# Simple in-memory cache for site config (avoids DB hit on every request)
_site_config_cache = {"config": None, "expires": 0}

# Fallback navbar values used when the authenticated context block can't be
# built (e.g. a transient DB error, or the broken async sync-executor seen
# under the uvicorn worker). Without this guard, an exception here bubbles up
# through the template render — and because custom_404 renders
# crush_lu/base.html with these processors, it turned even a missing route
# like /favicon.ico into a 500 instead of a 404. See crush_lu/views_seo.py.
_SAFE_NAV_DEFAULTS = {
    "email_verified": True,
    "connection_count": 0,
    "pending_requests_count": 0,
    "unread_notifications_count": 0,
    "actionable_sparks_count": 0,
    "profile_completion_step": 0,
    "profile_completion_total": len(onboarding.JOURNEY_STEPS),
    "profile_completion_pct": 0,
    "profile_step_label": _("Get started"),
    "upcoming_events": [],
    "upcoming_events_count": 0,
    # base.html branches on these instead of dereferencing user.crushprofile /
    # user.crushcoach directly — those reverse lookups run a DB query during
    # template rendering and re-raise under a broken backend (they are not
    # silent_variable_failure), which would 500 the page even with this guard.
    "nav_has_profile": False,
    "nav_is_active_coach": False,
    "prompt_install_eligible": False,
    "prompt_push_eligible": False,
}


def _social_address_hold(request):
    from crush_lu.views_account import _held_social_user_id

    return bool(_held_social_user_id(request))


def _is_crush_request(request):
    """Follow the selected platform, including aliases and local routing.

    Middleware's URLconf is authoritative; resolving the host is only for
    callers such as RequestFactory that have not run the routing middleware.
    """
    urlconf = getattr(request, "urlconf", None)
    if urlconf is None:
        urlconf = get_urlconf_for_host(request.get_host())
    return getattr(urlconf, "__name__", urlconf) == DOMAINS["crush.lu"]["urlconf"]


def crush_user_context(request):
    """Add user-specific context for navigation and UI"""
    if not _is_crush_request(request):
        return {}

    from .ios_app_utils import (
        ios_cache_suppressed,
        is_android_device,
        is_android_native_request,
        is_app_login_sheet,
        is_ios_device,
        is_ios_native_request,
        is_ios_tracking_suppressed,
        is_member_app_request,
        premium_hidden,
    )
    from .services.real_person_check import (
        real_person_badge_visible,
        real_person_check_enabled,
    )
    from .store_app import has_store_app, ios_app_store_id, store_app_url

    is_ios_native_app = is_ios_native_request(request)
    is_android_native_app = is_android_native_request(request)
    is_ios = is_ios_device(request)
    is_android = is_android_device(request)
    ios_native_commerce_enabled = getattr(
        settings, "IOS_NATIVE_COMMERCE_ENABLED", False
    )
    android_native_commerce_enabled = getattr(
        settings, "ANDROID_NATIVE_COMMERCE_ENABLED", False
    )
    context = {
        "crush_cache_enabled": (
            getattr(settings, "CRUSH_CACHE_ENABLED", False)
            and not ios_cache_suppressed(request)
        ),
        # Connect real-person check: coach tooling, and the member-facing badge
        # (the badge flag only counts while the tooling flag is on too).
        "connect_real_person_check_enabled": real_person_check_enabled(),
        "connect_real_person_badge_visible": real_person_badge_visible(),
        "is_ios_native_app": is_ios_native_app,
        "suppress_ios_tracking": is_ios_tracking_suppressed(request),
        "is_android_native_app": is_android_native_app,
        "is_native_app": is_ios_native_app or is_android_native_app,
        "is_member_app": is_member_app_request(request),
        # The browser tab an app signs in through: never offer an app there.
        # base.html leaves the manifest out, because Chrome makes its own
        # offer on any page that links one.
        "is_app_login_sheet": is_app_login_sheet(request),
        "store_app_url": store_app_url(request),
        "ios_app_store_id": ios_app_store_id(request),
        "android_app_package": getattr(settings, "ANDROID_APP_PACKAGE", "lu.crush.app"),
        "is_ios_device": is_ios,
        "is_android_device": is_android,
        "ios_native_commerce_enabled": ios_native_commerce_enabled,
        "android_native_commerce_enabled": android_native_commerce_enabled,
        "suppress_ios_commerce": is_ios_native_app and not ios_native_commerce_enabled,
        "suppress_android_commerce": is_android_native_app
        and not android_native_commerce_enabled,
        # The iOS app does not know Premium at all (App Review 3.1.1): no
        # mention, no upsell, nothing unlocked. See ios_app_utils.premium_hidden.
        "premium_hidden": premium_hidden(request),
        "suppress_native_commerce": (
            (is_ios_native_app and not ios_native_commerce_enabled)
            or (is_android_native_app and not android_native_commerce_enabled)
        ),
        # No payment provider: card buttons give way to "pay at the door".
        "online_payments_paused": online_payments_paused(),
        # Premium stays shut while SumUp is, even when Mollie takes event
        # seats, unless Mollie takes Premium too (MOLLIE_PREMIUM_ENABLED).
        "premium_payments_paused": premium_payments_paused(),
        # Donations go through Mollie whenever its key is set, paused or not.
        "mollie_donations_enabled": mollie_configured(),
        # Callable, so only the verification-sent page that reads it pays for
        # the check: a held social account, still inside its rewrite window
        # and not yet consumed (#1059). An expired hold is dropped here.
        "social_address_hold": lambda: _social_address_hold(request),
    }

    def _fill_authenticated_context():
        # Runs the authenticated-user DB queries that populate the navbar and
        # badge counts. Kept as a nested closure so the guard wrapper below can
        # catch any transient backend fault (DB error, or the broken async
        # sync-executor under the uvicorn worker) without re-indenting the
        # whole block. It mutates the enclosing ``context`` dict in place.
        # Email-verification flag — drives the verification banner in the
        # onboarding stepper. We rely on allauth's EmailAddress.verified;
        # social-login users always have at least one verified address
        # because providers we trust (Google, Microsoft, Apple, LuxID,
        # Facebook) are listed in SOCIALACCOUNT_EMAIL_VERIFIED_PROVIDERS.
        try:
            from allauth.account.models import EmailAddress

            context["email_verified"] = EmailAddress.objects.filter(
                user=request.user, verified=True
            ).exists()
        except Exception:
            # Allauth not installed in some test contexts — assume verified
            # to avoid spurious banners.
            context["email_verified"] = True

        # Blocked counterparts AND safety-removed encounters (removal_pending /
        # removed) are hidden from every connection surface; reuse the same id
        # set so badge counts can't advertise a pair the lists now hide — the
        # dashboard query and my_connections combine both sets the same way.
        member_data = member_context_data(request)
        blocked_ids = member_data.hidden_counterpart_ids
        connection_count = member_data.connection_count

        # Pending connection requests (received). Exclude blocked requesters and
        # safety-removed counterparts so the nav/dashboard badge, the "#received"
        # link and "View all requests" can't advertise a request the page itself
        # hides (defence-in-depth; blocking/removal also decline the underlying
        # connection). Crush leads are never pending-visible to the recipient.
        pending_requests_count = (
            EventConnection.objects.filter(recipient=request.user, status="pending")
            .exclude(flow=EventConnection.FLOW_CRUSH)
            .exclude(requester_id__in=blocked_ids)
            .count()
        )

        context["connection_count"] = connection_count
        context["pending_requests_count"] = pending_requests_count

        # Unread in-app notifications — the bells' badge. Same helper the
        # desktop bell's /api/notifications/ uses, so the mobile top bar's
        # server-rendered badge starts at the number the dropdown reports.
        context["unread_notifications_count"] = Notification.unread_count_for(
            request.user
        )

        # Retired Sparks (UX Wave 3, 5-13) no longer count toward the nav
        # badge: their member pages redirect away, so nothing can clear them.
        # Set explicitly: base.html adds it to pending_requests_count, and a
        # missing value would blank the badge.
        context["actionable_sparks_count"] = 0

        # Profile submission status for visual indicators
        profile_submission = None
        profile = member_data.profile
        context["profile"] = profile
        # Template-safe existence flag for base.html (see _SAFE_NAV_DEFAULTS):
        # avoids a bare {% if user.crushprofile %} reverse lookup in the nav.
        context["nav_has_profile"] = profile is not None

        # Navbar progress counts the same onboarding steps as the journey
        # stepper, so the nav and the stepper always show the same N/5.
        step = onboarding.get_current_step(profile)
        context["profile_completion_total"] = len(onboarding.JOURNEY_STEPS)
        if step == onboarding.STEP_REJECTED:
            context["profile_completion_step"] = 0
            context["profile_completion_pct"] = 0
            context["profile_step_label"] = _("Profile rejected")
        else:
            context["profile_completion_step"] = step
            context["profile_step_label"] = onboarding.active_step(step).title
            # Bar fills with *completed* steps, as the stepper does.
            context["profile_completion_pct"] = (
                (step - 1) * 100 // len(onboarding.JOURNEY_STEPS)
            )

        if profile:
            verification_status = profile.verification_status
            context["profile_completion_status"] = (
                verification_status  # backward compat alias
            )

            # Approved flag drives the navbar's "full navigation" branch (Edit
            # Profile, Connect, …). It must be exposed even when there is NO
            # ProfileSubmission: LuxID-verified members never go through paid
            # coach review, so gating it on a submission row is what left them
            # stuck showing "Complete Profile 3/4" despite being fully verified
            # (every verification path — LuxID, coach-at-event, admin — sets
            # is_approved=True, so the flag itself was already correct).
            #
            # Mirror the SAME legacy `is_approved` boolean the downstream gates
            # still enforce (_render_edit_profile_form at views.py, the Connect
            # entry points in views_crush_connect.py). Keying the navbar off
            # verification_status instead could advertise Edit/Connect links to
            # a verified-but-is_approved=False profile that those views would
            # then bounce/403 — is_approved is the consistent predicate until
            # those gates migrate off the legacy flag.
            context["profile_is_approved"] = profile.is_approved

            # Expired submissions are closed-out pre-pivot reviews — the navbar
            # must not resurrect "needs action" / coach labels for them, not
            # even from an older non-expired row.
            profile_submission = member_data.submission

            if profile_submission:
                context["profile_submission"] = profile_submission
                context["profile_status"] = profile_submission.status
                context["profile_needs_action"] = profile_submission.status in (
                    "revision",
                    "recontact_coach",
                )

                # Coach name for pending review / recontact navbar display
                if profile_submission.coach and profile_submission.status in (
                    "pending",
                    "recontact_coach",
                ):
                    context["assigned_coach_name"] = (
                        profile_submission.coach.user.first_name
                    )

        # All current seats share the dashboard snapshot; only the navbar
        # display is capped. The dashboard keeps its full upcoming count.
        upcoming_registrations = member_data.navigation_registrations

        # Prompt gating (UX Wave 4 · WP13a, decision I): the push prompt only
        # after a first successful booking, the store app offer only after that
        # or profile approval. The prompts store adds "never on a first visit".
        #
        # Widened 2026-11-12 (Tom): a member who finished Connect onboarding
        # is asked too. A Connect request gives its recipient 24 hours, and
        # over the 30 days to 2026-11-12 a push reached only about 20 of 77
        # recipients; someone who joined Connect without ever booking an
        # event was never shown the prompt. Checked only when there is no
        # booking, so members who booked cost no extra query.
        has_booked = member_data.has_booked
        context["prompt_push_eligible"] = has_booked or member_data.connect_onboarded
        context["prompt_install_eligible"] = bool(context["store_app_url"]) and (
            has_booked or bool(profile and profile.is_approved)
        )
        if context["prompt_install_eligible"]:
            context["has_store_app"] = has_store_app(request)

        context["upcoming_events"] = upcoming_registrations
        context["upcoming_events_count"] = len(upcoming_registrations)

        # Coach flag drives the coach navigation branch in base.html. Compute
        # it here (inside the guard) so the template never dereferences the
        # crushcoach reverse relation directly — that lookup re-raises under a
        # broken backend and would 500 the page even with this processor
        # guarded. Resolve once and reuse (the reverse OneToOne caches on the
        # instance, so this is a single query).
        nav_is_active_coach = (
            hasattr(request.user, "crushcoach") and request.user.crushcoach.is_active
        )
        context["nav_is_active_coach"] = nav_is_active_coach

        # Pending screening calls count for coaches
        if nav_is_active_coach:
            pending_screening_count = ProfileSubmission.objects.filter(
                coach=request.user.crushcoach,
                status__in=["pending", "recontact_coach"],
                review_call_completed=False,
            ).count()
            context["pending_screening_count"] = pending_screening_count
            from crush_lu.services.verification_channel import assignment_count

            context["verification_assignment_count"] = assignment_count(
                request.user.crushcoach
            )

            # WhatsApp inbox entry: only once the coach's number is connected.
            coach = request.user.crushcoach
            if coach.whatsapp_phone_number_id:
                from crush_lu.services.coach_whatsapp import unread_count

                context["coach_whatsapp_enabled"] = True
                context["coach_whatsapp_unread"] = unread_count(coach)

            # WhatsApp support inbox (the main Crush.lu number): every active
            # coach answers it, once WhatsApp is configured on the server.
            from hub.whatsapp_service import meta_settings_ok

            if meta_settings_ok():
                from crush_lu.services.coach_whatsapp import SUPPORT
                from crush_lu.services.coach_whatsapp import (
                    unread_count as wa_unread_count,
                )

                context["support_whatsapp_enabled"] = True
                context["support_whatsapp_unread"] = wa_unread_count(SUPPORT)

            # Count pending invitations to review (future feature)
            context["pending_invitations_count"] = 0

        # Check for special journey experience: only a direct linked_user
        # link counts (a first/last name match exposed namesakes' journeys)
        special_experience = SpecialUserExperience.active_for_user(request.user)

        if special_experience:
            context["has_special_journey"] = True
            context["special_experience"] = special_experience

            # Check if journey is already started
            journey_progress = JourneyProgress.accessible_to(request.user).first()
            context["journey_started"] = journey_progress is not None
            if journey_progress:
                context["journey_progress"] = journey_progress

    if request.user.is_authenticated:
        # A11: the event picked before signing up. No query without one.
        try:
            from crush_lu.services import event_intent

            context["event_intent"] = event_intent.current(request)
        except Exception:  # noqa: BLE001 - never break the page for a banner
            logger.warning("crush_user_context: event intent failed", exc_info=True)
        try:
            _fill_authenticated_context()
        except Exception:
            # A transient backend fault must not turn every authenticated page
            # — and, via custom_404 rendering base.html, every branded 404 —
            # into a 500. Log it and fall back to safe navbar defaults so the
            # page (and the 404) still renders. Partial context already set
            # before the failure is preserved (setdefault only fills gaps).
            logger.warning(
                "crush_user_context: could not build authenticated nav "
                "context; rendering with safe defaults",
                exc_info=True,
            )
            for key, value in _SAFE_NAV_DEFAULTS.items():
                context.setdefault(key, value)

    return context


def social_preview_context(request):
    """Expose social preview settings for Open Graph/Twitter tags."""
    return {
        "social_preview_image_url": settings.SOCIAL_PREVIEW_IMAGE_URL,
    }


def assets_dev_mode(request):
    """Expose ``assets_dev``: serve readable JS sources and cache-busted CSS.

    Templates used to branch on Django's ``debug`` context variable, which the
    ``debug`` context processor only sets when the client IP is in
    ``INTERNAL_IPS``. That made the minified/source switch depend on where the
    request came from (a phone on the LAN got the minified bundles in dev).
    ``settings.DEBUG`` alone decides now.
    """
    return {"assets_dev": bool(settings.DEBUG)}


def firebase_config(request):
    """
    Add Firebase configuration to template context.

    These values come from environment variables and are safe to expose
    to the client (they are client-side API keys, protected by domain restrictions).
    """
    from .services import whatsapp

    return {
        "firebase_api_key": getattr(settings, "FIREBASE_API_KEY", ""),
        "firebase_auth_domain": getattr(settings, "FIREBASE_AUTH_DOMAIN", ""),
        "firebase_project_id": getattr(settings, "FIREBASE_PROJECT_ID", ""),
        # Whether WhatsApp is usable as an OTP delivery channel (Meta creds set).
        # Gates the "Verify via WhatsApp" button so we never show an option that
        # the send endpoint would only reject with a 503.
        "whatsapp_otp_enabled": whatsapp.is_configured(),
        # Calling codes (no "+") that may get a WhatsApp code; the phone step
        # hides the WhatsApp button for other countries.
        "whatsapp_otp_country_codes": ",".join(
            getattr(settings, "WHATSAPP_OTP_ALLOWED_COUNTRY_CODES", None) or []
        ),
    }


def site_config_context(request):
    """Expose CrushSiteConfig values (cached for 5 minutes).

    The config model instance is cached so that translated fields
    (banner_message, banner_link_text) resolve per-request language
    via django-modeltranslation, while non-translated fields are
    cached as plain values.
    """
    if not _is_crush_request(request):
        return {}

    now = time.time()
    if _site_config_cache["config"] is None or now > _site_config_cache["expires"]:
        from .models import CrushSiteConfig

        try:
            config = CrushSiteConfig.get_config()

            # Build social_links list from non-empty URLs
            social_platforms = [
                ("Instagram", config.social_instagram_url, "instagram"),
                ("Facebook", config.social_facebook_url, "facebook"),
                ("LinkedIn", config.social_linkedin_url, "linkedin"),
                ("Google Business", config.social_google_business_url, "google"),
                ("Reddit", config.social_reddit_url, "reddit"),
            ]
            social_links = [
                {"name": name, "url": url, "icon_id": icon_id}
                for name, url, icon_id in social_platforms
                if url
            ]

            # Cache non-translated values as plain data
            _site_config_cache["config"] = {
                "whatsapp_number": config.whatsapp_number,
                "whatsapp_enabled": config.whatsapp_enabled
                and bool(config.whatsapp_number),
                "whatsapp_default_message": config.whatsapp_default_message,
                "social_links": social_links,
                "banner_enabled": config.banner_enabled,
                "banner_style": config.banner_style,
                "banner_target_statuses": config.banner_target_statuses or [],
            }
            # Cache the model instance for translated field resolution
            _site_config_cache["config_obj"] = config
        except Exception:
            _site_config_cache["config"] = {
                "whatsapp_number": "",
                "whatsapp_enabled": False,
                "whatsapp_default_message": "",
                "social_links": [],
                "banner_enabled": False,
                "banner_message": "",
                "banner_link_text": "",
                "banner_link_url": "",
                "banner_style": "info",
                "banner_target_statuses": [],
            }
            _site_config_cache["config_obj"] = None
        _site_config_cache["expires"] = now + 300  # 5 minutes

    # Build result from cached data, resolving translated fields per-request
    result = dict(_site_config_cache["config"])
    config_obj = _site_config_cache.get("config_obj")
    if config_obj is not None:
        result["banner_message"] = config_obj.banner_message
        result["banner_link_text"] = config_obj.banner_link_text
        result["banner_link_url"] = config_obj.banner_link_url
    return result


def playground_context(request):
    """Coach playground flags (test.crush.lu only).

    Returns ``{}`` at once off staging, so production does no extra work.
    Spec: ai-memory-hub/specs/2026-11-13-crush-coach-playground.md
    """
    from crush_lu.services.staging_playground import playground_enabled

    if not playground_enabled():
        return {}
    from crush_lu.services.playground_practice import practice_link_for, switch_marker
    from crush_lu.services.playground_sso import consumer_enabled

    context = {"playground_sso_enabled": consumer_enabled()}
    user = getattr(request, "user", None)
    link = practice_link_for(user) if user is not None else None
    if link is not None:
        marker = switch_marker(request)
        context.update(
            {
                "playground_practice_mode": True,
                "playground_practice_owner": (
                    link.owner.first_name if link.owner else ""
                ),
                "playground_can_go_back": bool(
                    marker and marker.get("coach") == link.owner_id
                ),
            }
        )
    return context
