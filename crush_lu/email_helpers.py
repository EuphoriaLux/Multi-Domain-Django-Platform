# crush_lu/email_helpers.py
"""
Email helper functions specific to Crush.lu platform.
Handles profile submissions, coach notifications, event registrations, etc.
"""

import logging
from django.template.loader import render_to_string
from django.utils import timezone
from django.urls import reverse
from django.utils.translation import get_language, gettext_noop, override
from django.core.cache import cache
from azureproject.email_utils import html_to_plain_text, send_domain_email
from .utils.i18n import get_user_preferred_language
from .utils.formatting import format_cents

logger = logging.getLogger(__name__)


def normalize_greeting_name(value):
    """Clean obvious all-upper/all-lower casing without damaging mixed-case names."""
    value = (value or "").strip()
    if value and (value.islower() or value.isupper()):
        return value.title()
    return value


def get_user_language_url(user, url_name, request, **kwargs):
    """
    Get a language-prefixed URL for a user's preferred language.

    Uses override() context manager to ensure thread-safety in production
    (Gunicorn workers handle multiple requests per thread).

    Args:
        user: Django User object with crushprofile
        url_name: The URL name to reverse (e.g., 'crush_lu:dashboard')
        request: Django request object for building absolute URL. May be None
            for batch senders (management commands) — falls back to the
            canonical crush.lu domain via utils.i18n.build_absolute_url.
        **kwargs: Additional arguments for reverse()

    Returns:
        str: Full URL with language prefix (e.g., 'https://crush.lu/de/events/')
    """
    # Get user's preferred language using centralized utility
    lang = get_user_preferred_language(user=user, request=request, default="en")

    # Batch senders (e.g. send_event_recaps) have no request; build against
    # the canonical domain instead of crashing on request.is_secure().
    if request is None:
        from .utils.i18n import build_absolute_url

        return build_absolute_url(url_name, lang=lang, **kwargs)

    # Use override() context manager for thread-safety
    # This ensures language state is reset after the block
    with override(lang):
        url_path = reverse(url_name, **kwargs)

    # Build absolute URL
    protocol = "https" if request.is_secure() else "http"
    domain = request.get_host()
    return f"{protocol}://{domain}{url_path}"


def get_unsubscribe_url(user, request, create_preferences=True):
    """
    Generate the unsubscribe URL for a user.

    Args:
        user: User object
        request: Django request object for domain detection

    Returns:
        str: Full unsubscribe URL with token, or None if user has no email preferences
    """
    try:
        from .models import EmailPreference

        if create_preferences:
            email_prefs = EmailPreference.get_or_create_for_user(user)
        else:
            # Never (re)create a preference row just to build a link: a
            # profile-only deletion purged it on purpose.
            email_prefs = EmailPreference.objects.filter(user=user).first()
            if email_prefs is None:
                return None

        # Use i18n-aware URL generation (unsubscribe is inside i18n_patterns)
        return get_user_language_url(
            user,
            "crush_lu:email_unsubscribe",
            request,
            kwargs={"token": email_prefs.unsubscribe_token},
        )
    except Exception as e:
        logger.warning(f"Could not generate unsubscribe URL for user {user.id}: {e}")
        return None


def get_email_base_urls(user, request):
    """
    Generate common footer URLs for email templates.

    These are the standard links that appear in the footer of all emails:
    - Home, About, Events, Account Settings

    Args:
        user: User object with crushprofile
        request: Django request object for domain detection

    Returns:
        dict: Dictionary of URL names to full URLs with language prefix
    """
    return {
        "home_url": get_user_language_url(user, "crush_lu:home", request),
        "about_url": get_user_language_url(user, "crush_lu:about", request),
        "events_url": get_user_language_url(user, "crush_lu:event_list", request),
        "settings_url": get_user_language_url(user, "crush_lu:edit_profile", request)
        + "?section=account&sub=notifications",
        "terms_url": get_user_language_url(user, "crush_lu:terms_of_service", request),
    }


def get_social_links():
    """Get social media links from CrushSiteConfig for email templates."""
    from .models import CrushSiteConfig

    try:
        config = CrushSiteConfig.get_config()
        platforms = [
            ("Instagram", config.social_instagram_url, "instagram"),
            ("Facebook", config.social_facebook_url, "facebook"),
            ("LinkedIn", config.social_linkedin_url, "linkedin"),
            ("Google Business", config.social_google_business_url, "google"),
            ("Reddit", config.social_reddit_url, "reddit"),
        ]
        return [{"name": n, "url": u, "icon_id": i} for n, u, i in platforms if u]
    except Exception:
        return []


def get_email_context_with_unsubscribe(
    user, request, create_preferences=True, **extra_context
):
    """
    Create email context with unsubscribe URL and footer links.

    Includes common footer URLs (home, about, events, settings) that appear
    in the base email template. These are generated with proper language
    prefixes based on the user's preferred language.

    Args:
        user: User object
        request: Django request object
        **extra_context: Additional context to include

    Returns:
        dict: Context dictionary with unsubscribe_url, footer URLs, LANGUAGE_CODE, and all extra context
    """
    # Get base footer URLs with proper language prefix
    base_urls = get_email_base_urls(user, request)

    # Get user's preferred language for email templates
    lang = get_user_preferred_language(user=user, request=request, default="en")

    context = {
        "user": user,  # Include user object for templates that need it
        "unsubscribe_url": get_unsubscribe_url(
            user, request, create_preferences=create_preferences
        ),
        "LANGUAGE_CODE": lang,  # For email templates that need language-aware rendering
        "social_links": get_social_links(),
        **base_urls,  # home_url, about_url, events_url, settings_url
        **extra_context,
    }
    return context


# Email types that are financial notices (money or refund rights owed to the
# member), exempt from the post-deletion ban gate in can_send_email().
FINANCIAL_EMAIL_TYPES = frozenset({"crush_credit_expiry"})

# Email types that tell a member about a seat they now hold without having
# just asked for it (a waitlist promotion). They are not reminders: the "Event
# Reminders" toggle reads "Reminders about upcoming events you're registered
# for", and turning it off is not consent to miss being given a seat. They
# bypass the per-category toggles but, unlike FINANCIAL_EMAIL_TYPES, still
# honour the ban and the master unsubscribe. The attendance check belongs here
# too (Tom, 2026-10-16): it is about a seat the member holds and is the only
# way they are asked to confirm it, so it reaches members who switched off
# event reminders. The coach alert for a curated group that needs a decision is
# staff work, not a reminder, so a coach's own event-reminders switch must not
# silence it either.
# "event_application_outcome" tells a curated applicant that the selection
# closed without a place for them: the answer to their own application.
TRANSACTIONAL_EMAIL_TYPES = frozenset(
    {
        "event_seat_granted",
        "event_attendance_check",
        "coach_curated_group_alert",
        "event_application_outcome",
        # The one "finish your payment" email for an abandoned online checkout:
        # about a seat the member holds and will lose (abandoned_checkouts).
        "event_checkout_reminder",
        # A payment that landed after that seat was released became Crush
        # Credit: the member must hear where their money went.
        "event_released_seat_credit",
        # Waitlist joined, seat held pending payment, registration cancelled:
        # the answer to the member's own booking step (D2, Tom 2026-12-21).
        # These used to be sent without any check at all.
        "event_booking_update",
    }
)


def can_send_email(user, email_type):
    """
    Check if we can send a specific type of email to a user.

    Args:
        user: User object
        email_type: Type of email (profile_updates, event_reminders, new_connections, new_messages, marketing),
            or a member of FINANCIAL_EMAIL_TYPES / TRANSACTIONAL_EMAIL_TYPES

    Returns:
        bool: True if we can send, False if user has unsubscribed
    """
    try:
        from .models import EmailPreference
        from .models.profiles import UserDataConsent

        if email_type in FINANCIAL_EMAIL_TYPES:
            # Financial / refund-right notices are not marketing: profile-only
            # deletion bans the member from Crush.lu but preserves unexpired
            # organiser-cancellation credit (a cash-refund right), so the
            # reminder must still go out. Only an account erased by full
            # deletion (deactivated, address removed) is skipped, without
            # re-creating preferences for it.
            if not type(user).objects.filter(pk=user.pk, is_active=True).exists():
                return False
        elif UserDataConsent.objects.filter(
            user_id=user.pk, crushlu_banned=True
        ).exists():
            # A banned user (deleted their Crush.lu profile/account) must never
            # be mailed, and must not get default-enabled preferences
            # re-created for them by the lookup below.
            return False

        if email_type in FINANCIAL_EMAIL_TYPES:
            # Never re-create default preferences here: that would silently
            # drop a master opt-out. Honour an existing opt-out; with no row,
            # the notice is allowed and no row is created.
            existing = EmailPreference.objects.filter(user=user).first()
            if existing is None:
                return True
            return existing.can_send(email_type)

        email_prefs = EmailPreference.get_or_create_for_user(user)
        if email_type in TRANSACTIONAL_EMAIL_TYPES:
            return not email_prefs.unsubscribed_all
        return email_prefs.can_send(email_type)
    except Exception as e:
        logger.warning(f"Could not check email preferences for user {user.id}: {e}")
        # Default to sending if we can't check preferences
        return True


def send_welcome_email(user, request):
    """
    Send welcome email immediately after account creation.
    Guides user to complete their profile.

    Args:
        user: User object
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent (1 on success, 0 on failure)
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Get user's preferred language
    lang = get_user_preferred_language(user=user, request=request, default="en")

    # Build journey entry URL with language prefix. Points at /onboarding/
    # (smart-resume) so the CTA lands users on their current step — a fresh
    # user on /welcome/, a returning user further along. Linking directly to
    # /create-profile/ would skip the journey entirely.
    profile_url = get_user_language_url(user, "crush_lu:onboarding_entry", request)

    # Build how it works URL with language prefix
    how_it_works_url = get_user_language_url(user, "crush_lu:how_it_works", request)

    # The email announces the coach call. A LuxID signup needs none: they are
    # verified as soon as they submit their profile. LuxID also confirms the
    # phone number, so that step is left out when it is already done.
    luxid_connected = False
    phone_verified = False
    try:
        phone_verified = user.crushprofile.phone_verified
        luxid_connected = user.crushprofile.has_luxid_connected
    except Exception:
        logger.exception("LuxID lookup failed for user pk=%s", user.pk)

    context = get_email_context_with_unsubscribe(
        user,
        request,
        first_name=user.first_name,
        profile_url=profile_url,
        how_it_works_url=how_it_works_url,
        luxid_connected=luxid_connected,
        phone_verified=phone_verified,
    )

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Welcome to Crush.lu: here's what happens next")
        html_message = render_to_string("crush_lu/emails/welcome.html", context)
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        fail_silently=False,
    )


def send_profile_submission_confirmation(user, request):
    """
    Tell a member who submitted the profile what happens next.

    Kept for the background task and the old edit form. The email, who gets it
    and the "only once" rule live in ``services/verification_nudges.py``.

    Returns:
        int: Number of emails sent (1 on success, 0 when none was due)
    """
    from .services.verification_nudges import send_profile_ready

    return int(send_profile_ready(user))


def send_coach_assignment_notification(coach, profile_submission, request):
    """
    Notify coach about new profile assignment.

    Args:
        coach: CrushCoach object
        profile_submission: ProfileSubmission object
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Get coach's preferred language
    lang = get_user_preferred_language(user=coach.user, request=request, default="en")

    # Build language-prefixed URLs (coach's preferred language)
    review_url = get_user_language_url(
        coach.user,
        "crush_lu:coach_review_profile",
        request,
        kwargs={"submission_id": profile_submission.id},
    )

    # Get base footer URLs for coach
    base_urls = get_email_base_urls(coach.user, request)

    context = {
        "coach": coach,
        "submission": profile_submission,
        "profile": profile_submission.profile,
        "review_url": review_url,
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **base_urls,
    }

    # Render email in coach's preferred language
    with translation.override(lang):
        user_name = profile_submission.profile.user.get_full_name()
        subject = _("New Profile Review Assignment - {name}").format(name=user_name)
        html_message = render_to_string(
            "crush_lu/emails/coach_assignment.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[coach.user.email],
        request=request,
        fail_silently=False,
    )


