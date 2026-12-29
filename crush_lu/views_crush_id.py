"""Crush ID: the member's verification, approval and personal-data space.

Fourth menu pillar beside Events, Crush Connect and Coaching (thread "Make
Verification its own menu section", 2026-11-23). Step 1 is a hub that shows
the member's verification level and links to the existing pages; the pages
themselves move under /id/ in later steps.

Internal access levels (separate from the four checks shown to a member):
  1 Account            - signed up, phone confirmed
  2 Approved           - profile and photos approved (coach call, LuxID or
                         event door). Event tickets and Crush Connect.
  3 Identity confirmed - a coach saw the member: coach-attested event
                         check-in or Connect video check. Connect Week and
                         Coaching Blind Dates. LuxID alone does not count: it
                         approves and puts a member in the Connect mix, but
                         Connect Week needs a real-life check (Tom,
                         2026-11-23).
"""

from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from crush_lu.decorators import crush_login_required
from crush_lu.ios_app_utils import premium_active_here, premium_hidden


def identity_confirmed(user, profile):
    """Level 3: a coach-attested event check-in or a valid video check."""
    from crush_lu.services.connect_verification import human_verification_method

    if not profile or not profile.is_approved:
        return False
    return bool(human_verification_method(user))


def verification_level(user, profile):
    if profile is None:
        return 0
    if profile.is_approved:
        return 3 if identity_confirmed(user, profile) else 2
    return 1 if profile.phone_verified else 0


def _coach_call_offered(profile):
    """Whether the verify page offers this member a coach call right now.

    The call is switched off by default (it is becoming a Premium step), so
    the status card must not name a third way the next page does not show.
    """
    from crush_lu.services.verification_call_request import can_request_coach_call

    return can_request_coach_call(profile)


def _next_step(user, profile, level):
    """One next action for the status card: (title, body, url, label)."""
    from crush_lu.services.coach_call_expectation import coach_call_expected
    from crush_lu.services.verification_funnel import funnel_visible

    if profile is None or profile.verification_status == "incomplete":
        return (
            _("Finish your profile"),
            _("Complete and submit your profile to start your verification."),
            reverse("crush_lu:onboarding_entry"),
            _("Continue setup"),
        )
    if profile.verification_status == "rejected":
        return (
            _("Your profile was not approved"),
            _("See the details and what you can do next."),
            reverse("crush_lu:profile_rejected"),
            _("View details"),
        )
    if not profile.is_approved and coach_call_expected(profile):
        return (
            _("A coach will call you"),
            _(
                "One of our coaches calls you to verify your profile. Don't want "
                "to wait? Use LuxID or come to an event."
            ),
            reverse("crush_lu:crush_id_verify"),
            _("See your options"),
        )
    if not profile.is_approved:
        return (
            _("Get approved"),
            (
                _(
                    "Pick one way to get verified: LuxID, coming to an event, or a "
                    "call with a coach. You only need one."
                )
                if _coach_call_offered(profile)
                else _(
                    "Pick one way to get verified: LuxID or coming to an event. "
                    "You only need one."
                )
            ),
            reverse("crush_lu:crush_id_verify"),
            _("Choose how to get verified"),
        )
    if level < 3:
        if funnel_visible(user):
            return (
                _("Confirm your identity"),
                _(
                    "A short video check with a coach opens Connect Week. "
                    "Checking in with a coach at an event works too."
                ),
                reverse("crush_lu:crush_id_verify"),
                _("Open video check"),
            )
        return (
            _("Confirm your identity"),
            _(
                "Check in with a coach at a Crush.lu event to earn the gold "
                "badge and open Connect Week."
            ),
            reverse("crush_lu:event_list"),
            _("Browse events"),
        )
    return None


def _status_title(profile, level):
    if level >= 2:
        return _("Verified and approved")
    if profile is None or profile.verification_status == "incomplete":
        return _("Profile not finished")
    if profile.verification_status == "rejected":
        return _("Not approved")
    return _("Profile submitted, not verified yet")


def _check_rows(profile, verification):
    """The four private checks. They can coexist even when only one public
    badge is shown."""
    from crush_lu.services.public_verification import verification_details

    titles = {
        "luxid": _("LuxID identity"),
        "voice": _("Coach verification call"),
        "video": _("Video verification"),
        "met": _("Met in person"),
    }
    return [
        {**row, "title": titles[row["key"]]}
        for row in verification_details(profile, verification)
    ]


