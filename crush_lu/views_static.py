from django.shortcuts import render, redirect
from django.utils import timezone
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Q
from .ios_app_utils import premium_active_here
from .models import MeetupEvent
from .models.crush_connect import CrushConnectWaitlist
from .models.events import EventRegistration


@staff_member_required
def membership_concept_preview(request):
    """
    Staff-only concept preview of the future membership segmentation.

    Visualises the verification ladder + the LuxID / Coach / Legacy trust
    matrix, with LIVE counts derived from current data so the concept can be
    iterated against reality. The `verification_method` split is *derived*
    here (LuxID = has a luxid/openid_connect social account) because the
    dedicated field is not built yet — see memory `verification-method-planned`.
    """
    from django.db.models import Exists, OuterRef
    from allauth.socialaccount.models import SocialAccount
    from .models import CrushProfile
    from .services.premium_billing import entitled_q

    active = CrushProfile.objects.filter(is_active=True)

    luxid_sub = SocialAccount.objects.filter(
        user=OuterRef("user"), provider__in=["luxid", "openid_connect"]
    )
    attended_sub = EventRegistration.objects.filter(
        user=OuterRef("user"), status="attended"
    )

    verified = active.filter(verification_status="verified").annotate(
        _has_luxid=Exists(luxid_sub),
        _has_attended=Exists(attended_sub),
    )

    total_active = active.count()
    n_incomplete = active.filter(verification_status="incomplete").count()
    n_pending = active.filter(verification_status="pending").count()
    n_rejected = active.filter(verification_status="rejected").count()
    n_verified = verified.count()

    # Derived verification-method split
    n_luxid = verified.filter(_has_luxid=True).count()
    n_coach = verified.filter(_has_luxid=False, assigned_coach__isnull=False).count()
    n_legacy = n_verified - n_luxid - n_coach  # verified, no luxid, no coach

    # Community + premium unlocks
    n_community = verified.filter(_has_attended=True).count()
    n_premium = (
        verified.filter(entitled_q("user__premium_memberships__")).distinct().count()
    )

    def pct(n):
        return round(n / total_active * 100, 1) if total_active else 0

    ladder = [
        {
            "key": "incomplete",
            "label": "Incomplete",
            "n": n_incomplete,
            "pct": pct(n_incomplete),
            "desc": "Browsing only — finishing profile",
            "tone": "gray",
        },
        {
            "key": "pending",
            "label": "Pending",
            "n": n_pending,
            "pct": pct(n_pending),
            "desc": "Submitted, awaiting verification",
            "tone": "amber",
        },
        {
            "key": "verified",
            "label": "Verified",
            "n": n_verified,
            "pct": pct(n_verified),
            "desc": "Full access — can browse & buy event tickets",
            "tone": "green",
        },
        {
            "key": "attended",
            "label": "Attended an event",
            "n": n_community,
            "pct": pct(n_community),
            "desc": "Came to ≥1 event (Standard or Premium) — met people in person",
            "tone": "teal",
        },
        {
            "key": "premium",
            "label": "Premium · Crush Connect",
            "n": n_premium,
            "pct": pct(n_premium),
            "desc": "Personal coach assigned → Crush Connect + coach-only events unlocked",
            "tone": "purple",
        },
        {
            "key": "rejected",
            "label": "Rejected",
            "n": n_rejected,
            "pct": pct(n_rejected),
            "desc": "Blocked — support path",
            "tone": "red",
        },
    ]

    methods = [
        {
            "key": "luxid",
            "label": "LuxID-verified",
            "n": n_luxid,
            "pct": pct(n_luxid),
            "eligibility": "ALL event tiers",
            "icon": "shield",
        },
        {
            "key": "coach",
            "label": "Coach-verified",
            "n": n_coach,
            "pct": pct(n_coach),
            "eligibility": "Standard + coach events",
            "icon": "user",
        },
        {
            "key": "legacy",
            "label": "Legacy-verified",
            "n": n_legacy,
            "pct": pct(n_legacy),
            "eligibility": "Standard + coach events",
            "icon": "clock",
        },
    ]

    # Proposed premium perks bundle (concept — iterate freely)
    perks = [
        {
            "name": "Reserved event seats",
            "icon": "shared/icons/star.html",
            "status": "building",
            "effort": "medium",
            "why": "Your coach saves you a seat — join even when an event is sold out.",
        },
        {
            "name": "Premium-only events",
            "icon": "shared/icons/lock-closed.html",
            "status": "live",
            "effort": "shipped",
            "why": "Exclusive events gated to members with a coach (coach_assigned tier).",
        },
        {
            "name": "Early access window",
            "icon": "shared/icons/clock.html",
            "status": "planned",
            "effort": "small",
            "why": "See & book new events 24–48h before they open to everyone.",
        },
        {
            "name": "See who liked you",
            "icon": "shared/icons/heart.html",
            "status": "planned",
            "effort": "medium",
            "why": "The universal dating-app converter — reveal interest instantly.",
        },
        {
            "name": "Premium badge",
            "icon": "shared/icons/shield-check.html",
            "status": "planned",
            "effort": "small",
            "why": "Status + trust signal; pairs with the planned verification_method badges.",
        },
        {
            "name": "Pre-event briefing & debrief",
            "icon": "shared/icons/chat-bubble-left-right.html",
            "status": "planned",
            "effort": "small",
            "why": "Coach flags who to look for, then gives feedback afterward.",
        },
        {
            "name": "+1 guest pass",
            "icon": "shared/icons/user-plus.html",
            "status": "planned",
            "effort": "medium",
            "why": "Bring a friend — built-in viral growth loop.",
        },
    ]

    context = {
        "ladder": ladder,
        "methods": methods,
        "perks": perks,
        "total_active": total_active,
        "n_verified": n_verified,
        "n_community": n_community,
        "n_premium": n_premium,
    }
    return render(request, "crush_lu/dev/membership_concept.html", context)