def send_profile_approved_notification(profile, request, coach_notes=None):
    """
    Notify user that their profile has been approved.

    Args:
        profile: CrushProfile object
        request: Django request object for domain detection
        coach_notes: Optional feedback from coach

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Check email preferences
    if not can_send_email(profile.user, "profile_updates"):
        logger.info(
            f"Skipping profile approved email to {profile.user.email} - user unsubscribed"
        )
        return 0

    # Get user's preferred language
    lang = get_user_preferred_language(user=profile.user, request=request, default="en")

    # Build language-prefixed URLs
    events_url = get_user_language_url(profile.user, "crush_lu:event_list", request)
    dashboard_url = get_user_language_url(profile.user, "crush_lu:dashboard", request)
    welcome_dashboard_url = f"{dashboard_url}?welcome=verified"
    coach_name = ""
    if getattr(profile, "assigned_coach_id", None) and profile.assigned_coach:
        coach_user = profile.assigned_coach.user
        coach_name = coach_user.first_name or coach_user.get_full_name() or ""

    context = get_email_context_with_unsubscribe(
        profile.user,
        request,
        first_name=profile.user.first_name or profile.display_name,
        coach_notes=coach_notes,
        coach_name=coach_name,
        # Read from the database: the paths that verify a member write it with
        # a queryset update, so the instance in hand may still say "".
        verification_method=type(profile)
        .objects.filter(pk=profile.pk)
        .values_list("verification_method", flat=True)
        .first(),
        events_url=events_url,
        welcome_dashboard_url=welcome_dashboard_url,
    )

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("You're verified. Welcome to Crush.lu!")
        html_message = render_to_string(
            "crush_lu/emails/profile_approved.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[profile.user.email],
        request=request,
        fail_silently=False,
    )


def send_profile_revision_request(profile, request, feedback):
    """
    Notify user that their profile needs revisions.

    Args:
        profile: CrushProfile object
        request: Django request object for domain detection
        feedback: Feedback message from coach

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Get user's preferred language
    lang = get_user_preferred_language(user=profile.user, request=request, default="en")

    # Build language-prefixed URLs
    edit_profile_url = get_user_language_url(
        profile.user, "crush_lu:edit_profile", request
    )

    # Get base footer URLs
    base_urls = get_email_base_urls(profile.user, request)

    context = {
        "user": profile.user,
        "first_name": profile.user.first_name,
        "feedback": feedback,
        "edit_profile_url": edit_profile_url,
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **base_urls,
    }

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Profile Review Feedback - Crush.lu")
        html_message = render_to_string(
            "crush_lu/emails/profile_revision_request.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[profile.user.email],
        request=request,
        fail_silently=False,
    )


def send_photo_revision_request(
    user, request=None, feedback="", photo_field="photo_1", *, reason="", photos=None
):
    """Ask for replacement photos; the profile itself stays as it is.

    A coach photo review leaves profile approval untouched, so unlike
    ``send_profile_revision_request`` this never asks for a resubmission.
    ``photos`` (``[{"photo_field", "reason"}]``) lists every photo of one
    reviewed member card, so the member gets one email naming each of them.
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    from .photo_review_reasons import photo_revision_items

    lang = get_user_preferred_language(user=user, request=request, default="en")
    with translation.override(lang):
        items = photo_revision_items(
            photos or [{"photo_field": photo_field, "reason": reason}]
        )
        if len(items) == 1 and feedback and not reason and not photos:
            # A caller-written message, not one of the standard reasons.
            items[0].update(advice=feedback, reason_label="")
        subject = (
            _("Please replace your profile photo")
            if len(items) == 1
            else _("Please replace %(count)s of your profile photos")
            % {"count": len(items)}
        )
        html_message = render_to_string(
            "crush_lu/emails/photo_revision_request.html",
            {
                "user": user,
                "first_name": user.first_name,
                "photos": items,
                "photo_slot_label": items[0]["slot_label"],
                "feedback": items[0]["advice"],
                "LANGUAGE_CODE": lang,
                "edit_profile_url": get_user_language_url(
                    user, "crush_lu:edit_profile", request
                )
                + "?section=photos",
                "social_links": get_social_links(),
                **get_email_base_urls(user, request),
            },
        )
    return send_domain_email(
        subject=subject,
        message=html_to_plain_text(html_message),
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_photo_review_retracted_notification(user, request=None):
    """Correct a withdrawn photo-revision request in the member's language."""
    from django.utils import translation
    from django.utils.translation import gettext as _

    lang = get_user_preferred_language(user=user, request=request, default="en")
    with translation.override(lang):
        subject = _("Photo revision request withdrawn")
        html_message = render_to_string(
            "crush_lu/emails/photo_review_retracted.html",
            {
                "user": user,
                "LANGUAGE_CODE": lang,
                "edit_profile_url": get_user_language_url(
                    user, "crush_lu:edit_profile", request
                ),
                "social_links": get_social_links(),
                **get_email_base_urls(user, request),
            },
        )
    return send_domain_email(
        subject=subject,
        message=html_to_plain_text(html_message),
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_photo_order_changed_notification(user, request=None, *, main_changed):
    """Tell a member, in their language, that a coach reordered their photos."""
    from django.utils import translation

    from crush_lu.notification_service import _photo_order_changed_text

    lang = get_user_preferred_language(user=user, request=request, default="en")
    with translation.override(lang):
        subject, body = _photo_order_changed_text(main_changed)
        html_message = render_to_string(
            "crush_lu/emails/photo_order_changed.html",
            {
                "user": user,
                "LANGUAGE_CODE": lang,
                "title": subject,
                "body": body,
                "photos_url": get_user_language_url(
                    user, "crush_lu:edit_profile", request
                )
                + "?section=photos",
                "social_links": get_social_links(),
                **get_email_base_urls(user, request),
            },
        )
    return send_domain_email(
        subject=subject,
        message=html_to_plain_text(html_message),
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_profile_rejected_notification(profile, request, reason):
    """
    Notify user that their profile has been rejected.

    Args:
        profile: CrushProfile object
        request: Django request object for domain detection
        reason: Rejection reason from coach

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Get user's preferred language
    lang = get_user_preferred_language(user=profile.user, request=request, default="en")

    # Get base footer URLs
    base_urls = get_email_base_urls(profile.user, request)

    context = {
        "user": profile.user,
        "first_name": profile.user.first_name,
        "reason": reason,
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **base_urls,
    }

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Profile Not Approved - Crush.lu")
        html_message = render_to_string(
            "crush_lu/emails/profile_rejected.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[profile.user.email],
        request=request,
        fail_silently=False,
    )


def send_profile_recontact_notification(profile, coach, request):
    """
    Notify user that their coach needs them to recontact for screening call.

    Args:
        profile: CrushProfile object
        coach: CrushCoach object
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Get user's preferred language
    lang = get_user_preferred_language(user=profile.user, request=request, default="en")

    # Get base footer URLs
    base_urls = get_email_base_urls(profile.user, request)

    # Determine coach contact phone: per-coach or global fallback
    if coach.phone_number:
        coach_contact_phone = coach.whatsapp_number
        coach_phone_available = True
    else:
        from .models import CrushSiteConfig

        try:
            config = CrushSiteConfig.get_config()
            coach_contact_phone = config.whatsapp_number
            coach_phone_available = config.whatsapp_enabled and bool(
                coach_contact_phone
            )
        except Exception:
            coach_contact_phone = ""
            coach_phone_available = False

    context = {
        "user": profile.user,
        "first_name": profile.user.first_name,
        "coach": coach,
        "coach_contact_phone": coach_contact_phone,
        "coach_phone_available": coach_phone_available,
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **base_urls,
    }

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Your Crush Coach Needs to Speak With You")
        html_message = render_to_string(
            "crush_lu/emails/profile_recontact.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[profile.user.email],
        request=request,
        fail_silently=False,
    )


def send_event_registration_confirmation(
    registration, request=None, *, email_type="event_seat_granted"
):
    """
    Send confirmation email for event registration.

    Args:
        registration: EventRegistration object
        request: Optional Django request object for domain detection.
                 If None, uses build_absolute_url() for URL generation
                 (e.g. when called from signal handlers).
        email_type: The can_send_email() type that gates this send.
                 Transactional by default (D1, Tom 2026-12-21): it confirms a
                 seat the member booked or paid for, so the "Event Reminders"
                 toggle does not silence it; the ban and the master
                 unsubscribe still do.

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Check email preferences
    if not can_send_email(registration.user, email_type):
        logger.info(
            "Skipping event registration email to user %s - opted out of %s",
            registration.user_id,
            email_type,
        )
        return 0

    # Get user's preferred language
    lang = get_user_preferred_language(
        user=registration.user, request=request, default="en"
    )

    if request:
        # Build language-prefixed URLs using request context
        event_url = get_user_language_url(
            registration.user,
            "crush_lu:event_detail",
            request,
            kwargs={"event_id": registration.event.id},
        )
        cancel_url = get_user_language_url(
            registration.user,
            "crush_lu:event_cancel",
            request,
            kwargs={"event_id": registration.event.id},
        )

        context = get_email_context_with_unsubscribe(
            registration.user,
            request,
            registration=registration,
            event=registration.event,
            event_url=event_url,
            cancel_url=cancel_url,
        )
    else:
        # No request context — build URLs without request (batch/signal usage)
        from .utils.i18n import build_absolute_url
        from .models import EmailPreference

        event_url = build_absolute_url(
            "crush_lu:event_detail",
            lang=lang,
            kwargs={"event_id": registration.event.id},
        )
        cancel_url = build_absolute_url(
            "crush_lu:event_cancel",
            lang=lang,
            kwargs={"event_id": registration.event.id},
        )

        email_prefs = EmailPreference.get_or_create_for_user(registration.user)
        unsubscribe_url = build_absolute_url(
            "crush_lu:email_unsubscribe",
            lang=lang,
            kwargs={"token": email_prefs.unsubscribe_token},
        )

        context = {
            "user": registration.user,
            "registration": registration,
            "event": registration.event,
            "event_url": event_url,
            "cancel_url": cancel_url,
            "unsubscribe_url": unsubscribe_url,
            "home_url": build_absolute_url("crush_lu:home", lang=lang),
            "about_url": build_absolute_url("crush_lu:about", lang=lang),
            "events_url": build_absolute_url("crush_lu:event_list", lang=lang),
            "settings_url": build_absolute_url("crush_lu:edit_profile", lang=lang)
            + "?section=account&sub=notifications",
            "social_links": get_social_links(),
            "LANGUAGE_CODE": lang,
        }

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Event Registration Confirmed - {title}").format(
            title=registration.event.title
        )
        html_message = render_to_string(
            "crush_lu/emails/event_registration_confirmation.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[registration.user.email],
        request=request,
        # Explicit domain for request-less callers (management commands, timer
        # sweeps, signals): get_domain_email_config falls back to the PowerUp
        # sender when it has neither a request nor a domain, so a Crush event
        # email would leave from the wrong brand. `request` still wins when it
        # is present, so this changes nothing for the view-driven paths.
        domain="crush.lu",
        fail_silently=False,
    )


def _receipt_recipient(payment):
    """Who the receipt is FOR — not who happened to open the checkout.

    Mirrors ``_payment_owner_ids`` in views_payments, deliberately: both
    checkout creators let staff act for a member and stamp
    ``user=request.user``, so ``payment.user`` on a staff-assisted purchase is
    the *staff* account. Sending there would mail the member's receipt to staff,
    in the staff member's language, and nothing at all to the person whose
    membership was just activated. The linked registration or membership wins
    wherever one exists; ``payment.user`` is the fallback only for unlinked rows
    (a donation) that name nobody else. Both now read ``payment.owner()``, the
    stamped buyer, and a buyer merged into another account is mailed at the
    account that survived: the duplicate is deactivated and its address may
    be an Apple relay nobody reads any more.
    """
    from django.contrib.auth import get_user_model

    from crush_lu.models import AccountMerge

    owner = payment.owner()
    if owner is None:
        return None
    surviving_id = AccountMerge.surviving_user_id(owner.pk)
    if surviving_id == owner.pk:
        return owner
    return get_user_model().objects.get(pk=surviving_id)


def _send_payment_receipt(
    payment, *, subject_message, template_name, request=None, recipient=None
):
    """Render and send a non-marketing receipt for one captured payment."""
    from django.utils import translation
    from django.utils.translation import gettext as _

    # NOT payment.user — see _receipt_recipient.
    user = recipient or _receipt_recipient(payment)
    if user is None:
        logger.error(
            "Cannot send payment receipt for transaction %s without a user", payment.id
        )
        return 0

    # ``request`` belongs to the staff member on an assisted purchase, so the
    # recipient's own stored preference is what must decide the language.
    lang = get_user_preferred_language(user=user, request=request, default="en")
    # Receipts are financial notices, not marketing: no unsubscribe context, and
    # a minimal context independent of CrushProfile so a legacy donation whose
    # profile was deleted still gets receipted. base_email.html guards the
    # unsubscribe block on `if unsubscribe_url`, so omitting it is correct.
    context = {
        "user": user,
        "payment": payment,
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        # base_email.html's footer defaults are UNPREFIXED (/about/, /events/),
        # and every member route lives under i18n_patterns. Without these the
        # body arrives in French while its own footer links resolve by browser
        # negotiation — an English page for a French-preferring member. Keyed on
        # the resolved recipient, so an assisted purchase still links in the
        # member's language, not the staff opener's.
        **get_email_base_urls(user, request),
    }

    with translation.override(lang):
        subject = _(subject_message)
        html_message = render_to_string(template_name, context)
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_premium_membership_payment_receipt(payment, request=None):
    """Send the buyer a receipt after a Premium membership is activated."""
    return _send_payment_receipt(
        payment,
        # gettext_noop, not a bare literal: the subject is translated at render
        # time via the variable above, which makemessages cannot extract. Without
        # this marker the msgid goes obsolete on the next run and every subject
        # silently reverts to English.
        subject_message=gettext_noop("Your Premium membership payment receipt"),
        template_name="crush_lu/emails/premium_membership_payment_receipt.html",
        request=request,
    )


def send_premium_payment_recovery_notice(payment, request=None, recipient=None):
    """Tell the member a captured Premium payment was not applied (#925).

    ``recipient`` is the case's recorded member: the membership's ``user`` is
    editable in the admin, and the notice must reach whom the case gates."""
    return _send_payment_receipt(
        payment,
        subject_message=gettext_noop("Payment received"),
        template_name="crush_lu/emails/premium_payment_recovery_notice.html",
        request=request,
        recipient=recipient,
    )


def send_donation_payment_receipt(payment, request=None):
    """Thank and receipt a member whose donation was captured."""
    return _send_payment_receipt(
        payment,
        subject_message=gettext_noop("Thank you for supporting Crush.lu"),
        template_name="crush_lu/emails/donation_payment_receipt.html",
        request=request,
    )


def send_founder_contribution_receipt(payment, request=None):
    """Thank and receipt a member whose founders' campaign payment was captured."""
    return _send_payment_receipt(
        payment,
        subject_message=gettext_noop("Welcome to the Crush.lu founders"),
        template_name="crush_lu/emails/founder_contribution_receipt.html",
        request=request,
    )


def send_event_waitlist_notification(registration, request=None):
    """
    Notify user they've been added to event waitlist.

    Args:
        registration: EventRegistration object
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent
    """
    from crush_lu.services.event_payments import online_payments_paused

    from django.utils import translation
    from django.utils.translation import gettext as _

    if not can_send_email(registration.user, "event_booking_update"):
        logger.info(
            "Skipping waitlist notification email to user %s: "
            "unsubscribed or banned",
            registration.user.pk,
        )
        return 0

    # Get user's preferred language
    lang = get_user_preferred_language(
        user=registration.user, request=request, default="en"
    )

    # Build language-prefixed URLs
    events_url = get_user_language_url(
        registration.user, "crush_lu:event_list", request
    )

    # Get base footer URLs
    base_urls = get_email_base_urls(registration.user, request)

    waitlist_position = registration.get_waitlist_position()

    # Use display_name for privacy (Luxembourg community)
    profile = getattr(registration.user, "crushprofile", None)
    display_name = profile.display_name if profile else registration.user.first_name

    context = {
        "user": registration.user,
        "registration": registration,
        "event": registration.event,
        "display_name": display_name,
        "waitlist_position": waitlist_position,
        "events_url": events_url,
        "online_payments_paused": online_payments_paused(),
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **base_urls,
    }

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Added to Waitlist - {title}").format(
            title=registration.event.title
        )
        html_message = render_to_string("crush_lu/emails/event_waitlist.html", context)
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[registration.user.email],
        request=request,
        # Explicit domain for request-less callers (management commands, timer
        # sweeps, signals): get_domain_email_config falls back to the PowerUp
        # sender when it has neither a request nor a domain, so a Crush event
        # email would leave from the wrong brand. `request` still wins when it
        # is present, so this changes nothing for the view-driven paths.
        domain="crush.lu",
        fail_silently=False,
    )


def send_event_payment_pending_notification(registration, request=None):
    """Tell the user their seat is reserved and payment is still outstanding.

    Sent instead of the confirmation email when a *paid* event is registered
    for. The seat is genuinely held at this point (see SEAT_HOLDING_STATUSES),
    so the wording promises the spot but not the confirmation -- the ordinary
    confirmation goes out later, from the SumUp return handler.

    Args:
        registration: EventRegistration object
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    from crush_lu.services.event_payments import online_payments_paused

    if not can_send_email(registration.user, "event_booking_update"):
        logger.info(
            "Skipping payment pending notification email to user %s: "
            "unsubscribed or banned",
            registration.user.pk,
        )
        return 0

    lang = get_user_preferred_language(
        user=registration.user, request=request, default="en"
    )
    # Emails do not run context processors, so the pause is passed in here.
    payments_paused = online_payments_paused()

    event_url = get_user_language_url(
        registration.user,
        "crush_lu:event_detail",
        request,
        kwargs={"event_id": registration.event.id},
    )

    base_urls = get_email_base_urls(registration.user, request)

    profile = getattr(registration.user, "crushprofile", None)
    display_name = profile.display_name if profile else registration.user.first_name

    context = {
        "user": registration.user,
        "registration": registration,
        "event": registration.event,
        "display_name": display_name,
        "amount": registration.event.registration_fee,
        "event_url": event_url,
        "online_payments_paused": payments_paused,
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **base_urls,
    }

    with translation.override(lang):
        if payments_paused:
            subject = _("Your spot is reserved - pay at the door - {title}").format(
                title=registration.event.title
            )
        else:
            subject = _("Payment required to confirm - {title}").format(
                title=registration.event.title
            )
        html_message = render_to_string(
            "crush_lu/emails/event_payment_pending.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[registration.user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_event_cancellation_confirmation(
    user, event, request, credits=None, *, awaiting_resale=False, cash_refunded=False
):
    """
    Send confirmation email for event cancellation.

    Args:
        user: User object
        event: MeetupEvent object
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    from .services.credits import late_window_hours, resale_share_percent

    if not can_send_email(user, "event_booking_update"):
        logger.info(
            "Skipping cancellation confirmation email to user %s: "
            "unsubscribed or banned",
            user.pk,
        )
        return 0

    # Get user's preferred language
    lang = get_user_preferred_language(user=user, request=request, default="en")

    # Build language-prefixed URLs
    events_url = get_user_language_url(user, "crush_lu:event_list", request)

    # Get base footer URLs
    base_urls = get_email_base_urls(user, request)

    credits = list(credits or [])
    context = {
        "user": user,
        "event": event,
        "events_url": events_url,
        "credit_total": sum(credit.amount_cents for credit in credits) / 100,
        "credit_issued": bool(credits),
        "awaiting_resale": awaiting_resale,
        # Read from settings like the on-site policy note
        # (_cancellation_policy_note.html); Terms §7.3 stays fixed legal copy.
        "late_window_hours": late_window_hours(),
        "resale_share_percent": resale_share_percent(),
        # The payment was refunded to the member's card outside Django (SumUp
        # dashboard / terminal, reconciled by reconcile_sumup_payments).
        "cash_refunded": cash_refunded,
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **base_urls,
    }

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Registration Cancelled - {title}").format(title=event.title)
        html_message = render_to_string(
            "crush_lu/emails/event_cancellation.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_event_cancelled_by_organiser(
    registration,
    credits,
    request=None,
    *,
    recipient_user=None,
    mark_notified=True,
):
    """Tell one affected member that the organiser cancelled their event."""
    from django.utils import translation
    from django.utils.translation import gettext as _

    credits = list(credits)
    user = recipient_user or registration.user
    lang = get_user_preferred_language(user=user, request=request, default="en")
    cash_refund_available = any(
        credit.cash_refund_still_available for credit in credits
    )
    context = {
        "user": user,
        "registration": registration,
        "event": registration.event,
        "credits": credits,
        "has_credit": bool(credits),
        "credit_lines": [
            {
                "amount": format_cents(credit.amount_cents),
                "expires_at": credit.expires_at,
            }
            for credit in credits
        ],
        "credit_total": sum(credit.amount_cents for credit in credits) / 100,
        "cash_refund_available": cash_refund_available,
        "cash_refund_option_closed": (
            any(credit.cash_refund_eligible for credit in credits)
            and not cash_refund_available
        ),
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **get_email_base_urls(user, request),
    }

    with translation.override(lang):
        subject = _("{title} won't be going ahead — what happens next").format(
            title=registration.event.title
        )
        html_message = render_to_string(
            "crush_lu/emails/event_cancelled_by_organiser.html", context
        )
        plain_message = html_to_plain_text(html_message)

    sent = send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )
    if sent and mark_notified:
        registration.__class__.objects.filter(pk=registration.pk).update(
            organiser_cancellation_notified_at=timezone.now()
        )
    return sent