def _badge_text(state, kind, profile):
    if state == "hidden":
        return _(
            "A coach confirmed you on a call. Badges from calls are not shown to "
            "other members yet. Check in with a coach at an event to earn the "
            "gold badge."
        )
    if state == "photo_changed":
        return _(
            "You changed your main photo after a coach checked it, so your badge "
            "is paused. Check in with a coach at your next event to get it back."
        )
    if state == "none":
        return _(
            "No badge yet. Check in with a coach at a Crush.lu event to earn the "
            "gold badge."
        )
    if kind == "met":
        met = _(
            "A Crush Coach met you at an event. Your gold badge stays when you "
            "change your main photo."
        )
        photo = (
            _("Your current main photo was also checked in person.")
            if profile.is_photo_verified
            else _("A coach can check your current main photo at your next event.")
        )
        return f"{met} {photo}"
    if kind == "identity":
        return _(
            "LuxID verified your identity online. Check in with a coach at a "
            "Crush.lu event to earn the gold badge."
        )
    if kind == "in_person":
        return _(
            "A coach checked your photo at an event. Other members see this badge "
            "on your Crush Connect card, in event recaps and on your matches. It "
            "stays as long as you keep the same main photo."
        )
    if kind == "video":
        return _(
            "A coach compared you with your photo on a video call. Other members "
            "see this badge on your Crush Connect card, in event recaps and on "
            "your matches. It stays as long as you keep the same main photo."
        )
    return _(
        "A coach spoke with you on a call. Other members see this badge on your "
        "Crush Connect card, in event recaps and on your matches."
    )


def public_badge_card(profile, verification, next_step):
    """Mirror the badge members see, including the independent event evidence."""
    from crush_lu.services.real_person_check import granted_badge_medium

    if profile is None:
        return None
    events = (_("Find an event"), reverse("crush_lu:event_list"))
    # Follow the same next action as the status card. A member who already
    # passed the Connect video check should not be prompted to do it again.
    action = (
        (next_step[3], next_step[2]) if profile.is_approved and next_step else events
    )
    if verification.kind:
        state, kind = "shown", verification.kind
        action = action if kind == "identity" else None
    elif kind := granted_badge_medium(profile):
        state, action = "hidden", events
    elif profile.photo_verification_key:
        # is_photo_verified is False here, so the main photo changed since a
        # coach checked it at the door.
        state, kind, action = "photo_changed", "", events
    else:
        # Not approved yet: the status card's "Get approved" step already leads.
        state, kind = "none", ""
        action = action if profile.is_approved else None
    return {
        "state": state,
        "kind": kind,
        "verification": verification,
        "text": _badge_text(state, kind, profile),
        "action": action,
    }


# "Unlock Crush Connect" (thread 2026-11-26): the Connect readiness steps in
# the order they unlock things. Part 1 makes the member visible in Connect;
# part 2 opens Connect Week. Keys are the ``_connect_readiness`` step keys.
# The last onboarding page asks for photo consent and the 3 questions, so for
# most members onboarding covers both: they get their own row only when an
# onboarded member is missing one (Tom: "make it simpler", 4 steps).
UNLOCK_PARTS = (
    ("visible", ("identity", "photo", "onboarding", "photo_consent")),
    ("week", ("active_verification", "questions")),
)
_FOLDED_INTO_ONBOARDING = {"photo_consent", "questions"}


def connect_unlock_card(user, profile):
    """The "Unlock Crush Connect" card, or None when it does not apply.

    Same states as ``_connect_readiness`` (guidance, not a second
    entitlement system); this only orders them as a path, folds photo
    consent and the 3 questions into the onboarding step while onboarding is
    open, marks the next step and says whether the visibility milestone is
    reached. The milestone uses ``is_catalogue_eligible``, the source the
    Connect pages use, so Crush ID never claims a visibility Connect denies.
    """
    from crush_lu.connect_phase import candidate_access_open
    from crush_lu.services.crush_connect import is_catalogue_eligible
    from crush_lu.views_crush_connect import _connect_readiness

    if profile is None:
        return None
    if not (user.is_staff or candidate_access_open()):
        return None
    membership = getattr(user, "crush_connect_membership", None)
    if (membership and membership.excluded_by_coach) or (
        profile.photo_review_status == "flagged_fake"
    ):
        # Connect sends these members to the teaser; a checklist would mislead.
        return None

    readiness = _connect_readiness(user)
    by_key = {step["key"]: step for step in readiness["steps"]}
    onboarded = by_key["onboarding"]["complete"]
    overrides = {
        "onboarding": _(
            "Set your preferences, confirm photo consent and pick 3 yes/no "
            "questions about you. Members who get your profile guess your answers."
        ),
        "questions": _(
            "Pick 3 yes/no questions about you. Members who get your profile "
            "guess your answers. Without them, your profile isn't shown in "
            "Connect Week."
        ),
    }
    next_key = None
    number = 0
    parts = []
    for name, keys in UNLOCK_PARTS:
        steps = []
        for key in keys:
            step = dict(by_key[key])
            if key in _FOLDED_INTO_ONBOARDING and (not onboarded or step["complete"]):
                continue
            if key in overrides:
                step["description"] = overrides[key]
            number += 1
            step["number"] = number
            if not step["complete"] and next_key is None:
                next_key = key
            step["is_next"] = key == next_key
            steps.append(step)
        parts.append(
            {
                "name": name,
                "steps": steps,
                "complete": all(step["complete"] for step in steps),
            }
        )
    completed = sum(step["complete"] for part in parts for step in part["steps"])
    return {
        "parts": parts,
        "completed_count": completed,
        "total_count": number,
        "is_complete": completed == number,
        "visible": parts[0]["complete"] and is_catalogue_eligible(user),
        "trust_status": readiness["trust_status"],
        "progress_percent": round(100 * completed / number),
    }