def home(request):
    """Landing page - redirects authenticated users to dashboard"""
    if request.user.is_authenticated:
        return redirect("crush_lu:dashboard")

    now = timezone.now()
    # Public, non-private events only — private-invitation events are visible
    # only to invited guests, and this landing page is anonymous (authenticated
    # users were redirected above). QA/seed data (marked with a "[DEBUG]" tag
    # by the seed commands, e.g. seed_crush_cache.py's "🧭 [DEBUG] Luxembourg
    # City Crush Cache") is excluded so a prospect never lands on a test
    # event (finding 1-05). icontains, not istartswith: the real seeded
    # titles carry an emoji before the tag, so the marker never starts the
    # string. title_en, not title: modeltranslation rewrites a bare `title`
    # lookup to `title_<active_language>`, and the seed commands only ever
    # populate the English column — so on /de/ and /fr/ a `title__icontains`
    # exclude would compare against a NULL title_de/title_fr and silently
    # stop excluding the marked event (round-2 finding).
    published = MeetupEvent.objects.filter(
        is_published=True, is_cancelled=False, is_private_invitation=False
    ).exclude(title_en__icontains="[DEBUG]")
    from .ios_app_utils import ios_cache_suppressed

    if ios_cache_suppressed(request):
        published = published.exclude(event_type="crush_cache")
    # Include live events only while they still accept registrations. The
    # bounded lookback covers every valid duration; check each event's actual
    # end_time in Python because duration arithmetic is not portable to SQLite.
    candidates = published.filter(
        date_time__gte=MeetupEvent.live_lookback_cutoff(now)
    ).filter(Q(date_time__gte=now) | Q(registration_deadline__gt=now))
    from .models.event_polls import EventPoll

    upcoming_events = []
    featured = full = None
    for event in candidates.with_registration_counts().order_by("date_time", "pk"):
        if event.date_time < now and event.end_time <= now:
            continue
        if len(upcoming_events) < 3:
            upcoming_events.append(event)
        if event.is_registration_accepting:
            if event.uses_curated_registration or not event.is_full:
                featured = featured or event
            elif full is None:
                full = event
        if featured and len(upcoming_events) == 3:
            break

    polls = []
    if not featured and not full:
        polls = list(
            EventPoll.objects.filter(
                is_published=True, start_date__lte=now, end_date__gte=now
            ).order_by("end_date")[:2]
        )
    context = {
        "feature_event": featured or full,
        "home_state": (
            "open" if featured else "full" if full else "poll" if polls else "empty"
        ),
        "home_polls": polls,
        "upcoming_events": upcoming_events,
    }
    return render(request, "crush_lu/home.html", context)


def test_upstair(request):
    """Test page for upstair event poster - remove after verification"""
    return render(request, "crush_lu/test_upstair.html")


def about(request):
    """About page"""
    return render(request, "crush_lu/about.html")


def how_it_works(request):
    """How it works page"""
    return render(request, "crush_lu/how_it_works.html")


def speed_dating_guide(request):
    """Public guide to the current check-in-first Speed Dating format."""
    return render(request, "crush_lu/speed_dating_guide.html")


def quiz_night_guide(request):
    """Public guide; live quiz access remains attendance-gated."""
    return render(request, "crush_lu/quiz_night_guide.html")


def single_parents_night_guide(request):
    """Explain the format and point to the next publicly bookable edition."""
    now = timezone.now()
    next_event = (
        MeetupEvent.objects.filter(
            event_type="single_parents",
            is_published=True,
            is_cancelled=False,
            is_private_invitation=False,
            date_time__gt=now,
            registration_deadline__gt=now,
        )
        .order_by("date_time", "pk")
        .first()
    )
    return render(
        request, "crush_lu/single_parents_night_guide.html", {"next_event": next_event}
    )