def send_curated_group_payment_remedy(registration, credits, request=None):
    """Tell a payer that a stale curated group did not become a paid seat."""
    from django.utils import translation
    from django.utils.translation import gettext as _

    credits = list(credits)
    user = registration.user
    lang = get_user_preferred_language(user=user, request=request, default="en")
    cash_refund_available = any(
        credit.cash_refund_still_available for credit in credits
    )
    context = {
        "user": user,
        "registration": registration,
        "event": registration.event,
        "credits": credits,
        "has_credit": bool(credits),
        "credit_lines": [
            {
                "amount": format_cents(credit.amount_cents),
                "expires_at": credit.expires_at,
            }
            for credit in credits
        ],
        "credit_total": sum(credit.amount_cents for credit in credits) / 100,
        "cash_refund_available": cash_refund_available,
        "cash_refund_option_closed": (
            any(credit.cash_refund_eligible for credit in credits)
            and not cash_refund_available
        ),
        "credit_funded": bool(credits)
        and all(credit.restored_from_credit_id for credit in credits),
        "reselection_possible": (
            registration.event.curated_rounds_started_at is None
            and timezone.now() < registration.event.date_time
        ),
        "events_url": get_user_language_url(user, "crush_lu:event_list", request),
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **get_email_base_urls(user, request),
    }

    with translation.override(lang):
        subject = _("Your payment for {title} was returned").format(
            title=registration.event.title
        )
        html_message = render_to_string(
            "crush_lu/emails/curated_group_payment_remedy.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_refund_after_cancellation_notice(registration, withdrawn_cents, request=None):
    """Tell a member that the payment for an already-cancelled seat was refunded.

    Sent by ``reconcile_sumup_payments`` when a refund taken outside Django
    (SumUp dashboard / terminal) lands on a registration that was already
    cancelled — the cancellation signal sends nothing in that case.
    ``withdrawn_cents`` is the unspent Crush Credit the sweep voided because
    the cash went back instead; 0 means no credit was affected.
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    user = registration.user
    lang = get_user_preferred_language(user=user, request=request, default="en")
    context = {
        "user": user,
        "event": registration.event,
        "credit_withdrawn": withdrawn_cents > 0,
        "withdrawn_total": withdrawn_cents / 100,
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **get_email_base_urls(user, request),
    }
    with translation.override(lang):
        subject = _("Your payment for {title} was returned").format(
            title=registration.event.title
        )
        html_message = render_to_string(
            "crush_lu/emails/event_payment_refunded.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_curated_group_withdrawal_notice(registration, request=None):
    """Tell an unpaid applicant that their application is back in the pool."""
    from django.utils import translation
    from django.utils.translation import gettext as _

    user = registration.user
    lang = get_user_preferred_language(user=user, request=request, default="en")
    context = {
        "user": user,
        "registration": registration,
        "event": registration.event,
        "event_url": get_user_language_url(
            user,
            "crush_lu:event_detail",
            request,
            kwargs={"event_id": registration.event_id},
        ),
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **get_email_base_urls(user, request),
    }

    with translation.override(lang):
        subject = _("Your application for {title} is being reconsidered").format(
            title=registration.event.title
        )
        html_message = render_to_string(
            "crush_lu/emails/curated_group_withdrawal.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_curated_group_coach_alert(user, event, *, reason, count=0, request=None):
    """Tell one of the event's coaches that a curated group needs a decision."""
    from django.utils import translation

    from .notification_service import curated_group_coach_alert_text

    lang = get_user_preferred_language(user=user, request=request, default="en")
    context = {
        "user": user,
        "event": event,
        "reason": reason,
        "coach_event_url": get_user_language_url(
            user,
            "crush_lu:coach_event_detail",
            request,
            kwargs={"event_id": event.pk},
        )
        + "?status=groups",
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **get_email_base_urls(user, request),
    }

    with translation.override(lang):
        subject, body = curated_group_coach_alert_text(event, reason, count)
        context["alert_body"] = body
        html_message = render_to_string(
            "crush_lu/emails/curated_group_coach_alert.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_simple_notice(user, *, subject, lines, link, button):
    """A short work email to a coach or the team: a few lines and one button.

    The caller translates; the surrounding template follows its language.
    """
    context = {
        "user": user,
        "subject": subject,
        "lines": lines,
        "link": link,
        "button": button,
        "LANGUAGE_CODE": get_language() or "en",
        "social_links": get_social_links(),
        **get_email_base_urls(user, None),
    }
    html_message = render_to_string("crush_lu/emails/simple_notice.html", context)
    return send_domain_email(
        subject=subject,
        message=html_to_plain_text(html_message),
        html_message=html_message,
        recipient_list=[user.email],
        domain="crush.lu",
        fail_silently=False,
    )


def send_curated_group_not_selected_notice(registration, request=None):
    """Tell an applicant that the selection closed without a place for them.

    Like the reserve notice it gives no reason specific to the member: no
    headcount, no gender or preference shortage.
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    user = registration.user
    lang = get_user_preferred_language(user=user, request=request, default="en")
    context = {
        "user": user,
        "registration": registration,
        "event": registration.event,
        "events_url": get_user_language_url(user, "crush_lu:event_list", request),
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **get_email_base_urls(user, request),
    }

    with translation.override(lang):
        subject = _("Your application for {title}").format(
            title=registration.event.title
        )
        html_message = render_to_string(
            "crush_lu/emails/curated_group_not_selected.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_curated_group_reserve_notice(registration, request=None):
    """Tell an applicant left out of the invited groups that they stay in the pool.

    Deliberately says nothing about why: no headcount, no gender or preference
    shortage, and no claim that the decision is final, because a later
    reprojection can still place them.
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    user = registration.user
    lang = get_user_preferred_language(user=user, request=request, default="en")
    context = {
        "user": user,
        "registration": registration,
        "event": registration.event,
        "event_url": get_user_language_url(
            user,
            "crush_lu:event_detail",
            request,
            kwargs={"event_id": registration.event_id},
        ),
        "LANGUAGE_CODE": lang,
        "social_links": get_social_links(),
        **get_email_base_urls(user, request),
    }

    with translation.override(lang):
        subject = _("Your application for {title} stays in the pool").format(
            title=registration.event.title
        )
        html_message = render_to_string(
            "crush_lu/emails/curated_group_reserve.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_event_reminder(registration, request=None, days_until_event=1):
    """
    Send event reminder email.

    Args:
        registration: EventRegistration object
        request: Optional Django request (None when called from the scheduled
            `send_event_reminders` sweep, which has no HTTP context)
        days_until_event: Number of days until event

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _, ngettext

    # Check email preferences
    if not can_send_email(registration.user, "event_reminders"):
        logger.info(
            f"Skipping event reminder email to {registration.user.email} - user unsubscribed"
        )
        return 0

    # Get user's preferred language
    lang = get_user_preferred_language(
        user=registration.user, request=request, default="en"
    )

    # Build language-prefixed URLs
    event_url = get_user_language_url(
        registration.user,
        "crush_lu:event_detail",
        request,
        kwargs={"event_id": registration.event.id},
    )
    cancel_url = get_user_language_url(
        registration.user,
        "crush_lu:event_cancel",
        request,
        kwargs={"event_id": registration.event.id},
    )

    context = get_email_context_with_unsubscribe(
        registration.user,
        request,
        registration=registration,
        event=registration.event,
        days_until_event=days_until_event,
        event_url=event_url,
        cancel_url=cancel_url,
    )

    # Render email in user's preferred language
    with translation.override(lang):
        days_text = ngettext("%(days)d day", "%(days)d days", days_until_event) % {
            "days": days_until_event
        }
        subject = _("Event Reminder - {title} in {days}").format(
            title=registration.event.title, days=days_text
        )
        html_message = render_to_string("crush_lu/emails/event_reminder.html", context)
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[registration.user.email],
        request=request,
        # Explicit domain for request-less callers (management commands, timer
        # sweeps, signals): get_domain_email_config falls back to the PowerUp
        # sender when it has neither a request nor a domain, so a Crush event
        # email would leave from the wrong brand. `request` still wins when it
        # is present, so this changes nothing for the view-driven paths.
        domain="crush.lu",
        fail_silently=False,
    )


def send_event_attendance_check(registration, request=None):
    """Ask a member holding an unpaid seat whether they are still coming.

    Sent ~2 days before a paid event by the ``send_event_reminders`` sweep.
    Transactional (``TRANSACTIONAL_EMAIL_TYPES``): it reaches members who
    switched off event reminders, and returns 0 without sending only for a
    banned account or the master unsubscribe.

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    from crush_lu.services.event_payments import online_payments_paused

    if not can_send_email(registration.user, "event_attendance_check"):
        logger.info(
            f"Skipping attendance check to {registration.user.email} - user unsubscribed"
        )
        return 0

    lang = get_user_preferred_language(
        user=registration.user, request=request, default="en"
    )
    user = registration.user
    event = registration.event

    event_url = get_user_language_url(
        user, "crush_lu:event_detail", request, kwargs={"event_id": event.id}
    )
    cancel_url = get_user_language_url(
        user, "crush_lu:event_cancel", request, kwargs={"event_id": event.id}
    )
    # The answer is given signed in on the event page (in the app or on the
    # site), never from the email itself. This login-gated address records
    # nothing on GET: it sends an expired session through login, then on to
    # the event page's prompt.
    confirm_url = get_user_language_url(
        user,
        "crush_lu:event_attendance_confirm",
        request,
        kwargs={"event_id": event.id},
    )

    profile = getattr(user, "crushprofile", None)
    display_name = profile.display_name if profile else user.first_name

    context = get_email_context_with_unsubscribe(
        user,
        request,
        registration=registration,
        event=event,
        display_name=display_name,
        amount=event.registration_fee,
        event_url=event_url,
        cancel_url=cancel_url,
        confirm_url=confirm_url,
        online_payments_paused=online_payments_paused(),
    )

    with translation.override(lang):
        subject = _("Are you still coming to {title}?").format(title=event.title)
        html_message = render_to_string(
            "crush_lu/emails/event_attendance_check.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_event_checkout_reminder(registration, request=None):
    """The one "finish your payment" email for an abandoned online checkout.

    Sent by ``release_abandoned_event_checkouts`` about 15 minutes after the
    member left the Mollie payment page, while the seat is still held. The
    button opens the event page, whose "Pay now" opens a fresh checkout.
    Transactional (``TRANSACTIONAL_EMAIL_TYPES``): returns 0 without sending
    only for a banned account or the master unsubscribe.

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    from crush_lu.services.abandoned_checkouts import RELEASE_AFTER_REMINDER

    if not can_send_email(registration.user, "event_checkout_reminder"):
        logger.info(
            "Skipping checkout reminder for registration %s - user unsubscribed",
            registration.pk,
        )
        return 0

    user = registration.user
    event = registration.event
    lang = get_user_preferred_language(user=user, request=request, default="en")
    event_url = get_user_language_url(
        user, "crush_lu:event_detail", request, kwargs={"event_id": event.id}
    )
    profile = getattr(user, "crushprofile", None)
    display_name = profile.display_name if profile else user.first_name

    context = get_email_context_with_unsubscribe(
        user,
        request,
        registration=registration,
        event=event,
        display_name=display_name,
        amount=event.registration_fee,
        event_url=event_url,
        hold_minutes=int(RELEASE_AFTER_REMINDER.total_seconds() // 60),
    )

    with translation.override(lang):
        subject = _("Your seat for {title} is still waiting").format(title=event.title)
        html_message = render_to_string(
            "crush_lu/emails/event_checkout_reminder.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def send_released_seat_credit(registration, credits, request=None):
    """Tell a member their payment, which landed after their unpaid seat was
    released and the event filled, is now Crush Credit (cash on request).

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    if not can_send_email(registration.user, "event_released_seat_credit"):
        return 0

    user = registration.user
    event = registration.event
    lang = get_user_preferred_language(user=user, request=request, default="en")
    profile = getattr(user, "crushprofile", None)
    display_name = profile.display_name if profile else user.first_name
    credits = list(credits)

    context = get_email_context_with_unsubscribe(
        user,
        request,
        registration=registration,
        event=event,
        display_name=display_name,
        credit_total=sum(credit.amount_cents for credit in credits) / 100,
        cash_refund_eligible=any(credit.cash_refund_eligible for credit in credits),
        event_url=get_user_language_url(
            user, "crush_lu:event_detail", request, kwargs={"event_id": event.id}
        ),
        events_url=get_user_language_url(user, "crush_lu:event_list", request),
    )

    with translation.override(lang):
        subject = _("Your payment for {title} is now Crush Credit").format(
            title=event.title
        )
        html_message = render_to_string(
            "crush_lu/emails/event_released_seat_credit.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        fail_silently=False,
    )


def google_review_url_for(registration):
    """The Google review deep link for an attendee, or "" for anyone else.

    Gated on ``status == "attended"`` — the status ``views_checkin`` sets in the
    same save as ``checked_in_at``, and the one the recap/feedback sweeps
    already select on. A no-show, a waitlisted member or a cancelled
    registration must never be asked to publicly review an event they did not
    experience. Gating here rather than in the callers means a future
    admin-triggered resend inherits the rule for free.

    Deliberately **not** gated on sentiment. Crush.lu runs its own feedback
    form, and showing the Google link only to people who rated the event highly
    is review gating: it violates Google's Business Profile policy and can cost
    the listing. Every attendee gets the same link, or nobody does.
    """
    from .services.google_business_profile import get_review_url

    if getattr(registration, "status", "") != "attended":
        return ""
    return get_review_url()


def _recap_lobby_admissible(user):
    """Read-only twin of ``event_lobby.is_recap_admissible`` (attended guest).

    ``is_recap_admissible`` resolves the member's lobby participation, which
    admits them (a write). The decision it makes is the same read: the member
    passes ``participant_gate`` (a lobby participant, or admissible on the
    spot), or is a Connect guest who could still onboard
    (``GATE_NOT_ONBOARDED`` / ``GATE_NO_MEMBERSHIP``) and may learn the lobby
    exists. A test pins this against ``is_recap_admissible``.
    """
    from .services.event_lobby import (
        GATE_NO_MEMBERSHIP,
        GATE_NOT_ONBOARDED,
        may_learn_lobby_exists,
        participant_gate,
    )

    ok, reason = participant_gate(user)
    if ok:
        return True
    return reason in (GATE_NOT_ONBOARDED, GATE_NO_MEMBERSHIP) and (
        may_learn_lobby_exists(user)
    )


# The recap sweep mails every attendee of an event in one run, and each mail
# needs the same answer ("who at this event is recap-admissible?"), so it is
# worked out once per event and shared for a few minutes. Per mail it would be
# one participant_gate() per candidate (each one or two LuxID EXISTS queries),
# i.e. quadratic in the attendee count inside a synchronous request.
_RECAP_LOBBY_ADMISSIBLE_TTL = 300


def _recap_lobby_admissible_ids(event):
    """User ids of the event's attended members who are recap-admissible.

    One pass over the attendees (``_recap_lobby_admissible`` each), cached per
    event, so a sweep costs O(attendees) gate checks rather than O(attendees²).
    A member who onboards inside the TTL shows up on the next refresh; the
    email is advisory, so that lag is harmless.
    """
    from .models import EventRegistration

    key = f"recap_lobby_admissible:{event.pk}"
    ids = cache.get(key)
    if ids is None:
        registrations = EventRegistration.objects.filter(
            event=event, status="attended"
        ).select_related("user__crushprofile", "user__crush_connect_membership")
        ids = {
            reg.user_id for reg in registrations if _recap_lobby_admissible(reg.user)
        }
        cache.set(key, ids, _RECAP_LOBBY_ADMISSIBLE_TTL)
    return ids


def _recap_can_pick_attendees(registration):
    """Would the attendee page offer this member a pick right now?

    The recap's "make your picks" nudge for a member with no activity must lead
    somewhere, so this mirrors ``views_connections.event_attendees`` and
    ``request_connection`` (read-only, no writes):

    * the viewer passes ``can_make_connections`` (verified attendee; a
      door-rejected or profile-less member is bounced off the page);
    * a "My Crush!" declaration is left (``crushes_remaining``: one per event,
      and every post-event pick is a crush lead, so a member who already
      declared has nothing left to pick, even though the private lead is hidden
      from the activity counts above);
    * at least one other attendee exists whom ``request_connection`` would
      accept: attended with a verified profile (the recipient needs the same
      ``can_make_connections``), not blocked or hidden by an encounter
      removal, and not already a counterpart on this event. The page offers
      the pick button only to an attendee with no connection row at all
      (``connection_status is None``): a row the viewer sent counts in every
      status (``request_connection`` refuses any same-direction row, and a
      declined one renders as non-actionable), and so does a row they received
      except a private, pre-``shared`` crush lead, which the page hides from
      its recipient.

    While the Event Lobby recap is open, ``request_connection`` sends a pair to
    the lobby recap instead of creating a crush lead when BOTH sides are
    recap-admissible (``crush_flow_decision``). Such a candidate is not a pick,
    but a member outside the lobby (no Connect membership or LuxID) is not
    affected at all. Whether someone is admissible is answered read-only by
    ``_recap_lobby_admissible_ids`` (once per event, cached);
    ``is_recap_admissible`` itself admits members to the lobby (a write), which
    an email must not do.
    """
    from .models import EventConnection, EventRegistration
    from .services.blocking import blocked_user_ids
    from .services.crush_leads import crushes_remaining
    from .services.event_lobby import (
        PHASE_RECAP,
        event_lobby_phase,
        hidden_encounter_user_ids,
        lobby_feature_enabled,
    )

    user = registration.user
    event = registration.event

    if not registration.can_make_connections:
        return False
    if crushes_remaining(user, event) <= 0:
        return False
    already_sent_to = EventConnection.objects.filter(
        requester=user, event=event
    ).values("recipient_id")
    already_received_from = (
        EventConnection.objects.filter(recipient=user, event=event)
        .excluding_unshared_crushes()
        .values("requester_id")
    )
    candidates = (
        EventRegistration.objects.filter(
            event=event,
            status="attended",
            user__crushprofile__verification_status="verified",
        )
        .exclude(user=user)
        .exclude(user_id__in=blocked_user_ids(user))
        .exclude(user_id__in=hidden_encounter_user_ids(user))
        .exclude(user_id__in=already_sent_to)
        .exclude(user_id__in=already_received_from)
    )
    if lobby_feature_enabled() and event_lobby_phase(event) == PHASE_RECAP:
        admissible_ids = _recap_lobby_admissible_ids(event)
        if user.pk in admissible_ids:
            # Pairs where both sides are admissible go to the lobby recap, so
            # only a candidate who is not admissible is still a pick.
            return candidates.exclude(user_id__in=admissible_ids).exists()
    return candidates.exists()


def send_event_recap(registration, request=None):
    """
    Send a 24h post-event recap email to an attendee.

    Highlights mutual matches and outstanding incoming connection requests,
    and nudges the user back to the attendees page before the connection
    deadline. Idempotent via EventRegistration.recap_sent_at on the caller side.

    Args:
        registration: EventRegistration with status='attended'
        request: Optional Django request

    Returns:
        int: Number of emails sent (0 if skipped due to opt-out)
    """
    from django.utils import translation
    from django.utils.translation import gettext as _
    from .models import EventConnection

    if not can_send_email(registration.user, "event_reminders"):
        logger.info(
            f"Skipping event recap email to {registration.user.email} - user unsubscribed"
        )
        return 0

    user = registration.user
    event = registration.event

    # Compute counts. Use annotate_is_visible_mutual to avoid N+1 — and to
    # keep mutual-derived metrics flow-aware: pre-`shared` crush rows are
    # excluded from the outgoing/mutual calculation (the "two-way interest"
    # line must never confirm a private reciprocal) and from the incoming
    # waiting count (one more channel that would announce a private crush).
    outgoing_qs = (
        EventConnection.objects.filter(event=event, requester=user)
        .exclude(status="declined")
        .excluding_unshared_crushes()
    )
    outgoing_qs = outgoing_qs.annotate_is_visible_mutual()
    outgoing_count = outgoing_qs.count()
    mutual_match_count = sum(1 for c in outgoing_qs if c.is_mutual_annotated)

    incoming_count = (
        EventConnection.objects.filter(event=event, recipient=user, status="pending")
        .excluding_unshared_crushes()
        .count()
    )

    has_action = mutual_match_count > 0 or incoming_count > 0

    can_pick_attendees = _recap_can_pick_attendees(registration)

    lang = get_user_preferred_language(user=user, request=request, default="en")

    attendees_url = get_user_language_url(
        user,
        "crush_lu:event_attendees",
        request,
        kwargs={"event_id": event.id},
    )
    events_url = get_user_language_url(
        user,
        "crush_lu:my_events",
        request,
    )

    # Event Lobby branch (decision 2026-07-18): a lobby participant gets the
    # "confirm who you met" CTA while the 48h recap is open; a checked-in,
    # LuxID-capable non-member (§5.3's may-learn guest) gets a "Finish Crush
    # Connect" nudge for next time. Everyone keeps the attendees link —
    # named connections stay open to all attendees.
    from .services.event_lobby import (
        GATE_NO_MEMBERSHIP,
        GATE_NOT_ONBOARDED,
        PHASE_RECAP,
        event_lobby_phase,
        lobby_feature_enabled,
        may_learn_lobby_exists,
        participant_gate,
        resolve_participation,
    )

    lobby_recap_url = ""
    connect_nudge_url = ""
    connect_nudge_opens_recap = False
    if lobby_feature_enabled():
        in_recap = event_lobby_phase(event) == PHASE_RECAP
        if in_recap and resolve_participation(user, event) is not None:
            lobby_recap_url = get_user_language_url(
                user,
                "crush_lu:event_lobby",
                request,
                kwargs={"event_id": event.id},
            )
        else:
            # Nudge only genuinely not-onboarded, LuxID-capable guests. Any
            # other gate denial (coach exclusion, revoked consent, lost
            # verification) must render as if no lobby state existed at all.
            gate_ok, gate_reason = participant_gate(user)
            if (
                not gate_ok
                and gate_reason in (GATE_NO_MEMBERSHIP, GATE_NOT_ONBOARDED)
                and may_learn_lobby_exists(user)
            ):
                connect_nudge_url = get_user_language_url(
                    user,
                    "crush_lu:crush_connect_onboarding",
                    request,
                )
                if in_recap:
                    connect_nudge_url = f"{connect_nudge_url}?event_id={event.pk}"
                    connect_nudge_opens_recap = True

    context = get_email_context_with_unsubscribe(
        user,
        request,
        registration=registration,
        event=event,
        mutual_match_count=mutual_match_count,
        outgoing_count=outgoing_count,
        incoming_count=incoming_count,
        has_action=has_action,
        can_pick_attendees=can_pick_attendees,
        attendees_url=attendees_url,
        events_url=events_url,
        lobby_recap_url=lobby_recap_url,
        connect_nudge_url=connect_nudge_url,
        connect_nudge_opens_recap=connect_nudge_opens_recap,
        google_review_url=google_review_url_for(registration),
    )

    with translation.override(lang):
        subject = _("Recap of {title}").format(title=event.title)
        html_message = render_to_string("crush_lu/emails/event_recap.html", context)
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        # Batch sends (send_event_recaps) have no request: without an explicit
        # domain the config falls back to the PowerUp sender — recaps must
        # always leave from the Crush brand.
        domain="crush.lu",
        fail_silently=False,
    )


def send_event_feedback_request(registration, request=None):
    """
    Send a post-event feedback survey email to an attendee.

    Args:
        registration: EventRegistration with status='attended'
        request: Optional Django request (None when called from mgmt commands)

    Returns:
        int: Number of emails sent (0 if skipped due to opt-out)
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    if not can_send_email(registration.user, "event_reminders"):
        logger.info(
            f"Skipping feedback request email to {registration.user.email} - user unsubscribed"
        )
        return 0

    lang = get_user_preferred_language(
        user=registration.user, request=request, default="en"
    )

    feedback_url = get_user_language_url(
        registration.user,
        "crush_lu:event_feedback",
        request,
        kwargs={"event_id": registration.event.id},
    )

    context = get_email_context_with_unsubscribe(
        registration.user,
        request,
        registration=registration,
        event=registration.event,
        feedback_url=feedback_url,
        google_review_url=google_review_url_for(registration),
    )

    with translation.override(lang):
        subject = _("How was {title}?").format(title=registration.event.title)
        html_message = render_to_string(
            "crush_lu/emails/event_feedback_request.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[registration.user.email],
        request=request,
        # Explicit domain for request-less callers (management commands, timer
        # sweeps, signals): get_domain_email_config falls back to the PowerUp
        # sender when it has neither a request nor a domain, so a Crush event
        # email would leave from the wrong brand. `request` still wins when it
        # is present, so this changes nothing for the view-driven paths.
        domain="crush.lu",
        fail_silently=False,
    )


def send_profile_submission_notifications(submission, request, add_message_func=None):
    """
    Send all notifications for a new profile submission.

    This is a convenience function that handles:
    1. Sending confirmation email to the user
    2. Sending assignment notification to the coach (if assigned)

    Used by both create_profile and edit_profile views to avoid code duplication.

    Args:
        submission: ProfileSubmission object
        request: Django request object
        add_message_func: Optional function to add messages (e.g., messages.warning)
                         Called with (message_text) if email fails

    Returns:
        dict: {'user_email_sent': bool, 'coach_email_sent': bool}
    """
    result = {"user_email_sent": False, "coach_email_sent": False}
    user = submission.profile.user

    # Send confirmation email to user
    try:
        email_result = send_profile_submission_confirmation(user, request)
        result["user_email_sent"] = email_result > 0
        logger.info(f"✅ Profile submission email sent to {user.email}: {email_result}")
    except Exception as e:
        logger.error(
            f"❌ Failed to send profile submission confirmation to {user.email}: {e}",
            exc_info=True,
        )
        if add_message_func:
            add_message_func(
                "Profile submitted! (Email notification may have failed - check your spam folder)"
            )

    # Send notification to assigned coach if one was assigned
    if submission.coach:
        try:
            email_result = send_coach_assignment_notification(
                submission.coach, submission, request
            )
            result["coach_email_sent"] = email_result > 0
            logger.info(
                f"✅ Coach assignment email sent to {submission.coach.user.email}: {email_result}"
            )
        except Exception as e:
            logger.error(
                f"❌ Failed to send coach assignment notification: {e}", exc_info=True
            )

    return result


def send_new_connection_request_notification(recipient, connection, requester, request):
    """
    Notify user that someone wants to connect with them.

    Args:
        recipient: User object (who receives the connection request)
        connection: EventConnection object
        requester: User object (who sent the request)
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Check email preferences
    if not can_send_email(recipient, "new_connections"):
        logger.info(
            f"Skipping connection request email to {recipient.email} - user unsubscribed"
        )
        return 0

    # Get user's preferred language
    lang = get_user_preferred_language(user=recipient, request=request, default="en")

    # Get requester display name
    if hasattr(requester, "crushprofile"):
        requester_name = requester.crushprofile.display_name
    else:
        requester_name = requester.first_name

    # Get event info
    event = connection.event
    event_title = event.title if event else "a Crush.lu event"
    event_date = (
        event.date_time.strftime("%B %d, %Y") if event and event.date_time else ""
    )

    # Build connections URL with language prefix
    connections_url = get_user_language_url(
        recipient, "crush_lu:my_connections", request
    )

    context = get_email_context_with_unsubscribe(
        recipient,
        request,
        first_name=recipient.first_name,
        requester_name=requester_name,
        event_title=event_title,
        event_date=event_date,
        connections_url=connections_url,
    )

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Someone wants to connect with you!")
        html_message = render_to_string(
            "crush_lu/emails/new_connection_request.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[recipient.email],
        request=request,
        fail_silently=False,
    )


def send_connect_week_request_notification(recipient, weekly_request, request=None):
    """
    Email the recipient of a Connect Week request that someone chose them.

    Args:
        recipient: User object (the request's recipient)
        weekly_request: ConnectWeeklyRequest object
        request: Optional Django request. None outside a view; URLs then
            build against the canonical crush.lu domain and the sender is
            picked by explicit domain (same pattern as send_event_reminder).

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    if not can_send_email(recipient, "new_connections"):
        logger.info(
            "Skipping Connect Week request email to user %s - user unsubscribed",
            recipient.pk,
        )
        return 0

    lang = get_user_preferred_language(user=recipient, request=request, default="en")

    requester = weekly_request.requester
    if hasattr(requester, "crushprofile"):
        requester_name = requester.crushprofile.display_name
    else:
        requester_name = requester.first_name

    inbox_url = get_user_language_url(recipient, "crush_lu:connect_week_inbox", request)

    context = get_email_context_with_unsubscribe(
        recipient,
        request,
        first_name=recipient.first_name,
        requester_name=requester_name,
        inbox_url=inbox_url,
        expires_at=timezone.localtime(weekly_request.expires_at),
    )

    with translation.override(lang):
        subject = _("%(name)s wants to get to know you") % {"name": requester_name}
        html_message = render_to_string(
            "crush_lu/emails/connect_week_request.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[recipient.email],
        request=request,
        domain=None if request is not None else "crush.lu",
        fail_silently=False,
    )


def send_real_person_contact_request(check, request=None):
    """
    Ask a member a coach has just claimed how and when the coach may reach them.

    A "profile_updates" email, so the member's category switch, master
    unsubscribe and ban are all honoured. Sent from the claim's on_commit
    callback (services.real_person_contact), which records whether it went.

    Args:
        check: ConnectRealPersonCheck with ``profile__user`` and ``coach__user``
        request: Optional Django request; None builds crush.lu URLs.

    Returns:
        int: Number of emails sent (0 when the member's settings refuse it)
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    from .services.real_person_check import real_person_badge_visible

    recipient = check.profile.user
    if not recipient.email or not can_send_email(recipient, "profile_updates"):
        logger.info("Skipping real-person contact request email for check %s", check.pk)
        return 0

    lang = get_user_preferred_language(user=recipient, request=request, default="en")
    coach_name = check.coach.user.first_name
    context = get_email_context_with_unsubscribe(
        recipient,
        request,
        first_name=recipient.first_name,
        coach_name=coach_name,
        is_admission=check.purpose == "connect_week",
        badge_visible=real_person_badge_visible(),
        contact_url=get_user_language_url(
            recipient,
            "crush_lu:crush_connect_real_person_contact",
            request,
            kwargs={"check_id": check.pk},
        ),
    )
    with translation.override(lang):
        subject = _("%(coach)s, your Crush coach, would like a short call") % {
            "coach": coach_name
        }
        html_message = render_to_string(
            "crush_lu/emails/real_person_contact_request.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[recipient.email],
        request=request,
        domain=None if request is not None else "crush.lu",
        fail_silently=False,
    )


def send_connect_week_request_reminder(recipient, weekly_request, request=None):
    """
    Email the recipient once that a Connect Week request is still open.

    Sent by the hourly sweep, so ``request`` is normally None: URLs build
    against the canonical crush.lu domain and the sender is picked by domain.

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    if not can_send_email(recipient, "new_connections"):
        logger.info(
            "Skipping Connect Week request reminder to user %s - user unsubscribed",
            recipient.pk,
        )
        return 0

    lang = get_user_preferred_language(user=recipient, request=request, default="en")

    requester = weekly_request.requester
    if hasattr(requester, "crushprofile"):
        requester_name = requester.crushprofile.display_name
    else:
        requester_name = requester.first_name

    inbox_url = get_user_language_url(recipient, "crush_lu:connect_week_inbox", request)

    context = get_email_context_with_unsubscribe(
        recipient,
        request,
        first_name=recipient.first_name,
        requester_name=requester_name,
        inbox_url=inbox_url,
        expires_at=timezone.localtime(weekly_request.expires_at),
    )

    with translation.override(lang):
        subject = _("%(name)s is waiting for your answer") % {"name": requester_name}
        html_message = render_to_string(
            "crush_lu/emails/connect_week_request_reminder.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[recipient.email],
        request=request,
        domain=None if request is not None else "crush.lu",
        fail_silently=False,
    )


def send_connection_accepted_notification(recipient, connection, accepter, request):
    """
    Notify user that their connection request was accepted.

    Args:
        recipient: User object (who sent the original request)
        connection: EventConnection object
        accepter: User object (who accepted the request)
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Check email preferences
    if not can_send_email(recipient, "new_connections"):
        logger.info(
            f"Skipping connection accepted email to {recipient.email} - user unsubscribed"
        )
        return 0

    # Get user's preferred language
    lang = get_user_preferred_language(user=recipient, request=request, default="en")

    # Get accepter display name
    if hasattr(accepter, "crushprofile"):
        accepter_name = accepter.crushprofile.display_name
    else:
        accepter_name = accepter.first_name

    # Get event info
    event = connection.event
    event_title = event.title if event else "a Crush.lu event"

    # Build connection detail URL with language prefix
    connection_url = get_user_language_url(
        recipient,
        "crush_lu:connection_detail",
        request,
        kwargs={"connection_id": connection.id},
    )

    context = get_email_context_with_unsubscribe(
        recipient,
        request,
        first_name=recipient.first_name,
        accepter_name=accepter_name,
        event_title=event_title,
        connection_url=connection_url,
    )

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("Your connection request was accepted!")
        html_message = render_to_string(
            "crush_lu/emails/connection_accepted.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[recipient.email],
        request=request,
        fail_silently=False,
    )


def send_mutual_match_email(recipient, connection, other_user, request):
    """
    Notify a user that an event connection became mutual ("It's a Match!").

    Both attendees independently requested each other; the backend has already
    fast-tracked the connection (same-gender → ``shared``, cross-gender →
    ``accepted`` with a coach assigned). This email differs from the generic
    "your request was accepted" notification in copy and CTA.

    Args:
        recipient: User receiving the email
        connection: EventConnection from recipient's perspective
        other_user: the other half of the match
        request: Django request for domain detection
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    if not can_send_email(recipient, "new_connections"):
        logger.info(
            f"Skipping mutual match email to {recipient.email} - user unsubscribed"
        )
        return 0

    lang = get_user_preferred_language(user=recipient, request=request, default="en")

    if hasattr(other_user, "crushprofile"):
        other_name = other_user.crushprofile.display_name
    else:
        other_name = other_user.first_name

    event = connection.event
    event_title = event.title if event else "a Crush.lu event"

    is_same_gender = connection.is_same_gender
    coach = connection.assigned_coach
    coach_name = coach.user.first_name if coach and coach.user else ""

    connection_url = get_user_language_url(
        recipient,
        "crush_lu:connection_detail",
        request,
        kwargs={"connection_id": connection.id},
    )

    context = get_email_context_with_unsubscribe(
        recipient,
        request,
        first_name=recipient.first_name,
        other_name=other_name,
        event_title=event_title,
        connection_url=connection_url,
        is_same_gender=is_same_gender,
        coach_name=coach_name,
        is_swipe_match=connection.flow == "swipe",
    )

    with translation.override(lang):
        subject = _("It's a match! 🎉")
        html_message = render_to_string("crush_lu/emails/mutual_match.html", context)
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[recipient.email],
        request=request,
        fail_silently=False,
    )


def send_new_message_notification(recipient, message, request):
    """
    Notify user that they received a new message.

    Args:
        recipient: User object (who receives the message)
        message: ConnectionMessage object
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    # Check email preferences
    if not can_send_email(recipient, "new_messages"):
        logger.info(
            f"Skipping new message email to {recipient.email} - user unsubscribed"
        )
        return 0

    # Get user's preferred language
    lang = get_user_preferred_language(user=recipient, request=request, default="en")

    # Get sender display name
    sender = message.sender
    if hasattr(sender, "crushprofile"):
        sender_name = sender.crushprofile.display_name
    else:
        sender_name = sender.first_name

    # Truncate message for preview
    message_preview = message.message[:100]
    if len(message.message) > 100:
        message_preview += "..."

    # Build connection URL with language prefix
    connection_url = get_user_language_url(
        recipient,
        "crush_lu:connection_detail",
        request,
        kwargs={"connection_id": message.connection.id},
    )

    context = get_email_context_with_unsubscribe(
        recipient,
        request,
        first_name=recipient.first_name,
        sender_name=sender_name,
        message_preview=message_preview,
        connection_url=connection_url,
    )

    # Render email in user's preferred language
    with translation.override(lang):
        subject = _("New message from {name}").format(name=sender_name)
        html_message = render_to_string("crush_lu/emails/new_message.html", context)
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[recipient.email],
        request=request,
        fail_silently=False,
    )


# =============================================================================
# PROFILE COMPLETION REMINDER EMAILS
# =============================================================================


def get_users_needing_reminder(reminder_type):
    """
    Get users who need a specific profile completion reminder.

    Uses configurable timing from settings.PROFILE_REMINDER_TIMING.

    Logic (windows are 48h wide so one missed daily tick is retried, not
    dropped — see settings.PROFILE_REMINDER_TIMING):
    - 24h: Created 24-72h ago, completion_status incomplete, no 24h reminder sent
    - 72h: Created 72-120h ago, incomplete, has 24h but no 72h reminder
    - 7d: Created 7-9d ago, incomplete, has 72h but no 7d reminder

    Args:
        reminder_type: One of '24h', '72h', '7d'

    Returns:
        QuerySet of User objects
    """
    from django.conf import settings
    from django.utils import timezone
    from django.contrib.auth.models import User

    # Get timing config
    timing = getattr(settings, "PROFILE_REMINDER_TIMING", {})
    if reminder_type not in timing:
        logger.error(f"Unknown reminder type: {reminder_type}")
        return User.objects.none()

    min_hours = timing[reminder_type]["min_hours"]
    max_hours = timing[reminder_type]["max_hours"]

    now = timezone.now()
    min_created = now - timezone.timedelta(hours=max_hours)
    max_created = now - timezone.timedelta(hours=min_hours)

    # Incomplete statuses that need reminders
    incomplete_statuses = ["not_started", "step1", "step2", "step3", "step4"]

    # Get users with incomplete profiles in the time window. Exclude anyone we
    # must not contact: a ban keeps the CrushProfile but sets user.is_active
    # False and data_consent.crushlu_banned True, and a profile deactivation
    # sets crushprofile.is_active False — can_send_email() only checks
    # EmailPreference, so those users would otherwise still be emailed. (Codex P1)
    #
    # Also require crushlu_consent_given: create_crush_profile_on_login lazily
    # creates an incomplete CrushProfile for an existing cross-domain account on
    # its first crush.lu login, while ConsentMiddleware redirects it to confirm
    # consent. If the user never confirms, crushlu_consent_given stays False (the
    # signal default) and we must not send profile-completion outreach for a
    # profile layer they haven't consented to. Requiring =True also drops users
    # with no data_consent row at all, which is correct — no consent recorded.
    # (Codex P1)
    # verification_status is the source of truth: an already submitted or
    # verified member whose legacy step marker was reset by a later edit is
    # not an unfinished profile.
    users = (
        User.objects.filter(
            is_active=True,
            crushprofile__completion_status__in=incomplete_statuses,
            crushprofile__verification_status="incomplete",
            crushprofile__is_active=True,
            crushprofile__created_at__gte=min_created,
            crushprofile__created_at__lte=max_created,
            data_consent__crushlu_consent_given=True,
        )
        .exclude(
            # Exclude users who already got this reminder type
            profile_reminders__reminder_type=reminder_type
        )
        .exclude(
            data_consent__crushlu_banned=True,
        )
    )

    # For 72h and 7d, require the previous reminder to have been sent AND to
    # have been sent long enough ago to preserve the intended cadence. Checking
    # only that the prior row exists is not enough: with the widened drain
    # windows a backlog-recovered profile (e.g. a 6-day-old signup that only
    # gets its 24h nudge today) already satisfies every later stage's created_at
    # window, so it would receive 24h, then 72h, then 7d on three consecutive
    # daily sweeps. Gate the next stage on the prior reminder's sent_at plus the
    # same spacing an on-time profile sees — the difference of the two stages'
    # min_hours (24h->72h = 48h, 72h->7d = 96h). (Codex P2)
    prior_type = {"72h": "24h", "7d": "72h"}.get(reminder_type)
    if prior_type:
        min_gap_hours = min_hours - timing[prior_type]["min_hours"]
        prior_sent_cutoff = now - timezone.timedelta(hours=min_gap_hours)
        users = users.filter(
            profile_reminders__reminder_type=prior_type,
            profile_reminders__sent_at__lte=prior_sent_cutoff,
        )

    # Oldest PROFILES first so that when a run's send limit / time budget can't
    # clear the whole backlog, the users closest to ageing out of max_hours are
    # served first. Order by crushprofile.created_at — the same timestamp
    # eligibility and expiry use — NOT User.date_joined: create_crush_profile_
    # on_login (crush_lu/signals.py) lazily creates a CrushProfile when an old
    # cross-domain account first logs into crush.lu, so date_joined can be far
    # older than the profile and would push a genuinely near-expiry profile
    # behind a freshly-created one. Annotate the profile timestamp and order by
    # the annotation so SELECT DISTINCT ... ORDER BY stays valid on PostgreSQL
    # (the ordering expression is then part of the select list); pk is a stable
    # tiebreaker. (Codex P2)
    from django.db.models import F

    return (
        users.annotate(_reminder_profile_created=F("crushprofile__created_at"))
        .distinct()
        .order_by("_reminder_profile_created", "pk")
    )


# =============================================================================
# JOURNEY GIFT EMAIL NOTIFICATIONS
# =============================================================================


def send_journey_gift_notification(gift, request):
    """
    Send notification email to gift recipient when a journey gift is created.

    The email includes the QR code, gift details, and a direct claim link.
    Only sends if recipient_email is provided on the gift.

    Args:
        gift: JourneyGift instance
        request: Django request object for domain detection

    Returns:
        int: Number of emails sent (1 on success, 0 if no email or failure)
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    if not gift.recipient_email:
        logger.info(
            f"No recipient email for gift {gift.gift_code}, skipping notification"
        )
        return 0

    # Get sender's preferred language (fall back to English)
    sender_lang = "en"
    try:
        if hasattr(gift.sender, "crushprofile") and gift.sender.crushprofile:
            sender_lang = gift.sender.crushprofile.preferred_language or "en"
    except Exception:
        pass

    # Get sender name
    sender_name = gift.sender.first_name or gift.sender.username

    # Build claim URL - gift landing page with language prefix
    protocol = "https" if request.is_secure() else "http"
    domain = request.get_host()

    # Use reverse() with override() for proper language-prefixed URLs
    with translation.override(sender_lang):
        claim_url_path = reverse(
            "crush_lu:gift_landing", kwargs={"gift_code": gift.gift_code}
        )
        home_url_path = reverse("crush_lu:home")
        about_url_path = reverse("crush_lu:about")
        events_url_path = reverse("crush_lu:event_list")

    claim_url = f"{protocol}://{domain}{claim_url_path}"
    home_url = f"{protocol}://{domain}{home_url_path}"
    about_url = f"{protocol}://{domain}{about_url_path}"
    events_url = f"{protocol}://{domain}{events_url_path}"

    # Get QR code URL (may be None if not generated yet)
    qr_code_url = None
    if gift.qr_code_image:
        try:
            qr_code_url = gift.qr_code_image.url
            # Make absolute URL if needed
            if qr_code_url and not qr_code_url.startswith("http"):
                qr_code_url = f"{protocol}://{domain}{qr_code_url}"
        except Exception as e:
            logger.warning(f"Could not get QR code URL for gift {gift.gift_code}: {e}")

    context = {
        "recipient_name": gift.recipient_name,
        "sender_name": sender_name,
        "sender_message": gift.sender_message,
        "claim_url": claim_url,
        "qr_code_url": qr_code_url,
        "gift_code": gift.gift_code,
        "home_url": home_url,
        "about_url": about_url,
        "events_url": events_url,
        "social_links": get_social_links(),
    }

    # Render email template in sender's preferred language
    with translation.override(sender_lang):
        subject = _("{sender_name} has created a magical journey for you!").format(
            sender_name=sender_name
        )
        html_message = render_to_string(
            "crush_lu/emails/journey_gift_notification.html", context
        )
        plain_message = html_to_plain_text(html_message)

    try:
        return send_domain_email(
            subject=subject,
            message=plain_message,
            html_message=html_message,
            recipient_list=[gift.recipient_email],
            request=request,
            fail_silently=False,
        )
    except Exception as e:
        logger.error(
            f"Failed to send gift notification email to {gift.recipient_email}: {e}",
            exc_info=True,
        )
        return 0


# =============================================================================
# PROFILE COMPLETION REMINDER EMAILS
# =============================================================================


def send_profile_incomplete_reminder(user, reminder_type, request=None):
    """
    Send a profile completion reminder email.

    Args:
        user: User object
        reminder_type: One of '24h', '72h', '7d'
        request: Optional Django request object. If None, creates a mock request.

    Returns:
        bool: True if email was sent successfully
    """
    from django.utils import timezone, translation
    from django.utils.translation import gettext as _
    from .models import CrushProfile, ProfileReminder, UserActivity, EmailPreference
    from .onboarding import unfinished_stage
    from .services.coach_call_expectation import coach_call_expected
    from .services.verification_nudges import entry_events_context

    # Check email preferences
    if not can_send_email(user, "profile_updates"):
        logger.info(
            f"Skipping profile reminder to {user.email} - user unsubscribed from profile_updates"
        )
        return False

    # Get user's profile
    try:
        profile = user.crushprofile
    except CrushProfile.DoesNotExist:
        logger.warning(f"User {user.id} has no CrushProfile, skipping reminder")
        return False

    # Don't send reminders for profiles that are already submitted or verified
    if profile.verification_status in ("pending", "verified"):
        logger.info(
            f"User {user.email} already has verification_status={profile.verification_status}, skipping"
        )
        return False

    # Select template based on reminder type
    template_map = {
        "24h": "crush_lu/emails/profile_incomplete_24h.html",
        "72h": "crush_lu/emails/profile_incomplete_72h.html",
        "7d": "crush_lu/emails/profile_incomplete_final.html",
    }
    template = template_map.get(reminder_type)
    if not template:
        logger.error(f"Unknown reminder type: {reminder_type}")
        return False

    # Concurrency guard (Codex P2). This helper is invoked by both the daily
    # timer sweep and the superuser panel (crush_lu/admin/profile_reminders.py),
    # and it delivers the email *before* recording the ProfileReminder row — so
    # two paths that both pass eligibility could each send before either writes
    # the row. First skip if a staggered concurrent path already recorded it;
    # then take a short-lived per-user cache claim to close the send-before-
    # insert window for a truly simultaneous path. The row is still written only
    # on success, so a crashed run leaves no false "sent" record — the claim
    # (5 min TTL) simply expires and the reminder is retried on the next run.
    if ProfileReminder.objects.filter(user=user, reminder_type=reminder_type).exists():
        logger.info(
            f"{reminder_type} reminder already recorded for {user.email}; skipping"
        )
        return False

    claim_key = f"profile_reminder_claim:{user.id}:{reminder_type}"
    claim = cache.add(claim_key, "1", 300)
    if claim is False:
        # Key present -> another path is delivering this reminder right now.
        logger.info(
            f"{reminder_type} reminder for {user.email} is already in flight; "
            "skipping"
        )
        return False
    # claim is True (we hold it) or None (cache unavailable — Redis down with
    # IGNORE_EXCEPTIONS returns None, not raise). On an outage, fail open: the
    # ProfileReminder row check above still dedups staggered paths, so proceed
    # rather than skip the send. Only release a claim we actually took.
    claim_held = claim is True

    # Get user's preferred language for email content
    lang = getattr(profile, "preferred_language", "en") or "en"

    # The button opens the step the member is on (smart resume).
    # Need to handle case where request is None
    if request:
        profile_url = get_user_language_url(user, "crush_lu:onboarding_entry", request)
        context = get_email_context_with_unsubscribe(
            user,
            request,
            profile_url=profile_url,
        )
    else:
        # Create minimal context for batch sending without request
        # Use reverse() with override() for proper language-prefixed URLs
        from .utils.i18n import build_absolute_url

        profile_url = build_absolute_url("crush_lu:onboarding_entry", lang=lang)

        # Get or create email preferences for unsubscribe URL
        email_prefs = EmailPreference.get_or_create_for_user(user)
        unsubscribe_url = build_absolute_url(
            "crush_lu:email_unsubscribe",
            lang=lang,
            kwargs={"token": email_prefs.unsubscribe_token},
        )

        context = {
            "user": user,
            "profile_url": profile_url,
            "unsubscribe_url": unsubscribe_url,
            "home_url": build_absolute_url("crush_lu:home", lang=lang),
            "about_url": build_absolute_url("crush_lu:about", lang=lang),
            "events_url": build_absolute_url("crush_lu:event_list", lang=lang),
            "settings_url": build_absolute_url("crush_lu:edit_profile", lang=lang)
            + "?section=account&sub=notifications",
            "social_links": get_social_links(),
        }

    context["greeting_name"] = normalize_greeting_name(user.first_name)
    # Coaches also call members who never finished the profile steps.
    context["coach_call_expected"] = coach_call_expected(profile)
    context["luxid_connected"] = profile.has_luxid_connected
    # What the member has to do next. Two in three stop at the phone number, so
    # an email about photos would ask for a step they cannot reach yet.
    stage = context["stage"] = unfinished_stage(profile)
    if reminder_type == "7d":
        context["entry_events"] = entry_events_context(lang)

    # Render email and send in user's preferred language
    # Use translation.override() for thread-safety
    with translation.override(lang):
        # Subject lines - translated based on user's language
        subject_map = {
            ("24h", "phone"): _("Next step: verify your phone number"),
            ("24h", "profile"): _("Next step: your Crush.lu profile"),
            ("24h", "submit"): _("Your Crush.lu profile is ready to submit"),
            ("72h", "phone"): _("No code yet? Here's how to continue"),
            ("72h", "profile"): _("Your profile doesn't have to be perfect"),
            ("72h", "submit"): _("One step left: submit your Crush.lu profile"),
        }
        subject = subject_map.get(
            (reminder_type, stage), _("Our last reminder about your Crush.lu profile")
        )

        # Render email template in user's language
        html_message = render_to_string(template, context)
        plain_message = html_to_plain_text(html_message)

    # Send email
    try:
        result = send_domain_email(
            subject=subject,
            message=plain_message,
            html_message=html_message,
            recipient_list=[user.email],
            request=request,
            # Batch runs (management command, admin panel) pass request=None;
            # without an explicit domain the config falls back to powerup.lu.
            domain="crush.lu",
            fail_silently=False,
        )

        if result > 0:
            # Record reminder sent
            ProfileReminder.objects.create(
                user=user,
                reminder_type=reminder_type,
            )
            # Durable dedup now exists — release the in-flight claim.
            if claim_held:
                cache.delete(claim_key)

            # Update UserActivity if it exists
            try:
                activity = user.activity
                activity.last_reminder_sent = timezone.now()
                activity.reminders_sent_count += 1
                activity.save(
                    update_fields=["last_reminder_sent", "reminders_sent_count"]
                )
            except UserActivity.DoesNotExist:
                pass

            logger.info(
                f"Sent {reminder_type} profile reminder to {user.email} (lang={lang})"
            )
            return True
        else:
            # Nothing delivered — release the claim so it retries next run.
            if claim_held:
                cache.delete(claim_key)
            logger.warning(f"Email send returned 0 for {user.email}")
            return False

    except Exception as e:
        # Send failed — release the claim so the reminder isn't dropped.
        if claim_held:
            cache.delete(claim_key)
        logger.error(
            f"Failed to send {reminder_type} reminder to {user.email}: {e}",
            exc_info=True,
        )
        return False


def send_crush_connect_catalogue_welcome(user, request):
    """
    Confirm catalogue entry to a candidate-track member (LuxID, no Premium)
    right after they finish Crush Connect onboarding.

    During a limited beta they may not yet enter Connect Week, so this confirms
    that their catalogue opt-in succeeded. Failures never block the flow.

    Returns:
        int: Number of emails sent (1 on success, 0 on failure)
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    try:
        lang = get_user_preferred_language(user=user, request=request, default="en")

        premium_url = get_user_language_url(
            user, "crush_lu:premium_choose_coach", request
        )
        dashboard_url = get_user_language_url(user, "crush_lu:dashboard", request)
        profile = getattr(user, "crushprofile", None)
        context = get_email_context_with_unsubscribe(
            user,
            request,
            first_name=user.first_name,
            premium_url=premium_url,
            dashboard_url=dashboard_url,
            has_luxid_connected=bool(profile and profile.has_luxid_connected),
            has_attended_event=bool(profile and profile.has_attended_event),
        )

        with translation.override(lang):
            subject = _("You're in Crush Connect")
            html_message = render_to_string(
                "crush_lu/emails/crush_connect_catalogue_welcome.html", context
            )
            plain_message = html_to_plain_text(html_message)

        return send_domain_email(
            subject=subject,
            message=plain_message,
            html_message=html_message,
            recipient_list=[user.email],
            request=request,
            fail_silently=True,
        )
    except Exception as e:
        logger.error(
            f"Failed to send Crush Connect catalogue welcome to {user.email}: {e}",
            exc_info=True,
        )
        return 0


# =============================================================================
# CRUSH CREDIT EXPIRY REMINDER
# =============================================================================


def send_crush_credit_expiry_reminder(user, credits, request=None):
    """Warn a member that some of their Crush Credit is about to expire.

    One email per USER per sweep run, not one per credit: ``credits`` is
    every credit of theirs that entered the reminder window in *this* run
    (see ``send_crush_credit_expiry_reminders``), so a member holding two
    credits expiring the same week gets one email listing both, not two
    separate ones. ``credit_lines`` mirrors the shape
    ``send_event_cancelled_by_organiser`` already renders for multi-credit
    context.

    Idempotency is the CALLER's job, not this function's: a credit is
    reminded at most once ever (``CrushCreditExpiryReminder`` is a
    ``OneToOne``), and the sweep only writes that row for a credit actually
    included in a successfully-sent email here.

    ``can_send_email`` is asked about an email_type with no dedicated
    ``EmailPreference`` column ("crush_credit_expiry"); ``can_send`` falls
    back to ``True`` for any type it does not recognise, so this is gated
    only by the master ``unsubscribed_all`` switch — deliberately: this is a
    financial notice about the member's own money, not marketing, so it does
    not ride the "profile_updates" or "marketing" toggles.

    Returns:
        int: number of emails sent (1 on success, 0 on skip/failure)
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    credits = list(credits)
    if not credits:
        return 0

    if not can_send_email(user, "crush_credit_expiry"):
        logger.info(
            f"Skipping Crush Credit expiry reminder to {user.email} - unsubscribed"
        )
        return 0

    lang = get_user_preferred_language(user=user, request=request, default="en")

    context = get_email_context_with_unsubscribe(
        user,
        request,
        # A financial notice may go to a member whose profile-only deletion
        # purged their preferences; it must not recreate them (no link then).
        create_preferences=False,
        first_name=user.first_name,
        credit_lines=[
            {
                "amount": format_cents(credit.remaining_cents),
                "expires_at": credit.expires_at,
                "cash_refund_available": credit.cash_refund_still_available,
            }
            for credit in credits
        ],
        credit_total=sum(credit.remaining_cents for credit in credits) / 100,
    )

    with translation.override(lang):
        subject = _("Your Crush Credit expires soon")
        html_message = render_to_string(
            "crush_lu/emails/crush_credit_expiry_reminder.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        # Batch sender (management command) has no request — without an
        # explicit domain the config falls back to the PowerUp sender.
        domain="crush.lu",
        fail_silently=False,
    )


# Crush Connect beta launch waves (Task 13.4). Imported by
# ``send_connect_beta_invites`` and by the tests; the numbers are the ones the
# 2026-08-21 production pool audit segmented the 295-person waitlist into.
CONNECT_BETA_WAVE_CONNECT_WEEK = 1  # event-verified (incl. dual): full Connect Week
CONNECT_BETA_WAVE_IN_THE_MIX = 2  # LuxID-only: visible, can accept and chat
CONNECT_BETA_WAVE_UNVERIFIED = 3  # on the waitlist, not yet verified for Connect
CONNECT_BETA_WAVES = (
    CONNECT_BETA_WAVE_CONNECT_WEEK,
    CONNECT_BETA_WAVE_IN_THE_MIX,
    CONNECT_BETA_WAVE_UNVERIFIED,
)

# Where each wave's single CTA button points. Wave 1 lands on the Connect Week
# itself (they can start immediately); wave 2 on their catalogue status (the
# Week would only bounce them — ``cycle_access_open`` is False without event
# verification); wave 3 on the dashboard, whose Connect strip renders the
# verification tier's two routes.
_CONNECT_BETA_CTA_URL_NAME = {
    CONNECT_BETA_WAVE_CONNECT_WEEK: "crush_lu:connect_week_home",
    CONNECT_BETA_WAVE_IN_THE_MIX: "crush_lu:crush_connect_catalogue_status",
    CONNECT_BETA_WAVE_UNVERIFIED: "crush_lu:dashboard",
}


def send_connect_beta_invite(user, wave, request=None):
    """Invite one waitlist member into the Crush Connect beta.

    ``wave`` is one of ``CONNECT_BETA_WAVES`` and selects the body copy: the
    active Connect Week (1), In the Mix (2), or how to get verified (3).

    Consent is the waitlist row's own ``notification_preference`` ("wants to be
    notified when Crush Connect launches"), which the caller filters on — an
    explicit, specific opt-in to exactly this message. On top of that, only the
    master ``unsubscribed_all`` switch applies here: ``can_send_email`` is
    asked about an email_type with no ``EmailPreference`` column
    ("connect_beta_invite") and ``can_send`` returns True for any type it does
    not recognise, the same deliberate arrangement
    ``send_crush_credit_expiry_reminder`` uses.

    Deliberately NOT gated on "marketing". ``email_marketing`` defaults to
    False for GDPR, and almost nobody turns it on — routing this through it
    would silently deliver ~zero invites to a waitlist that individually asked
    to be told. The specific opt-in is the stronger consent, not a weaker one.

    It grants nothing: see the note on
    ``CrushConnectWaitlist.beta_invited_at`` for why an invite must never
    touch ``selected_as_tester``.

    Idempotency is the CALLER's job (``send_connect_beta_invites`` stamps
    ``beta_invited_at`` only after this returns 1), mirroring
    ``send_crush_credit_expiry_reminder``.

    Returns:
        int: number of emails sent (1 on success, 0 on skip/failure)
    """
    from django.utils import translation
    from django.utils.translation import gettext as _

    if wave not in CONNECT_BETA_WAVES:
        raise ValueError(f"Unknown Connect beta wave: {wave!r}")

    if not can_send_email(user, "connect_beta_invite"):
        logger.info(f"Skipping Connect beta invite to {user.email} - unsubscribed")
        return 0

    # A ban sets ``user.is_active`` False and a deactivation sets
    # ``crushprofile.is_active`` False; ``can_send_email`` reads neither, since
    # it only consults EmailPreference. Same P1 as
    # ``send_profile_completion_reminders``, and re-read here rather than
    # trusted from the caller's snapshot for the same mid-run reason as the
    # pause and exclusion checks below. ``crushprofile`` may not exist at all,
    # which must not block the send.
    from django.contrib.auth.models import User

    from .models import CrushProfile

    if not User.objects.filter(pk=user.pk, is_active=True).exists():
        logger.info(
            "Skipping Connect beta invite to %s - account is not active", user.email
        )
        return 0
    if CrushProfile.objects.filter(user=user, is_active=False).exists():
        logger.info(
            "Skipping Connect beta invite to %s - profile is deactivated", user.email
        )
        return 0

    # ``delete_crushlu_profile_only`` deletes the CrushProfile but keeps the
    # Django user active, so neither guard above sees it; the permanent bar it
    # sets is ``crushlu_banned``. Without this, a member who deleted their
    # Crush.lu presence would still be mailed a launch invite.
    from .models import UserDataConsent

    if UserDataConsent.objects.filter(user=user, crushlu_banned=True).exists():
        logger.info(
            "Skipping Connect beta invite to %s - Crush.lu access is banned",
            user.email,
        )
        return 0

    # Re-read the pause at send time, not only when the caller built its cohort.
    # A wave is up to 200 sends off one materialised list, so a member who hits
    # pause while the run is working through the earlier recipients would
    # otherwise still be mailed by that same run. This is a fresh query (the
    # cohort only select_related's the profile), which is the point.
    #
    # Placed beside the unsubscribe guard rather than in the command so it
    # covers every caller, and returning 0 reuses the established contract:
    # the caller leaves the row un-stamped, so reactivating restores the member
    # to a future wave instead of silently consuming their slot.
    # NB: query, do NOT traverse ``user.crush_connect_membership``. That is a
    # reverse OneToOne whose descriptor caches, so on a ``user`` instance that
    # already touched it the attribute hands back a STALE object — measured:
    # the cached copy reported is_paused False while the row said True. A guard
    # reading the cache re-checks nothing, and worse, does so nondeterministically
    # depending on how the caller built its queryset.
    #
    # The same reasoning covers ``excluded_by_coach``: a coach can hit the panic
    # button while a wave is working through its list, and the cohort's snapshot
    # would not know. Read both flags in one query -- and read the exclusion
    # FIRST, so a member who is both excluded and paused is logged as the
    # moderation action rather than as their own preference.
    from .models.crush_connect import CrushConnectMembership

    membership_state = (
        CrushConnectMembership.objects.filter(user=user)
        .values_list("excluded_by_coach", "paused_at")
        .first()
    )
    if membership_state is not None:
        excluded_by_coach, paused_at = membership_state
        if excluded_by_coach:
            logger.info(
                "Skipping Connect beta invite to %s - excluded by a coach", user.email
            )
            return 0
        if paused_at is not None:
            logger.info(
                "Skipping Connect beta invite to %s - paused Crush Connect", user.email
            )
            return 0

    cta_url = get_user_language_url(user, _CONNECT_BETA_CTA_URL_NAME[wave], request)
    dashboard_url = get_user_language_url(user, "crush_lu:dashboard", request)

    context = get_email_context_with_unsubscribe(
        user,
        request,
        first_name=user.first_name,
        wave=wave,
        cta_url=cta_url,
        dashboard_url=dashboard_url,
    )

    lang = get_user_preferred_language(user=user, request=request, default="en")
    with translation.override(lang):
        if wave == CONNECT_BETA_WAVE_UNVERIFIED:
            subject = _("Two steps to Crush Connect")
        else:
            subject = _("Crush Connect is open for you")
        html_message = render_to_string(
            "crush_lu/emails/connect_beta_invite.html", context
        )
        plain_message = html_to_plain_text(html_message)

    return send_domain_email(
        subject=subject,
        message=plain_message,
        html_message=html_message,
        recipient_list=[user.email],
        request=request,
        # Batch sender (management command) has no request — without an
        # explicit domain the config falls back to the PowerUp sender.
        domain="crush.lu",
        fail_silently=False,
        email_purpose="campaign",
    )