def crush_id_state(request):
    """What Crush ID says about the signed-in member, for the page and the app."""
    from crush_lu.models import CrushProfile
    from crush_lu.models.founders import is_founder

    user = request.user
    profile = (
        CrushProfile.objects.select_related("user", "connect_real_person_badge")
        .filter(user=user)
        .first()
    )
    level = verification_level(user, profile)
    next_step = _next_step(user, profile, level)
    verification = profile.public_verification if profile else None
    checks = _check_rows(profile, verification) if profile else []
    met = any(row["key"] == "met" and row["complete"] for row in checks)
    # The trust line already separates "met in person" (gold evidence) from
    # Connect Week access granted by a legacy approval (views_crush_connect).
    unlock = connect_unlock_card(user, profile)
    membership = getattr(user, "crush_connect_membership", None)
    is_premium = premium_active_here(request, profile)
    method_labels = {
        "luxid": _("LuxID"),
        "coach_event": _("Coach at event"),
        "premium_coach": (
            _("Your Crush Coach") if premium_hidden(request) else _("Premium coach")
        ),
        "coach_call": _("Coach call"),
        "admin": _("Crush.lu"),
        # Approvals from before methods were recorded: the team's own.
        "legacy": _("Crush.lu"),
    }
    method_label = (
        method_labels.get(profile.verification_method, "")
        if profile and profile.is_approved
        else ""
    )
    if (
        method_label
        and met
        and profile.verification_method not in ("coach_event", "premium_coach")
    ):
        # verification_method only records how the profile was first approved.
        # A LuxID member who then met a coach read "Verified in person ·
        # Verified by: LuxID", which credits LuxID with the in-person step.
        method_label = _("%(method)s, then a coach in person") % {
            "method": method_label
        }
    return {
        "crush_profile": profile,
        "level": level,
        "status_title": _status_title(profile, level),
        "checks": checks,
        "next_step": next_step,
        "verification_method_label": method_label,
        "connect_onboarded": bool(membership and membership.is_onboarded),
        "public_badge": public_badge_card(profile, verification, next_step),
        "connect_unlock": unlock,
        "is_founder": is_founder(user),
        "live_presentation": _live_presentation(user),
        "is_premium": is_premium,
        "premium_coach_name": (
            profile.assigned_coach.user.first_name
            if is_premium and profile.assigned_coach_id
            else ""
        ),
    }


@crush_login_required
@never_cache
def crush_id_hub(request):
    return render(request, "crush_lu/crush_id/hub.html", crush_id_state(request))


def _live_presentation(user):
    from crush_lu.services.coach_presentation import live_presentation_for

    return live_presentation_for(user)


@crush_login_required
@never_cache
def crush_id_verify(request):
    """Step 2: one page for every way to get verified.

    Members inside the Connect video-verification funnel get the funnel page;
    everyone else gets the get-verified page (LuxID, entry event at the door,
    coach call). Approved members with nothing left to do go to the hub.
    """
    from crush_lu import views, views_verification_funnel
    from crush_lu.services.verification_funnel import funnel_visible

    if funnel_visible(request.user):
        return views_verification_funnel.connect_verification(request)
    return views.profile_submitted(request)


def legacy_verify_redirect(request, *args, **kwargs):
    """/profile-submitted/ and /crush-connect/verification/ moved to /id/verify/.

    Permanent, query string kept, so links in sent emails and push messages
    keep working in the reader's language.
    """
    target = reverse("crush_lu:crush_id_verify")
    query = request.GET.urlencode()
    url = f"{target}?{query}" if query else target
    if not url_has_allowed_host_and_scheme(url, allowed_hosts=None):
        url = target
    return redirect(url, permanent=True)