def privacy_policy(request):
    """Privacy policy page"""
    return render(request, "crush_lu/privacy_policy.html")


def terms_of_service(request):
    """Terms of service page"""
    return render(request, "crush_lu/terms_of_service.html")


def support(request):
    """Support page for App Store metadata and member help."""
    return render(request, "crush_lu/support.html")


def data_deletion_request(request):
    """Data deletion instructions page"""
    return render(request, "crush_lu/data_deletion.html")


def child_safety_standards(request):
    """Child safety standards page required by Google Play / app stores for apps
    in the Dating and Social categories (CSAE policy compliance)."""
    return render(request, "crush_lu/child_safety_standards.html")


def crush_coach(request):
    """Crush Coach recruitment landing page"""
    return render(request, "crush_lu/crush_coach.html")


def _past_the_teaser(request):
    """Where a visitor who can use Crush Connect goes instead, or None."""
    from crush_lu.connect_phase import candidate_access_open, cycle_access_open

    # Fast-path: if the candidate track is open (full launch OR beta) and the
    # visitor can actually use it, send them past the teaser. Onboarded members
    # enter Connect Week when their beta phase allows it; otherwise they see
    # their catalogue status and anonymous results.
    # Staff are never auto-redirected so they can still preview the teaser itself.
    if (
        request.user.is_authenticated
        and not request.user.is_staff
        and candidate_access_open()
    ):
        profile = getattr(request.user, "crushprofile", None)
        if profile and profile.is_approved:
            membership = getattr(request.user, "crush_connect_membership", None)
            # A fake-photo flag bounces like an exclusion from every Connect
            # gate; redirecting onward would loop teaser <-> gate.
            excluded = (
                membership and membership.excluded_by_coach
            ) or profile.photo_review_status == "flagged_fake"
            if not excluded:
                onboarded = bool(membership and membership.is_onboarded)
                if onboarded and cycle_access_open(request.user):
                    return redirect("crush_lu:connect_week_home")
                if onboarded and profile.is_connect_identity_verified:
                    # Onboarded candidate (LuxID or attended event) → catalogue status.
                    return redirect("crush_lu:crush_connect_catalogue_status")
                if not onboarded and profile.is_connect_identity_verified:
                    # Eligible to opt in (identity verified) → into the wizard.
                    return redirect("crush_lu:crush_connect_onboarding")
                # Otherwise — a member WITHOUT verified identity (neither LuxID
                # nor attended event) — fall through and render the teaser so they
                # see the verification options (Connect LuxID or attend event).
                # Never redirect them, or they'd loop teaser ⇄ onboarding against the gate.
    return None


def teaser_state(request):
    """What the teaser shows."""
    context = {
        "on_waitlist": False,
        "waitlist_position": None,
        "total_waitlist": CrushConnectWaitlist.objects.count(),
        "is_eligible": False,
        "profile_approved": False,
        "is_premium": False,
        "has_luxid_connected": False,
        "has_attended_event": False,
        "is_identity_verified": False,
        "luxid_connect_url": None,
        "selected_as_tester": False,
        "tester_payment_confirmed": False,
    }

    if request.user.is_authenticated:
        try:
            entry = CrushConnectWaitlist.objects.get(user=request.user)
            context["on_waitlist"] = True
            context["waitlist_position"] = entry.waitlist_position
            context["is_eligible"] = entry.is_eligible
            context["selected_as_tester"] = entry.selected_as_tester
            context["tester_payment_confirmed"] = entry.payment_confirmed
        except CrushConnectWaitlist.DoesNotExist:
            pass

        _profile = getattr(request.user, "crushprofile", None)
        context["profile_approved"] = bool(_profile and _profile.is_approved)
        context["is_premium"] = premium_active_here(request, _profile)
        context["has_luxid_connected"] = bool(_profile and _profile.has_luxid_connected)
        context["has_attended_event"] = bool(_profile and _profile.has_attended_event)
        context["is_identity_verified"] = bool(
            _profile and _profile.is_connect_identity_verified
        )
        # Offer a "Connect LuxID" CTA to approved members who haven't verified identity yet.
        if context["profile_approved"] and not context["has_luxid_connected"]:
            from crush_lu.luxid import get_luxid_connect_url

            context["luxid_connect_url"] = get_luxid_connect_url(request)

    return context


def crush_connect_teaser(request):
    """Crush Connect teaser page with waitlist."""
    return _past_the_teaser(request) or render(
        request, "crush_lu/crush_connect.html", teaser_state(request)
    )