def _edit_profile_section(request, **defaults):
    """Serve the profile editor with ``defaults`` as its query parameters.

    Step 4: /id/privacy/, /id/account/ and /id/data/ are short addresses for
    sections of the one editor (views.edit_profile), which reads its section
    from the query string. Explicit query parameters win, so links inside a
    section (``?sub=notifications``) keep working on these addresses too.
    """
    from crush_lu import views

    query = request.GET.copy()
    for key, value in defaults.items():
        query.setdefault(key, value)
    request.GET = query
    return views.edit_profile(request)


@crush_login_required
def crush_id_privacy(request):
    return _edit_profile_section(request, section="privacy")


@crush_login_required
def crush_id_account(request):
    return _edit_profile_section(request, section="account")


@crush_login_required
def crush_id_data(request):
    return _edit_profile_section(request, section="account", sub="danger")


def _has_active_premium(user):
    if not user.is_authenticated:
        return False
    profile = getattr(user, "crushprofile", None)
    return bool(profile and profile.has_active_premium)


def coaching_access(user, *, hide_premium=False):
    """Who sees what on /coaching/ (Tom, 2026-11-29/30).

    - "offers": staff always (preview), Premium members once
      COACHING_OFFERS_ENABLED is on.
    - "premium_only": switched on, but not Premium: Coaching is part of
      Crush Premium, so the offers stay hidden.
    - "soon": switched off: the "coming in 2027" teaser. Always so in the iOS
      app (``hide_premium``), where Premium does not exist: App Review 3.1.1.
    """
    from django.conf import settings

    if hide_premium:
        return "soon"
    if user.is_authenticated and user.is_staff:
        return "offers"
    if not getattr(settings, "COACHING_OFFERS_ENABLED", False):
        return "soon"
    return "offers" if _has_active_premium(user) else "premium_only"


def _upcoming_coaching_workshops(user):
    """Published, not cancelled, not yet over ``coaching_workshop`` events."""
    from django.utils import timezone

    from crush_lu.models import MeetupEvent
    from crush_lu.views_events import _filter_private_events

    now = timezone.now()
    events = [
        event
        for event in MeetupEvent.objects.with_registration_counts()
        .filter(
            event_type="coaching_workshop",
            is_published=True,
            is_cancelled=False,
            date_time__gte=MeetupEvent.live_lookback_cutoff(now),
        )
        .prefetch_related("coaches__user")
        .order_by("date_time")
        if event.end_time >= now
    ]
    return _filter_private_events(events, user)


def _visible_offers_with_coaches():
    """Visible offers, each with ``active_coaches``: the coaches a member can
    book (active, not away, hybrid or booking mode, with weekly hours)."""
    from django.db.models import Prefetch

    from crush_lu.models import CoachingOffer
    from crush_lu.models.coaching import bookable_coaches

    return CoachingOffer.objects.visible().prefetch_related(
        Prefetch(
            "coaches",
            queryset=bookable_coaches()
            .select_related("user")
            .order_by("user__first_name"),
            to_attr="active_coaches",
        )
    )


def _staff_preview(user):
    from django.conf import settings

    return not getattr(
        settings, "COACHING_OFFERS_ENABLED", False
    ) or not _has_active_premium(user)


def coaching_coming_soon(request):
    """/coaching/: the offers for Premium members, otherwise a teaser."""

    access = coaching_access(request.user, hide_premium=premium_hidden(request))
    if access == "soon":
        return render(request, "crush_lu/crush_id/coaching_soon.html")
    if access == "premium_only":
        return render(request, "crush_lu/crush_id/coaching_premium_only.html")

    offers = _visible_offers_with_coaches()
    return render(
        request,
        "crush_lu/crush_id/coaching.html",
        {
            "offers": offers,
            "workshops": _upcoming_coaching_workshops(request.user),
            "staff_preview": _staff_preview(request.user),
        },
    )


def coaching_offer_detail(request, offer_id):
    """/coaching/<id>/: pick the coach for one offer (first booking step).

    Same access as /coaching/: anyone who may not see the offers is sent
    back there, which shows them the teaser or the Premium page.
    """
    from django.http import Http404

    if coaching_access(request.user, hide_premium=premium_hidden(request)) != "offers":
        return redirect("crush_lu:coaching")
    offer = _visible_offers_with_coaches().filter(pk=offer_id).first()
    if offer is None:
        raise Http404("No such coaching offer")
    return render(
        request,
        "crush_lu/crush_id/coaching_offer.html",
        {"offer": offer, "staff_preview": _staff_preview(request.user)},
    )
