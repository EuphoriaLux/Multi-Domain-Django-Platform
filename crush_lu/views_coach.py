from django.shortcuts import render, redirect, get_object_or_404
from django.template.response import TemplateResponse
from django.urls import reverse
from django.contrib import messages
from django.core.paginator import Paginator
from django.utils import timezone
from datetime import timedelta
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.db import transaction
from django.db.models import (
    Q,
    Count,
    Avg,
    F,
    Exists,
    OuterRef,
    ExpressionWrapper,
    DurationField,
    Case,
    When,
    Value,
    IntegerField,
    DateTimeField,
)
from django.db.models import prefetch_related_objects
from django.db.models.functions import Coalesce
from django.http import Http404, JsonResponse, HttpResponse
from django.views.decorators.http import require_http_methods
import json
import logging

from .models import (
    CrushProfile,
    CrushCoach,
    ProfileSubmission,
    MeetupEvent,
    EventRegistration,
    CoachSession,
    EventConnection,
    CallAttempt,
    PremiumMembership,
    UserActivity,
    UserDataConsent,
    CrushSpark,
)
from .models.events import SEAT_HOLDING_STATUSES

# Aliased because `coach_unverified_profiles` keeps the ids in a local named
# `live_or_future_event_ids`, which would shadow the function.
from .services.event_doors import (
    DOOR_VISIBLE_REGISTRATION_STATUSES,
    live_or_future_event_ids as _live_or_future_event_ids,
)
from .services.premium_billing import entitled_q
from .matching import (
    get_western_zodiac,
    get_western_element,
    get_chinese_zodiac,
    ZODIAC_SIGN_LABELS,
    ZODIAC_SIGN_EMOJIS,
    CHINESE_ANIMAL_LABELS,
    CHINESE_ANIMAL_EMOJIS,
)
from .forms import (
    CrushCoachForm,
    ProfileReviewForm,
    CoachSettingsForm,
    _validate_availability_window,
    _windows_overlap,
)
from .decorators import coach_required
from .notification_service import (
    notify_profile_approved,
    notify_profile_revision,
    notify_profile_rejected,
)
from .referrals import check_and_apply_profile_approved_reward
from .services.profile_verification import (
    UNDERAGE_REFUSAL,
    claim_profile_verification,
    coach_verification_refusal,
    coach_visible_unverified_profiles,
    is_underage,
    lock_approved_main_photo,
    release_booked_screening_slots,
    transition_unverified_profile,
)
from .services.call_invites import current_invite, has_active_call_invite
from .services.coach_call_expectation import callable_members, logged_calls
from .services.verification_nudges import send_missed_call

# Referral credit + welcome email. Imported from the door rather than
# reimplemented so a member verified from the coach panel gets exactly what a
# member verified at an event gets — the two paths cannot drift.
from .views_checkin import _run_post_verification_side_effects
from crush_lu.utils.formatting import format_duration as _format_duration

logger = logging.getLogger(__name__)

# A coach's negative photo decision keeps a member out of match
# recommendations. Applied at display time, so Undo or a new photo heals the
# cached MatchScore rows without a rebuild.
_MODERATED_PHOTO_STATUSES = ("needs_revision", "flagged_fake")


# Coach views
@coach_required
def coach_dashboard(request):
    """Coach dashboard - analytics and statistics hub"""
    from datetime import date

    coach = request.coach
    now = timezone.now()

    # --- Row 1: Summary stat cards ---
    approved_profiles = CrushProfile.objects.filter(verification_status="verified")
    total_approved = approved_profiles.count()

    # Members awaiting verification, counted exactly like the "Unverified
    # profiles" pending chip the card opens. The card used to count this
    # coach's pending ProfileSubmissions: nobody new enters that queue since
    # the July 2026 verification pivot, so it read zero while members waited.
    awaiting_verification_count = (
        coach_visible_unverified_profiles()
        .filter(verification_status="pending")
        .count()
    )
    # The legacy queue `coach_profiles` still lists first: submissions this
    # coach claimed and has not decided. Its nav badge counts that page.
    pending_submissions_count = ProfileSubmission.objects.filter(
        coach=coach, status="pending"
    ).count()

    coach_stats = ProfileSubmission.objects.filter(coach=coach).aggregate(
        total_approved=Count("id", filter=Q(status="approved")),
        total_rejected=Count("id", filter=Q(status="rejected")),
        total_revision=Count("id", filter=Q(status="revision")),
        total_recontact=Count("id", filter=Q(status="recontact_coach")),
    )
    your_total_reviews = (
        coach_stats["total_approved"]
        + coach_stats["total_rejected"]
        + coach_stats["total_revision"]
        + coach_stats["total_recontact"]
    )

    # Same scope as the coach queue it links to: only rows this coach can open.
    pending_connections_count = (
        EventConnection.objects.visible_to_coach(request.coach)
        .exclude(flow=EventConnection.FLOW_SWIPE)
        .filter(status__in=["accepted", "coach_reviewing"])
        .count()
    )

    # --- Row 2: Demographics ---
    # Gender breakdown
    gender_data = approved_profiles.values("gender").annotate(count=Count("id"))
    gender_counts = {"F": 0, "M": 0, "other": 0}
    for item in gender_data:
        if item["gender"] == "F":
            gender_counts["F"] = item["count"]
        elif item["gender"] == "M":
            gender_counts["M"] = item["count"]
        else:
            gender_counts["other"] += item["count"]
    gender_total = sum(gender_counts.values()) or 1

    gender_bars = []
    for key, label, color in [
        ("F", _("Women"), "bg-pink-500"),
        ("M", _("Men"), "bg-blue-500"),
        ("other", _("Other"), "bg-purple-500"),
    ]:
        count = gender_counts[key]
        pct = round(count * 100 / gender_total) if gender_total else 0
        gender_bars.append({"label": label, "count": count, "pct": pct, "color": color})

    # Age distribution (with gender breakdown)
    today = date.today()
    dob_gender_list = list(
        approved_profiles.exclude(date_of_birth__isnull=True).values_list(
            "date_of_birth", "gender"
        )
    )
    # 5-year age bands with only 60+ grouped together (see issue #190).
    age_buckets = [
        {
            "label": label,
            "min": lo,
            "max": hi,
            "count": 0,
            "count_f": 0,
            "count_m": 0,
            "count_other": 0,
        }
        for label, lo, hi in [
            ("18-24", 18, 24),
            ("25-29", 25, 29),
            ("30-34", 30, 34),
            ("35-39", 35, 39),
            ("40-44", 40, 44),
            ("45-49", 45, 49),
            ("50-54", 50, 54),
            ("55-59", 55, 59),
            ("60+", 60, 999),
        ]
    ]
    for dob, gender in dob_gender_list:
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        for bucket in age_buckets:
            if bucket["min"] <= age <= bucket["max"]:
                bucket["count"] += 1
                if gender == "F":
                    bucket["count_f"] += 1
                elif gender == "M":
                    bucket["count_m"] += 1
                else:
                    bucket["count_other"] += 1
                break
    max_age_count = max((b["count"] for b in age_buckets), default=1) or 1
    for bucket in age_buckets:
        bucket["pct"] = round(bucket["count"] * 100 / max_age_count)
        if bucket["count"] > 0:
            bucket["pct_f"] = round(bucket["count_f"] * 100 / bucket["count"])
            bucket["pct_m"] = round(bucket["count_m"] * 100 / bucket["count"])
            bucket["pct_other"] = 100 - bucket["pct_f"] - bucket["pct_m"]
        else:
            bucket["pct_f"] = bucket["pct_m"] = bucket["pct_other"] = 0

    # Event language distribution (approved profiles)
    lang_label_map = dict(CrushProfile.EVENT_LANGUAGE_CHOICES)
    lang_flags = {"en": "🇬🇧", "de": "🇩🇪", "fr": "🇫🇷", "lu": "🇱🇺"}
    lang_counts = {}
    for langs in approved_profiles.exclude(event_languages=[]).values_list(
        "event_languages", flat=True
    ):
        if isinstance(langs, list):
            for code in langs:
                lang_counts[code] = lang_counts.get(code, 0) + 1
    lang_total = sum(lang_counts.values()) or 1
    language_stats = sorted(
        [
            {
                "code": code,
                "label": f"{lang_flags.get(code, '')} {lang_label_map.get(code, code)}",
                "count": count,
                "pct": round(count * 100 / lang_total),
            }
            for code, count in lang_counts.items()
        ],
        key=lambda x: x["count"],
        reverse=True,
    )

    # Gender x Event Language matrix
    lang_codes = [code for code, _ in CrushProfile.EVENT_LANGUAGE_CHOICES]
    lang_labels = [
        f"{lang_flags.get(code, '')} {label}"
        for code, label in CrushProfile.EVENT_LANGUAGE_CHOICES
    ]
    gender_lang_matrix = []
    for gender_code, gender_label, _color in [
        ("F", _("Women"), "bg-pink-500"),
        ("M", _("Men"), "bg-blue-500"),
        ("other", _("Other"), "bg-purple-500"),
    ]:
        row = {"label": gender_label, "cells": [], "total": 0}
        if gender_code == "other":
            qs = approved_profiles.exclude(gender__in=["F", "M"]).exclude(
                event_languages=[]
            )
        else:
            qs = approved_profiles.filter(gender=gender_code).exclude(
                event_languages=[]
            )
        gender_lang_counts = {}
        for langs in qs.values_list("event_languages", flat=True):
            if isinstance(langs, list):
                for code in langs:
                    gender_lang_counts[code] = gender_lang_counts.get(code, 0) + 1
        for code in lang_codes:
            count = gender_lang_counts.get(code, 0)
            row["cells"].append(count)
            row["total"] += count
        gender_lang_matrix.append(row)
    gender_lang_col_totals = [
        sum(row["cells"][i] for row in gender_lang_matrix)
        for i in range(len(lang_codes))
    ]

    # Age x Event Language matrix
    age_lang_matrix = [
        {"label": bucket["label"], "cells": [0] * len(lang_codes), "total": 0}
        for bucket in age_buckets
    ]
    for dob, _gender, langs in (
        approved_profiles.exclude(date_of_birth__isnull=True)
        .exclude(event_languages=[])
        .values_list("date_of_birth", "gender", "event_languages")
    ):
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if isinstance(langs, list):
            for idx, bucket in enumerate(age_buckets):
                if bucket["min"] <= age <= bucket["max"]:
                    for code in langs:
                        if code in lang_codes:
                            age_lang_matrix[idx]["cells"][lang_codes.index(code)] += 1
                            age_lang_matrix[idx]["total"] += 1
                    break
    age_lang_col_totals = [
        sum(row["cells"][i] for row in age_lang_matrix) for i in range(len(lang_codes))
    ]

    # --- Row 2.5: Ideal Crush Preferences ---
    from .analytics import get_preference_stats

    pref_stats = get_preference_stats(approved_profiles)

    # --- Row 3: Membership tier distribution ---
    tier_data = approved_profiles.values("membership_tier").annotate(count=Count("id"))
    tier_map = {item["membership_tier"]: item["count"] for item in tier_data}
    tier_cards = [
        {
            "label": _("Basic"),
            "key": "basic",
            "count": tier_map.get("basic", 0),
            "color": "bg-gray-100 dark:bg-gray-700 text-gray-800 dark:text-gray-200",
        },
        {
            "label": _("Bronze"),
            "key": "bronze",
            "count": tier_map.get("bronze", 0),
            "color": "bg-amber-100 dark:bg-amber-900/30 text-amber-800 dark:text-amber-200",
        },
        {
            "label": _("Silver"),
            "key": "silver",
            "count": tier_map.get("silver", 0),
            "color": "bg-slate-200 dark:bg-slate-700 text-slate-800 dark:text-slate-200",
        },
        {
            "label": _("Gold"),
            "key": "gold",
            "count": tier_map.get("gold", 0),
            "color": "bg-yellow-100 dark:bg-yellow-900/30 text-yellow-800 dark:text-yellow-200",
        },
    ]

    # --- Row 4: Quick actions ---
    from .models import CrushSpark

    pending_sparks_count = CrushSpark.objects.filter(status="pending_review").count()

    # Count of approved members for this coach
    approved_members_count = (
        ProfileSubmission.objects.filter(coach=coach, status="approved")
        .values("profile")
        .distinct()
        .count()
    )

    # Count of strong match pairs for this coach's profiles
    from .matching import THRESHOLD_GOOD
    from .models import MatchScore

    my_user_ids = set(
        ProfileSubmission.objects.filter(coach=coach, status="approved")
        .values_list("profile__user_id", flat=True)
        .distinct()
    )
    # Count how many of this coach's profiles have at least one strong match
    # (matches the deduplicated view on the match-pairs page)
    if my_user_ids:
        matched_ids = set()
        for ms in (
            MatchScore.objects.filter(
                Q(user_a_id__in=my_user_ids) | Q(user_b_id__in=my_user_ids),
                score_final__gte=THRESHOLD_GOOD,
                user_a__crushprofile__verification_status="verified",
                user_a__crushprofile__is_active=True,
                user_b__crushprofile__verification_status="verified",
                user_b__crushprofile__is_active=True,
            )
            .exclude(
                user_a__crushprofile__photo_review_status__in=_MODERATED_PHOTO_STATUSES
            )
            .exclude(
                user_b__crushprofile__photo_review_status__in=_MODERATED_PHOTO_STATUSES
            )
            .values_list("user_a_id", "user_b_id")
        ):
            if ms[0] in my_user_ids:
                matched_ids.add(ms[0])
            if ms[1] in my_user_ids:
                matched_ids.add(ms[1])
        match_pairs_count = len(matched_ids)
    else:
        match_pairs_count = 0

    context = {
        "coach": coach,
        "total_approved": total_approved,
        "awaiting_verification_count": awaiting_verification_count,
        "pending_submissions_count": pending_submissions_count,
        "your_total_reviews": your_total_reviews,
        "pending_connections_count": pending_connections_count,
        "gender_bars": gender_bars,
        "age_buckets": age_buckets,
        "tier_cards": tier_cards,
        "coach_stats": coach_stats,
        "pending_sparks_count": pending_sparks_count,
        "pref_stats": pref_stats,
        "approved_members_count": approved_members_count,
        "match_pairs_count": match_pairs_count,
        "language_stats": language_stats,
        "lang_labels": lang_labels,
        "gender_lang_matrix": gender_lang_matrix,
        "gender_lang_col_totals": gender_lang_col_totals,
        "age_lang_matrix": age_lang_matrix,
        "age_lang_col_totals": age_lang_col_totals,
    }
    # Hybrid Review: upcoming booked screening calls for this coach.
    from .models import ScreeningSlot

    upcoming_screening_slots = (
        ScreeningSlot.objects.filter(coach=coach, status="booked", start_at__gte=now)
        .select_related("submission__profile__user")
        .order_by("start_at")[:5]
    )
    context["upcoming_screening_slots"] = upcoming_screening_slots

    # Pending submissions for this coach, sorted by SLA urgency (most urgent first).
    # Uses ProfileSubmission.sla_state ('ok'|'warning'|'urgent'|'breach'|'escalated').
    pending_submissions_qs = (
        ProfileSubmission.objects.filter(coach=coach, status="pending")
        .select_related("profile__user")
        .order_by("sla_deadline", "submitted_at")
    )
    state_priority = {
        "escalated": 0,
        "breach": 1,
        "urgent": 2,
        "warning": 3,
        "ok": 4,
    }
    pending_submissions = []
    for sub in pending_submissions_qs:
        state = sub.sla_state
        hours_remaining = None
        if sub.sla_deadline and state not in ("breach", "escalated"):
            hours_remaining = max(
                0, int((sub.sla_deadline - now).total_seconds() // 3600)
            )
        pending_submissions.append(
            {
                "submission": sub,
                "sla_state": state,
                "hours_remaining": hours_remaining,
                "_priority": state_priority.get(state, 5),
            }
        )
    pending_submissions.sort(
        key=lambda r: (r["_priority"], r["submission"].submitted_at)
    )
    context["pending_submissions"] = pending_submissions
    context["pending_sla_breach_count"] = sum(
        1 for r in pending_submissions if r["sla_state"] in ("breach", "escalated")
    )

    from crush_lu.services.quiz_rehearsal import rehearsal_enabled

    # Staging/local only: shows the "Quiz rehearsal" link.
    context["rehearsal_enabled"] = rehearsal_enabled()

    from hub.coach_posts import may_create

    context["can_create_posts"] = may_create(coach)

    return TemplateResponse(request, "crush_lu/coach_dashboard.html", context)


@coach_required
def coach_action_queue(request):
    """
    Unified coach inbox: pending profile reviews + upcoming screening calls
    + connections awaiting coach review, all sorted by urgency.

    Each entry has a `kind` (profile / screening / connection), a `deadline`
    used for sorting, and a `priority` bucket for visual treatment.
    """
    from .models import ScreeningSlot
    from .services.real_person_check import (
        open_checks_for_coach,
        real_person_check_enabled,
    )

    coach = request.coach
    now = timezone.now()
    items = []

    state_priority = {
        "escalated": 0,
        "breach": 1,
        "urgent": 2,
        "warning": 3,
        "ok": 4,
    }

    # --- Profile reviews ---
    pending_subs = ProfileSubmission.objects.filter(
        coach=coach, status="pending"
    ).select_related("profile__user")
    for sub in pending_subs:
        state = sub.sla_state
        items.append(
            {
                "kind": "profile",
                "title": sub.profile.user.get_full_name() or sub.profile.user.username,
                "subtitle": _("Profile review"),
                "deadline": sub.sla_deadline,
                "sla_state": state,
                "priority": state_priority.get(state, 5),
                "url_name": "crush_lu:coach_review_profile",
                "url_kwargs": {"submission_id": sub.id},
                "submitted_at": sub.submitted_at,
            }
        )

    # --- Upcoming screening calls ---
    booked_slots = (
        ScreeningSlot.objects.filter(coach=coach, status="booked", start_at__gte=now)
        .select_related("submission__profile__user")
        .order_by("start_at")
    )
    for slot in booked_slots:
        sub = slot.submission
        if not sub:
            continue
        # Hours until call: <2h => urgent, <24h => warning, else ok
        delta_hours = (slot.start_at - now).total_seconds() / 3600
        if delta_hours <= 2:
            state = "urgent"
        elif delta_hours <= 24:
            state = "warning"
        else:
            state = "ok"
        items.append(
            {
                "kind": "screening",
                "title": sub.profile.user.get_full_name() or sub.profile.user.username,
                "subtitle": _("Screening call"),
                "deadline": slot.start_at,
                "sla_state": state,
                "priority": state_priority.get(state, 5),
                "url_name": "crush_lu:coach_review_profile",
                "url_kwargs": {"submission_id": sub.id},
                "submitted_at": sub.submitted_at,
            }
        )

    # --- Connections awaiting coach review (assigned to this coach OR unassigned) ---
    # Crush leads are excluded here and queued separately below: they are
    # actionable from `pending` (no recipient acceptance step exists) and are
    # SLA-tracked against `call_by` rather than request age.
    pending_connections = (
        EventConnection.objects.filter(
            status__in=["accepted", "coach_reviewing"],
        )
        .exclude(flow=EventConnection.FLOW_CRUSH)
        .filter(Q(assigned_coach=coach) | Q(assigned_coach__isnull=True))
        .select_related("requester", "recipient", "event")
        .order_by("requested_at")
    )
    for conn in pending_connections:
        # Connections aren't SLA-tracked the same way. Use age as proxy:
        # >= 5 days = urgent, >= 2 days = warning, otherwise ok.
        age_days = (now - conn.requested_at).total_seconds() / 86400
        if age_days >= 5:
            state = "urgent"
        elif age_days >= 2:
            state = "warning"
        else:
            state = "ok"
        requester_name = conn.requester.get_full_name() or conn.requester.username
        recipient_name = conn.recipient.get_full_name() or conn.recipient.username
        items.append(
            {
                "kind": "connection",
                "title": f"{requester_name} ↔ {recipient_name}",
                "subtitle": _("Connection — %(event)s") % {"event": conn.event.title},
                "deadline": conn.requested_at,
                "sla_state": state,
                "priority": state_priority.get(state, 5),
                "url_name": "crush_lu:coach_connection_review",
                "url_kwargs": {"connection_id": conn.id},
                "submitted_at": conn.requested_at,
            }
        )

    # --- "My Crush!" leads routed to this coach (§5/§7) ---
    # The member is told their Crush Coach calls within 48h, so an open lead
    # has to reach the inbox from `pending` onwards. Urgency is measured
    # against the `call_by` SLA, not request age. A mutual crush (the
    # counterpart independently declared too) is flagged and prioritised so
    # the two routed coaches can coordinate — the reciprocal lead itself
    # stays independent and is never opened from here.
    crush_leads = (
        EventConnection.objects.crush_leads_for_coach(coach)
        .annotate_is_mutual_crush()
        .select_related("requester", "recipient", "event")
    )
    for lead in crush_leads:
        call_by = lead.call_by
        hours_left = (call_by - now).total_seconds() / 3600
        if hours_left <= 0:
            state = "breach"
        elif hours_left <= 6:
            state = "urgent"
        elif hours_left <= 24:
            state = "warning"
        else:
            state = "ok"
        is_mutual_crush = bool(getattr(lead, "is_mutual_crush_annotated", False))
        requester_name = lead.requester.get_full_name() or lead.requester.username
        items.append(
            {
                "kind": "crush_lead",
                # Coach-facing: the crusher's own coach makes the call, so the
                # pair is named here — this queue is already routed-coach-only.
                "title": requester_name,
                "subtitle": (
                    _("Mutual crush! call — %(event)s")
                    if is_mutual_crush
                    else _("My Crush! call — %(event)s")
                )
                % {"event": lead.event.title},
                "deadline": call_by,
                "sla_state": state,
                # A mutual pair jumps one bucket: both members are waiting on
                # a coach, so the introduction is the highest-value call.
                "priority": max(
                    0, state_priority.get(state, 5) - (1 if is_mutual_crush else 0)
                ),
                "is_mutual_crush": is_mutual_crush,
                "url_name": "crush_lu:coach_connection_review",
                "url_kwargs": {"connection_id": lead.id},
                "submitted_at": lead.requested_at,
            }
        )

    # --- Unclaimed pool leads (spec §10.1, O12/3) ---
    # A lead with no active routed coach belongs to nobody, so the owner-exact
    # query above skipped it entirely and the member's promised 48h call had
    # no one attached to it. It was reachable on the connections page's
    # *Pending* tab and claimable from there, but that page defaults to
    # `needs_review` (which excludes `pending`) and nothing put a clock on it.
    #
    # Shown to every coach, because that is what "unclaimed" means. The
    # requester is named on the same basis as the routed queue above: a coach
    # who can already open and claim this lead learns nothing new from the
    # name, and an anonymous row is not triageable. The `requester_note` is
    # *not* surfaced — that stays shut until someone owns the lead.
    pool_leads = (
        EventConnection.objects.crush_leads_in_pool()
        .annotate_is_mutual_crush()
        .select_related("requester", "recipient", "event", "assigned_coach")
    )
    for lead in pool_leads:
        call_by = lead.call_by
        hours_left = (call_by - now).total_seconds() / 3600
        if hours_left <= 0:
            state = "breach"
        elif hours_left <= 6:
            state = "urgent"
        elif hours_left <= 24:
            state = "warning"
        else:
            state = "ok"
        requester_name = lead.requester.get_full_name() or lead.requester.username
        items.append(
            {
                "kind": "crush_pool",
                "title": requester_name,
                # Says why it is here: never routed, or routed to someone since
                # deactivated. The two need different follow-up from an admin.
                "subtitle": (
                    _("Unassigned My Crush! call — %(event)s")
                    if lead.assigned_coach_id is None
                    else _("My Crush! call, coach inactive — %(event)s")
                )
                % {"event": lead.event.title},
                "deadline": call_by,
                "sla_state": state,
                # Deliberately not priority-boosted. An unclaimed lead is
                # nobody's yet, so it must not outrank the calls a coach has
                # personally committed to — it competes on its SLA alone.
                "priority": state_priority.get(state, 5),
                "is_mutual_crush": bool(
                    getattr(lead, "is_mutual_crush_annotated", False)
                ),
                "url_name": "crush_lu:coach_connection_review",
                "url_kwargs": {"connection_id": lead.id},
                "submitted_at": lead.requested_at,
            }
        )

    # --- Recipient-side co-coach outreach tasks (§5) ---
    # Recipient-scoped only: the crusher is never named here, and the task
    # links to its own constrained surface, never to the lead.
    outreach_tasks = (
        EventConnection.objects.filter(
            flow=EventConnection.FLOW_CRUSH,
            recipient_coach=coach,
            recipient_response__isnull=True,
            status__in=EventConnection.OPEN_LEAD_STATUSES,
        )
        .select_related("recipient", "event")
        .order_by("requested_at", "id")
    )
    for task in outreach_tasks:
        # The recipient half shares the lead's 48h SLA — both halves have to
        # be done before an introduction can happen.
        call_by = task.call_by
        hours_left = (call_by - now).total_seconds() / 3600 if call_by else 48
        if hours_left <= 0:
            state = "breach"
        elif hours_left <= 6:
            state = "urgent"
        elif hours_left <= 24:
            state = "warning"
        else:
            state = "ok"
        recipient_name = task.recipient.get_full_name() or task.recipient.username
        items.append(
            {
                "kind": "crush_outreach",
                "title": recipient_name,
                "subtitle": _("Recipient outreach — %(event)s")
                % {"event": task.event.title},
                "deadline": call_by,
                "sla_state": state,
                "priority": state_priority.get(state, 5),
                "url_name": "crush_lu:coach_crush_outreach_task",
                "url_kwargs": {"connection_id": task.id},
                "submitted_at": task.requested_at,
            }
        )

    # --- Connect real-person checks this coach holds (live claims only) ---
    # Behind the flag: with it off the inbox is exactly what it was. The claim
    # lapses on its lease, which is what the SLA colour counts down to.
    if real_person_check_enabled():
        for check in open_checks_for_coach(coach, now):
            member = check.profile.user
            hours_left = (check.lease_expires_at - now).total_seconds() / 3600
            if hours_left <= 6:
                state = "urgent"
            elif hours_left <= 24:
                state = "warning"
            else:
                state = "ok"
            items.append(
                {
                    "kind": "real_person_check",
                    "title": member.get_full_name() or member.username,
                    "subtitle": _("Real-person check"),
                    "deadline": check.lease_expires_at,
                    "sla_state": state,
                    "priority": state_priority.get(state, 5),
                    "url_name": "crush_lu:coach_real_person_check",
                    "url_kwargs": {"check_id": check.pk},
                    "submitted_at": check.claimed_at,
                }
            )

    # Most urgent first; tie-break by oldest submission
    items.sort(key=lambda i: (i["priority"], i["submitted_at"]))

    counts = {
        "profile": sum(1 for i in items if i["kind"] == "profile"),
        "screening": sum(1 for i in items if i["kind"] == "screening"),
        "connection": sum(1 for i in items if i["kind"] == "connection"),
        "crush_lead": sum(1 for i in items if i["kind"] == "crush_lead"),
        "crush_outreach": sum(1 for i in items if i["kind"] == "crush_outreach"),
        "crush_pool": sum(1 for i in items if i["kind"] == "crush_pool"),
        "real_person_check": sum(1 for i in items if i["kind"] == "real_person_check"),
        # Scoped to owned calls because the template renders this *under* the
        # `crush_lead` total. Counting pool mutuals here produced the
        # contradictory strip "0 Crush calls / 1 mutual / 1 unclaimed" for a
        # coach with no calls of their own. The pool row keeps its own Mutual
        # badge — the signal is still there, it is just not tallied under a
        # number it is not part of.
        "mutual_crush": sum(
            1 for i in items if i["kind"] == "crush_lead" and i.get("is_mutual_crush")
        ),
        "total": len(items),
        "urgent_or_worse": sum(
            1 for i in items if i["sla_state"] in ("escalated", "breach", "urgent")
        ),
    }

    context = {
        "coach": coach,
        "items": items,
        "counts": counts,
    }
    return TemplateResponse(request, "crush_lu/coach_action_queue.html", context)


# ---------------------------------------------------------------------------
# Hybrid Coach Review System — Coach Settings UI (Phase 2)
# ---------------------------------------------------------------------------

DAY_CHOICES = [
    ("monday", _("Monday")),
    ("tuesday", _("Tuesday")),
    ("wednesday", _("Wednesday")),
    ("thursday", _("Thursday")),
    ("friday", _("Friday")),
    ("saturday", _("Saturday")),
    ("sunday", _("Sunday")),
]


@coach_required
def coach_settings(request):
    """Render and update the coach's hybrid-review preferences."""
    coach = request.coach

    from crush_lu.models import CoachingOffer

    # Offers staff switched on; the coach ticks the ones they give
    # (Tom, 2026-11-30). Switched-off offers keep their coaches untouched.
    coaching_offers = list(CoachingOffer.objects.filter(is_active=True))

    if request.method == "POST":
        form = CoachSettingsForm(request.POST, instance=coach)
        if form.is_valid():
            form.save()
            if request.POST.get("coaching_offers_shown"):
                picked = set(request.POST.getlist("coaching_offers"))
                for offer in coaching_offers:
                    if str(offer.pk) in picked:
                        offer.coaches.add(coach)
                    else:
                        offer.coaches.remove(coach)
            messages.success(request, _("Settings updated."))
            return redirect("crush_lu:coach_settings")
    else:
        form = CoachSettingsForm(instance=coach)

    context = {
        "coach": coach,
        "form": form,
        **_availability_context(coach),
        "coaching_offers": coaching_offers,
        "coaching_ready": coach.has_coaching_planning,
        "my_coaching_offer_ids": set(
            coach.coaching_offers.values_list("pk", flat=True)
        ),
    }
    return TemplateResponse(request, "crush_lu/coach_settings.html", context)


_AVAILABILITY_ERRORS = {
    # CodeQL: never echo the raw exception string; map each short code to a
    # stable user-facing message.
    "invalid_day": _("Please pick at least one day of the week."),
    "invalid_time": _("Please enter valid start and end times (HH:MM)."),
    "start_not_before_end": _("Start time must be before end time."),
}


def _minutes(hhmm):
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def _sort_windows(windows):
    day_order = {d: i for i, (d, _label) in enumerate(DAY_CHOICES)}
    windows.sort(key=lambda w: (day_order.get(w.get("day"), 99), w.get("start", "")))
    return windows


def _availability_context(coach, **extra):
    """The weekly hours as a Monday-to-Sunday week, plus coaching warnings.

    The same windows serve verification calls and coaching sessions (Tom,
    2026-11-30), so the warnings about coaching live here and refresh with
    every add, edit or remove.
    """
    windows = list(coach.availability_windows or [])
    week = []
    total = 0
    for code, label in DAY_CHOICES:
        day_windows = []
        for index, window in enumerate(windows):
            if window.get("day") != code:
                continue
            try:
                length = _minutes(window["end"]) - _minutes(window["start"])
            except (KeyError, ValueError):
                length = 0
            total += max(length, 0)
            day_windows.append({"index": index, "window": window, "minutes": length})
        week.append({"code": code, "label": label, "windows": day_windows})

    longest_offer = (
        coach.coaching_offers.filter(is_active=True)
        .order_by("-duration_minutes")
        .first()
    )
    too_short = []
    if longest_offer is not None:
        for day in week:
            for item in day["windows"]:
                if item["minutes"] < longest_offer.duration_minutes:
                    too_short.append({"day": day["label"], **item})

    context = {
        "week": week,
        "has_windows": bool(windows),
        "total_hours": total // 60,
        "total_minutes_rest": total % 60,
        "longest_offer": longest_offer,
        "too_short_windows": too_short,
        "day_choices": DAY_CHOICES,
    }
    context.update(extra)
    return context


def _availability_partial(request, coach, **extra):
    """Shared renderer for HTMX partial responses."""
    return render(
        request,
        "crush_lu/partials/_availability_window_list.html",
        _availability_context(coach, **extra),
    )


@coach_required
@require_http_methods(["POST"])
def coach_settings_availability_add(request):
    """HTMX: add one window to one or several days at once.

    ``days`` (repeated) picks several weekdays with the same hours; ``day``
    alone still works (the undo of a remove posts it). All or nothing: if one
    day overlaps an existing window, nothing is added.
    """
    coach = request.coach
    windows = list(coach.availability_windows or [])

    days = request.POST.getlist("days") or [request.POST.get("day", "")]
    cleaned = []
    try:
        for day in days:
            payload = request.POST.copy()
            payload["day"] = day
            cleaned.append(_validate_availability_window(payload))
    except ValueError as exc:
        return HttpResponse(
            _AVAILABILITY_ERRORS.get(str(exc), _("Invalid window.")), status=400
        )

    day_labels = dict(DAY_CHOICES)
    for window in cleaned:
        if _windows_overlap(windows, window):
            return HttpResponse(
                _("%(day)s: these hours overlap ones you already have.")
                % {"day": day_labels.get(window["day"], window["day"])},
                status=400,
            )
        windows.append(window)

    coach.availability_windows = _sort_windows(windows)
    coach.save(update_fields=["availability_windows"])
    return _availability_partial(request, coach, just_saved=True)


@coach_required
@require_http_methods(["POST"])
def coach_settings_availability_update(request, index):
    """HTMX: change the hours or label of one window, same day."""
    coach = request.coach
    windows = list(coach.availability_windows or [])
    if not 0 <= index < len(windows):
        return _availability_partial(request, coach)

    payload = request.POST.copy()
    payload["day"] = windows[index].get("day", "")
    try:
        window = _validate_availability_window(payload)
    except ValueError as exc:
        return HttpResponse(
            _AVAILABILITY_ERRORS.get(str(exc), _("Invalid window.")), status=400
        )
    others = windows[:index] + windows[index + 1 :]
    if _windows_overlap(others, window):
        return HttpResponse(
            _("These hours overlap other hours on the same day."), status=400
        )
    others.append(window)
    coach.availability_windows = _sort_windows(others)
    coach.save(update_fields=["availability_windows"])
    return _availability_partial(request, coach, just_saved=True)


@coach_required
@require_http_methods(["POST"])
def coach_settings_availability_remove(request, index):
    """HTMX: remove one window; the response offers to undo it."""
    coach = request.coach
    windows = list(coach.availability_windows or [])
    removed = None
    if 0 <= index < len(windows):
        removed = windows.pop(index)
        coach.availability_windows = windows
        coach.save(update_fields=["availability_windows"])
    extra = {"just_saved": removed is not None}
    if removed is not None:
        extra["removed"] = removed
        extra["removed_day"] = dict(DAY_CHOICES).get(removed.get("day"), "")
        extra["undo_vals"] = json.dumps(
            {
                "day": removed.get("day", ""),
                "start": removed.get("start", ""),
                "end": removed.get("end", ""),
                "label": removed.get("label", ""),
            }
        )
    return _availability_partial(request, coach, **extra)


@coach_required
def coach_profiles(request):
    """Profile verification queue - pending submissions, recontact, and incomplete profiles"""
    coach = request.coach
    now = timezone.now()

    # --- Section 1: Pending submissions ---
    pending_submissions = (
        ProfileSubmission.objects.filter(coach=coach, status="pending")
        .select_related("profile__user")
        .annotate(
            call_attempt_count=Count(
                "call_attempts",
                filter=Q(call_attempts__result__in=["success", "failed"]),
            ),
            sms_attempt_count=Count(
                "call_attempts",
                filter=Q(call_attempts__result__in=["sms_sent", "event_invite_sms"]),
            ),
        )
        .order_by("submitted_at")
    )

    for submission in pending_submissions:
        hours_waiting = (now - submission.submitted_at).total_seconds() / 3600
        submission.is_urgent = hours_waiting > 48
        submission.is_warning = 24 < hours_waiting <= 48

    pending_women = [s for s in pending_submissions if s.profile.gender == "F"]
    pending_men = [s for s in pending_submissions if s.profile.gender == "M"]
    pending_other = [
        s for s in pending_submissions if s.profile.gender in ["NB", "O", "P", ""]
    ]

    # --- Section 2: Recontact submissions ---
    recontact_submissions = (
        ProfileSubmission.objects.filter(coach=coach, status="recontact_coach")
        .select_related("profile__user")
        .annotate(
            call_attempt_count=Count(
                "call_attempts",
                filter=Q(call_attempts__result__in=["success", "failed"]),
            ),
            sms_attempt_count=Count(
                "call_attempts",
                filter=Q(call_attempts__result__in=["sms_sent", "event_invite_sms"]),
            ),
        )
        .order_by("submitted_at")
    )

    for submission in recontact_submissions:
        hours_waiting = (now - submission.submitted_at).total_seconds() / 3600
        submission.is_urgent = hours_waiting > 48
        submission.is_warning = 24 < hours_waiting <= 48

    # --- Batch-query event data for pending + recontact ---
    submission_user_ids = [s.profile.user_id for s in pending_submissions] + [
        s.profile.user_id for s in recontact_submissions
    ]
    upcoming_event_regs = {}
    past_event_counts = {}
    if submission_user_ids:
        upcoming_regs = (
            EventRegistration.objects.filter(
                user_id__in=submission_user_ids,
                event__date_time__gte=MeetupEvent.live_lookback_cutoff(now),
            )
            .exclude(status="cancelled")
            .select_related("event")
            .order_by("event__date_time")
        )
        for reg in upcoming_regs:
            if reg.event.end_time >= now:
                upcoming_event_regs.setdefault(reg.user_id, []).append(reg)

        # Events that started before the duration ceiling are certainly over:
        # count them in the database. Only the bounded boundary window (started
        # within the ceiling, may or may not have ended) needs Python's precise
        # end_time check.
        past_event_counts = {
            row["user_id"]: row["n"]
            for row in EventRegistration.objects.filter(
                user_id__in=submission_user_ids,
                event__date_time__lt=MeetupEvent.live_lookback_cutoff(now),
            )
            .exclude(status="cancelled")
            .values("user_id")
            .annotate(n=Count("id"))
        }
        for reg in (
            EventRegistration.objects.filter(
                user_id__in=submission_user_ids,
                event__date_time__gte=MeetupEvent.live_lookback_cutoff(now),
                event__date_time__lt=now,
            )
            .exclude(status="cancelled")
            .select_related("event")
        ):
            if reg.event.end_time < now:
                past_event_counts[reg.user_id] = (
                    past_event_counts.get(reg.user_id, 0) + 1
                )

    for submission in pending_submissions:
        submission.upcoming_events = upcoming_event_regs.get(
            submission.profile.user_id, []
        )
        submission.past_event_count = past_event_counts.get(
            submission.profile.user_id, 0
        )
    for submission in recontact_submissions:
        submission.upcoming_events = upcoming_event_regs.get(
            submission.profile.user_id, []
        )
        submission.past_event_count = past_event_counts.get(
            submission.profile.user_id, 0
        )

    # --- Section 3: Incomplete profiles ---
    # Revision profiles: submission with this coach, status=revision, profile not resubmitted
    revision_profiles = (
        CrushProfile.objects.filter(
            profilesubmission__coach=coach,
            profilesubmission__status="revision",
        )
        .exclude(verification_status="pending")
        .exclude(verification_status="verified")
        .select_related("user")
        .distinct()
        .order_by("-updated_at")
    )

    # All incomplete: profiles stuck in the wizard (not yet pending or verified)
    all_incomplete = (
        CrushProfile.objects.filter(
            verification_status="incomplete",
            phone_number__isnull=False,
            phone_verified=True,
        )
        .exclude(phone_number="")
        .select_related("user")
        .order_by("-updated_at")[:50]
    )

    # --- Batch-query event data for revision + incomplete profiles ---
    incomplete_user_ids = [p.user_id for p in revision_profiles] + [
        p.user_id for p in all_incomplete
    ]
    incomplete_upcoming_regs = {}
    incomplete_past_counts = {}
    if incomplete_user_ids:
        for reg in (
            EventRegistration.objects.filter(
                user_id__in=incomplete_user_ids,
                event__date_time__gte=MeetupEvent.live_lookback_cutoff(now),
            )
            .exclude(status="cancelled")
            .select_related("event")
            .order_by("event__date_time")
        ):
            if reg.event.end_time >= now:
                incomplete_upcoming_regs.setdefault(reg.user_id, []).append(reg)

        # Same split as above: DB-count everything older than the ceiling,
        # Python-check only the bounded boundary window.
        incomplete_past_counts = {
            row["user_id"]: row["n"]
            for row in EventRegistration.objects.filter(
                user_id__in=incomplete_user_ids,
                event__date_time__lt=MeetupEvent.live_lookback_cutoff(now),
            )
            .exclude(status="cancelled")
            .values("user_id")
            .annotate(n=Count("id"))
        }
        for reg in (
            EventRegistration.objects.filter(
                user_id__in=incomplete_user_ids,
                event__date_time__gte=MeetupEvent.live_lookback_cutoff(now),
                event__date_time__lt=now,
            )
            .exclude(status="cancelled")
            .select_related("event")
        ):
            if reg.event.end_time < now:
                incomplete_past_counts[reg.user_id] = (
                    incomplete_past_counts.get(reg.user_id, 0) + 1
                )

    for profile in revision_profiles:
        profile.upcoming_events = incomplete_upcoming_regs.get(profile.user_id, [])
        profile.past_event_count = incomplete_past_counts.get(profile.user_id, 0)
    for profile in all_incomplete:
        profile.upcoming_events = incomplete_upcoming_regs.get(profile.user_id, [])
        profile.past_event_count = incomplete_past_counts.get(profile.user_id, 0)

    from django.conf import settings as _settings

    context = {
        "coach": coach,
        "pending_submissions": pending_submissions,
        "pending_women": pending_women,
        "pending_men": pending_men,
        "pending_other": pending_other,
        "recontact_submissions": recontact_submissions,
        "revision_profiles": revision_profiles,
        "all_incomplete": all_incomplete,
        "callable_incomplete_count": callable_members(
            coach_visible_unverified_profiles().filter(verification_status="incomplete")
        ).count(),
        "pre_screening_enabled": getattr(_settings, "PRE_SCREENING_ENABLED", False),
    }
    return TemplateResponse(request, "crush_lu/coach_profiles.html", context)


# ============================================================================
# UNVERIFIED PROFILES — team-wide discovery surface
# ============================================================================
#
# Why this exists alongside the Profile Queue and the Verification Channel:
# both of those are built on ``ProfileSubmission``. Since the verification
# pivot, `views_profile.submit_profile` deliberately creates **no** submission
# row ("new submitters do NOT enter the coach-review queue"), and
# `expire_stale_submissions` closed out the pre-pivot rows while leaving their
# profiles at ``pending``. A queue keyed on submissions therefore cannot see
# the people it most needs to — today's entire waiting cohort. This page is
# keyed on ``CrushProfile.verification_status`` instead, so everyone who is
# not verified appears: submission or not, claimed by any coach or none.

#: Individually selectable states. ``verified`` is the only value the page
#: excludes outright, so a status added to ``VERIFICATION_STATUS_CHOICES``
#: later still shows up under "All" before it earns its own chip.
UNVERIFIED_STATUS_FILTERS = ("pending", "incomplete", "rejected")

#: Signals answering "why is this one still stuck?" — each maps to a concrete
#: next action rather than to a database column.
UNVERIFIED_SIGNAL_FILTERS = (
    "attended",  # stood at a door and left unverified — the actual leak
    "upcoming",  # booked on a future event: verifiable at that door
    "no_photo",  # `_auto_verify_on_attendance` skips them; needs a photo first
    "luxid",  # LuxID on file: not submitted yet, or pending and not back since
    "premium",  # only their own assigned coach may verify them
    "unowned",  # no open submission: no coach is carrying this one
    # Call queue (Tom, 2026-11-30): coaches proactively call everyone they
    # can reach, the members waiting for their verification call first, then
    # those with a verified phone who never finished their profile.
    "callable",  # pending or incomplete, with a verified phone number
    "not_called",  # callable and no coach has called them yet
    # New signups (Tom, 2026-12-15): call every new member within 72 hours of
    # signing up. Not-called callable members who joined in the last
    # NEW_SIGNUP_LOOKBACK; the ones past the 72 h stay listed, marked overdue,
    # so a missed call is still visible instead of silently dropping off.
    "new_signups",
)

#: Coaches aim to call a new member within this long after signing up.
NEW_SIGNUP_CALL_WINDOW = timedelta(hours=72)
#: How far back the "New signups" view reaches, overdue rows included.
NEW_SIGNUP_LOOKBACK = timedelta(days=7)

UNVERIFIED_SORT_CHOICES = {
    "deadline": _("New signups: least time left first"),
    "call": _("Call queue: not called, waiting longest"),
    "recent": _("Recently updated"),
    "waiting": _("Waiting longest"),
    "name": _("Name (A-Z)"),
}


def _unverified_signal_annotations(now, live_or_future_event_ids):
    """``Exists`` annotations shared by the filter chips and the row badges.

    Annotated unconditionally rather than per selected filter: the template
    renders every signal as a badge on every row, so deferring them would only
    move the same work into a per-row property and make it N+1.
    """
    seat_held = EventRegistration.objects.filter(user_id=OuterRef("user_id"))
    native_luxid, oidc_luxid = CrushProfile.luxid_account_querysets(OuterRef("user_id"))

    return {
        "sig_attended": Exists(seat_held.filter(status="attended")),
        # An event running right this minute is still a door the member can
        # be verified at; one that has already ended is not. The id list is
        # the same one `_annotate_unverified_page` renders from, so the filter
        # and the badge cannot disagree.
        "sig_upcoming": Exists(
            seat_held.filter(
                event_id__in=live_or_future_event_ids,
                status__in=DOOR_VISIBLE_REGISTRATION_STATUSES,
            )
        ),
        # Two providers reach LuxID and only one of them is unambiguous — see
        # `CrushProfile.luxid_account_querysets`. Kept as two annotations OR-ed
        # at filter time so neither subquery has to be re-derived.
        "sig_luxid_native": Exists(native_luxid),
        "sig_luxid_oidc": Exists(oidc_luxid),
        # Premium as it is granted, not the stored status: a row past its
        # period and grace reads "active" until the lapse sweep runs.
        "sig_premium": Exists(
            PremiumMembership.objects.filter(
                entitled_q(now=now), user_id=OuterRef("user_id")
            )
        ),
        # Shared with what the member is told (services.coach_call_expectation).
        "sig_called": Exists(logged_calls(OuterRef("pk"))),
        # An ACTIVE coach, not merely an open row. `coach=NULL` is the
        # Verification Channel's unclaimed state, and a deactivated coach is
        # turned away by `coach_required` from every coach view — so neither
        # can act on the submission, and both are exactly what the "No coach
        # owns it" filter exists to surface.
        "sig_owned": Exists(
            ProfileSubmission.objects.filter(
                profile_id=OuterRef("pk"),
                status__in=ProfileSubmission.ACTIVE_REVIEW_STATUSES,
                coach__isnull=False,
                coach__is_active=True,
            )
        ),
    }


def _apply_unverified_signal_filter(profiles, signal):
    """Narrow to one signal. Unknown values are rejected by the caller."""
    if signal == "attended":
        return profiles.filter(sig_attended=True)
    if signal == "upcoming":
        return profiles.filter(sig_upcoming=True)
    if signal == "no_photo":
        return profiles.filter(Q(photo_1="") | Q(photo_1__isnull=True))
    if signal == "luxid":
        return profiles.filter(Q(sig_luxid_native=True) | Q(sig_luxid_oidc=True))
    if signal == "premium":
        return profiles.filter(sig_premium=True)
    if signal == "unowned":
        return profiles.filter(sig_owned=False)
    if signal in ("callable", "not_called"):
        profiles = callable_members(profiles)
        if signal == "not_called":
            profiles = profiles.filter(sig_called=False)
        return profiles
    if signal == "new_signups":
        return new_signups_to_call(profiles, timezone.now())
    return profiles


def new_signups_to_call(profiles, now):
    """Callable members nobody has called yet who signed up within
    ``NEW_SIGNUP_LOOKBACK``. Needs the ``sig_called`` annotation."""
    return callable_members(profiles).filter(
        sig_called=False, user__date_joined__gte=now - NEW_SIGNUP_LOOKBACK
    )


def _order_by_call_deadline(profiles, now):
    """Least time left before the 72 h first; then the overdue ones, most
    recently overdue first (still the likeliest to pick up); then everyone
    else, oldest update first."""
    window_start = now - NEW_SIGNUP_CALL_WINDOW
    lookback_start = now - NEW_SIGNUP_LOOKBACK
    return (
        profiles.annotate(
            deadline_rank=Case(
                When(sig_called=True, then=Value(2)),
                When(user__date_joined__gte=window_start, then=Value(0)),
                When(user__date_joined__gte=lookback_start, then=Value(1)),
                default=Value(2),
                output_field=IntegerField(),
            )
        )
        .annotate(
            in_window_joined=Case(
                When(deadline_rank=0, then=F("user__date_joined")),
                default=Value(None),
                output_field=DateTimeField(),
            ),
            overdue_joined=Case(
                When(deadline_rank=1, then=F("user__date_joined")),
                default=Value(None),
                output_field=DateTimeField(),
            ),
        )
        .order_by(
            "deadline_rank",
            F("in_window_joined").asc(nulls_last=True),
            F("overdue_joined").desc(nulls_last=True),
            "updated_at",
            "id",
        )
    )


def _annotate_unverified_page(profiles, now, live_or_future_event_ids):
    """Attach per-row detail to the rows actually rendered.

    Deliberately runs after pagination. The signal booleans are cheap enough
    to annotate across the whole queryset, but the event lists and submission
    rows behind them are not — and only one page of them is ever shown.
    """
    if not profiles:
        return

    user_ids = [p.user_id for p in profiles]

    upcoming_by_user = {}
    for reg in (
        EventRegistration.objects.filter(
            user_id__in=user_ids,
            event_id__in=live_or_future_event_ids,
            status__in=DOOR_VISIBLE_REGISTRATION_STATUSES,
        )
        .select_related("event")
        .order_by("event__date_time")
    ):
        upcoming_by_user.setdefault(reg.user_id, []).append(reg)

    attended_by_user = {
        row["user_id"]: row["n"]
        for row in EventRegistration.objects.filter(
            user_id__in=user_ids, status="attended"
        )
        .values("user_id")
        .annotate(n=Count("id"))
    }

    # The newest submission per profile, expired rows included: "closed out by
    # the pivot" is a distinct and useful answer to "why is nobody on this?",
    # so this reads the raw latest row rather than `latest_for_profile`, which
    # collapses that case to None.
    latest_submissions = {}
    for submission in (
        ProfileSubmission.objects.filter(profile__user_id__in=user_ids)
        .select_related("coach__user")
        .order_by("profile_id", "-submitted_at")
    ):
        latest_submissions.setdefault(submission.profile_id, submission)

    from .services.verification_channel import latest_contacts

    last_contact = latest_contacts([p.pk for p in profiles])

    for profile in profiles:
        profile.last_contact = last_contact.get(profile.id)
        profile.upcoming_events = upcoming_by_user.get(profile.user_id, [])
        profile.attended_count = attended_by_user.get(profile.user_id, 0)
        profile.latest_submission = latest_submissions.get(profile.id)
        profile.has_luxid = bool(
            getattr(profile, "sig_luxid_native", False)
            or getattr(profile, "sig_luxid_oidc", False)
        )
        # The 72 h new-signup call target, shown only while it still applies:
        # nobody has called, the member is reachable, and they joined
        # recently enough to be in the "New signups" view.
        joined = profile.user.date_joined
        profile.new_signup_deadline = None
        if (
            joined
            and joined >= now - NEW_SIGNUP_LOOKBACK
            and not getattr(profile, "sig_called", True)
            and profile.verification_status in ("pending", "incomplete")
            and profile.phone_verified
            and profile.phone_number
        ):
            profile.new_signup_deadline = joined + NEW_SIGNUP_CALL_WINDOW
            profile.new_signup_overdue = profile.new_signup_deadline <= now


@coach_required
def coach_unverified_profiles(request):
    """Every profile still waiting for verification, across the whole team.

    Rows resume the next step in the workspace. A coach can take a member or
    log contact here, but can never verify anyone straight from this list.
    """
    coach = request.coach
    now = timezone.now()

    status_filter = (request.GET.get("status") or "all").strip().lower()
    if status_filter not in UNVERIFIED_STATUS_FILTERS:
        status_filter = "all"

    signal_filter = (request.GET.get("signal") or "").strip().lower()
    if signal_filter not in UNVERIFIED_SIGNAL_FILTERS:
        signal_filter = ""

    sort_mode = (request.GET.get("sort") or "recent").strip().lower()
    if sort_mode not in UNVERIFIED_SORT_CHOICES:
        sort_mode = "recent"

    query = (request.GET.get("q") or "").strip()

    live_or_future_event_ids = _live_or_future_event_ids(now)

    profiles = (
        coach_visible_unverified_profiles()
        .select_related("user", "assigned_coach__user")
        .annotate(**_unverified_signal_annotations(now, live_or_future_event_ids))
    )

    if query:
        # `display_name` is a property, not a column — it reads
        # `user.get_full_name()`, `user.first_name` or the username stem
        # depending on `show_full_name`. Searching its inputs is both the only
        # thing the database can do and the more useful behaviour: a coach
        # looking for someone who hides their surname still finds them.
        profiles = profiles.filter(
            Q(user__first_name__icontains=query)
            | Q(user__last_name__icontains=query)
            | Q(user__username__icontains=query)
            | Q(user__email__icontains=query)
        )

    # Chip counts describe the searched set, not the whole table: a coach who
    # has typed a name wants to know where *that* person sits, not how many
    # rejected profiles exist globally.
    status_counts = {
        row["verification_status"]: row["n"]
        for row in profiles.values("verification_status").annotate(n=Count("id"))
    }
    status_chips = [
        {"value": "all", "label": _("All"), "count": sum(status_counts.values())}
    ] + [
        {"value": value, "label": label, "count": status_counts.get(value, 0)}
        for value, label in CrushProfile.VERIFICATION_STATUS_CHOICES
        if value in UNVERIFIED_STATUS_FILTERS
    ]

    if status_filter != "all":
        profiles = profiles.filter(verification_status=status_filter)
    profiles = _apply_unverified_signal_filter(profiles, signal_filter)

    if sort_mode == "name":
        # Same reason as the search above: order by what `display_name` is
        # built from. Sorting the property in Python would only order the
        # current page, which is worse than an approximate but stable order.
        profiles = profiles.order_by("user__first_name", "user__last_name", "id")
    elif sort_mode == "waiting":
        profiles = profiles.order_by("updated_at", "id")
    elif sort_mode == "deadline":
        profiles = _order_by_call_deadline(profiles, now)
    elif sort_mode == "call":
        # Not called first; among them the members waiting for their
        # verification call before unfinished profiles; oldest first.
        profiles = profiles.annotate(
            status_rank=Case(
                When(verification_status="pending", then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        ).order_by("sig_called", "status_rank", "updated_at", "id")
    else:
        profiles = profiles.order_by("-updated_at", "-id")

    paginator = Paginator(profiles, 25)
    page_obj = paginator.get_page(request.GET.get("page"))
    page_profiles = list(page_obj.object_list)
    _annotate_unverified_page(page_profiles, now, live_or_future_event_ids)
    from .services.verification_channel import workspace_action
    from .services.verification_claim import claim_states

    claims = claim_states(coach, page_profiles, now)
    prefetch_related_objects(
        [p for p in page_profiles if claims[p.pk].mine], "photo_review_states"
    )
    for p in page_profiles:
        p.claim = claims[p.pk]
        if p.claim.mine and p.verification_status != "rejected":
            p.invite = current_invite(p.claim.submission)
            p.workspace_action = workspace_action(
                p, p.claim.submission, p.invite, p.last_contact
            )

    # Every filter except `page`, so the pager can carry the current view.
    querystring = request.GET.copy()
    querystring.pop("page", None)

    context = {
        "coach": coach,
        "page_obj": page_obj,
        "profiles": page_profiles,
        "total_count": paginator.count,
        "status_filter": status_filter,
        "status_chips": status_chips,
        "signal_filter": signal_filter,
        "signal_chips": [
            {"value": "attended", "label": _("Attended but unverified")},
            {"value": "upcoming", "label": _("Booked on an event")},
            {"value": "no_photo", "label": _("No photo")},
            {"value": "luxid", "label": _("LuxID linked")},
            {"value": "premium", "label": _("Premium")},
            {"value": "unowned", "label": _("No coach owns it")},
            {"value": "callable", "label": _("Can be called")},
            {"value": "not_called", "label": _("Not called yet")},
            {"value": "new_signups", "label": _("New signups (call within 72 h)")},
        ],
        "sort_mode": sort_mode,
        "sort_choices": UNVERIFIED_SORT_CHOICES,
        "query": query,
        "has_filters": bool(query or signal_filter or status_filter != "all"),
        "querystring": querystring.urlencode(),
        "current_url": request.get_full_path(),
    }
    return TemplateResponse(request, "crush_lu/coach_unverified_profiles.html", context)


def _no_answer_logged(request, profile):
    """Email the member that a coach called, and tell the coach whether we did.

    Call it after the attempt is saved: the email depends on the call log.
    """
    if send_missed_call(profile):
        text = _(
            "No answer from %(name)s logged. We emailed them that you tried to call."
        )
    else:
        text = _("No answer from %(name)s logged.")
    messages.info(request, text % {"name": profile.display_name})


@coach_required
@require_http_methods(["POST"])
def coach_unverified_log_call(request, profile_id):
    """Log a proactive call from the call queue: reached, or no answer.

    Works for members with no submission (most of the queue since the
    verification pivot), so the attempt hangs on the profile itself.
    """
    from urllib.parse import urlencode, urlsplit

    from django.http import QueryDict

    coach = request.coach
    profile = get_object_or_404(
        callable_members(coach_visible_unverified_profiles()), pk=profile_id
    )
    from .services.verification_claim import claim_state

    # Another coach's live claim, or a Premium member's own coach, owns the
    # contact: logging over them would put two coaches on one member.
    claim = claim_state(coach, profile)
    if claim.kind in ("taken", "premium_other"):
        messages.error(
            request,
            _("%(name)s is on this member.") % {"name": claim.coach.user.first_name},
        )
        return redirect("crush_lu:coach_call", profile_id=profile.pk)
    # Attach to the coach's own claim so the attempt keeps the claim alive.
    target = {"submission": claim.submission} if claim.mine else {"profile": profile}

    outcome = request.POST.get("outcome")
    back_to_call = request.POST.get("back") == "call"
    if outcome in ("sms_sent", "whatsapp_sent"):
        CallAttempt.objects.create(
            result=outcome, coach=coach, logged_by=request.user, **target
        )
        messages.success(
            request,
            _("SMS logged.") if outcome == "sms_sent" else _("WhatsApp logged."),
        )
    elif outcome == "reached":
        CallAttempt.objects.create(
            result="success", coach=coach, logged_by=request.user, **target
        )
        messages.success(
            request,
            _("Call with %(name)s logged.") % {"name": profile.display_name},
        )
    elif outcome == "no_answer":
        CallAttempt.objects.create(
            result="failed",
            failure_reason="no_answer",
            coach=coach,
            logged_by=request.user,
            **target,
        )
        _no_answer_logged(request, profile)
    else:
        return HttpResponse(status=400)

    if back_to_call:
        return redirect("crush_lu:coach_call", profile_id=profile.pk)

    # Back to the queue with the same filters. Only the query string of
    # ``next`` is kept, re-encoded onto our own path, so no host or path from
    # the form can be redirected to.
    back = reverse("crush_lu:coach_unverified_profiles")
    params = QueryDict(urlsplit(request.POST.get("next") or "").query)
    allowed = {
        k: params[k] for k in ("q", "status", "signal", "sort", "page") if params.get(k)
    }
    if allowed:
        back = f"{back}?{urlencode(allowed)}"
    return redirect(back)


@coach_required
def coach_members(request):
    """Coach view of their approved members - profiles they reviewed and approved."""
    coach = request.coach

    # Get all profiles this coach approved (via ProfileSubmission)
    approved_submissions = (
        ProfileSubmission.objects.filter(coach=coach, status="approved")
        .select_related("profile__user")
        .order_by("-reviewed_at")
    )

    # Build member list with unique profiles (a profile may have multiple submissions)
    seen_profiles = set()
    members = []
    for submission in approved_submissions:
        profile = submission.profile
        if profile.id in seen_profiles:
            continue
        if not profile.is_approved or not profile.is_active:
            continue
        seen_profiles.add(profile.id)
        members.append(profile)

    # Annotate matching readiness for each profile
    profile_ids = [p.id for p in members]

    # Batch-check M2M fields to avoid N+1
    from django.db.models import Count

    readiness = (
        CrushProfile.objects.filter(id__in=profile_ids)
        .annotate(
            n_qualities=Count("qualities"),
            n_defects=Count("defects"),
            n_sought=Count("sought_qualities"),
        )
        .values("id", "n_qualities", "n_defects", "n_sought")
    )
    readiness_map = {r["id"]: r for r in readiness}
    for profile in members:
        r = readiness_map.get(profile.id, {})
        has_q = r.get("n_qualities", 0) > 0
        has_d = r.get("n_defects", 0) > 0
        has_s = r.get("n_sought", 0) > 0
        profile.match_ready = has_q and has_d and has_s
        profile.missing_fields = []
        if not has_q:
            profile.missing_fields.append(_("qualities"))
        if not has_d:
            profile.missing_fields.append(_("defects"))
        if not has_s:
            profile.missing_fields.append(_("ideal crush"))

    paginator = Paginator(members, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "coach": coach,
        "page_obj": page_obj,
        "members": page_obj.object_list,
        "total_members": len(members),
    }
    return TemplateResponse(request, "crush_lu/coach_members.html", context)


@coach_required
@require_http_methods(["POST"])
@transaction.atomic
def coach_mark_review_call_complete(request, submission_id):
    """Mark screening call as complete during profile review"""
    is_htmx = request.headers.get("HX-Request")
    coach = request.coach

    # Handle submission not found or not assigned to this coach
    # Use select_related to prefetch profile and user in single query (reduces latency)
    try:
        submission = (
            ProfileSubmission.objects.select_for_update(of=("self",))
            .select_related("profile", "profile__user")
            .get(id=submission_id, coach=coach)
        )
    except ProfileSubmission.DoesNotExist:
        if is_htmx:
            return render(
                request,
                "crush_lu/_htmx_error.html",
                {
                    "message": _("Submission not found or not assigned to you."),
                    "target_id": "screening-call-section",
                },
            )
        messages.error(request, _("Submission not found."))
        return redirect("crush_lu:coach_dashboard")

    submission.review_call_completed = True
    submission.review_call_date = timezone.now()
    submission.review_call_notes = request.POST.get("call_notes", "")

    # Parse and save checklist data
    checklist_data_str = request.POST.get("checklist_data", "{}")
    try:
        checklist_data = json.loads(checklist_data_str) if checklist_data_str else {}
    except json.JSONDecodeError:
        checklist_data = {}
    submission.review_call_checklist = checklist_data

    # Only update specific fields (faster than full model save)
    submission.save(
        update_fields=[
            "review_call_completed",
            "review_call_date",
            "review_call_notes",
            "review_call_checklist",
        ]
    )

    # Return HTMX partial or redirect. The calibration flow's wrapping div id
    # is `#screening-call-section-content`; the legacy flow swaps the nested
    # `#screening-call-section` partial. Pick the template the submitting form
    # is actually targeting.
    if is_htmx:
        template_name = (
            "crush_lu/_screening_tab_calibration.html"
            if submission.screening_call_mode == "calibration"
            else "crush_lu/_screening_call_section.html"
        )
        return render(
            request,
            template_name,
            {
                "submission": submission,
                "profile": submission.profile,
            },
        )

    messages.success(
        request,
        f"Screening call marked complete for {submission.profile.user.first_name}. You can now approve the profile.",
    )
    return redirect("crush_lu:coach_review_profile", submission_id=submission.id)


@coach_required
def coach_log_failed_call(request, submission_id):
    """Log a failed call attempt - HTMX endpoint"""
    from .forms import CallAttemptForm

    coach = request.coach

    submission = get_object_or_404(
        ProfileSubmission.objects.select_related("profile__user"),
        id=submission_id,
        coach=coach,
    )

    if request.method == "POST":
        form = CallAttemptForm(request.POST)
        if form.is_valid():
            # Create failed call attempt
            attempt = form.save(commit=False)
            attempt.submission = submission
            attempt.result = "failed"
            attempt.coach = coach
            attempt.save()

            if attempt.failure_reason in ("no_answer", "voicemail"):
                _no_answer_logged(request, submission.profile)
            else:
                messages.success(request, _("Failed call attempt logged."))

            # Return updated screening section via HTMX
            if request.headers.get("HX-Request"):
                context = {
                    "submission": submission,
                    "profile": submission.profile,
                }
                return render(request, "crush_lu/_screening_call_section.html", context)

            return redirect(
                "crush_lu:coach_review_profile", submission_id=submission.id
            )

    # For GET or invalid POST, return form
    context = {
        "submission": submission,
        "profile": submission.profile,
        "form": CallAttemptForm(),
    }

    if request.headers.get("HX-Request"):
        return render(request, "crush_lu/_call_attempt_form.html", context)

    return redirect("crush_lu:coach_review_profile", submission_id=submission.id)


def _screening_outreach_context(coach, profile):
    """``_build_outreach_context`` for the screening tab, Crush number aware.

    A coach whose WhatsApp number moved into the coach inbox would send a
    ``wa.me`` link from whatever WhatsApp is left on their phone (a personal
    account), and the reply would never reach crush.lu. They get the
    "send from your Crush number" template button instead.
    """
    from .services import coach_whatsapp

    context = _build_outreach_context(coach, profile)
    if coach_whatsapp.has_inbox(coach):
        context["whatsapp_url"] = ""
        context["crush_number_followup"] = coach_whatsapp.followup_status(
            coach, profile
        )
    return context


@coach_required
@require_http_methods(["POST"])
def coach_log_sms_sent(request, submission_id):
    """Log an SMS template sent attempt - HTMX endpoint"""
    from .models import CallAttempt

    coach = request.coach
    submission = get_object_or_404(
        ProfileSubmission.objects.select_related("profile__user"),
        id=submission_id,
        coach=coach,
    )

    CallAttempt.objects.create(
        submission=submission,
        result="sms_sent",
        coach=coach,
        notes=_("SMS template sent via coach review page"),
    )

    messages.success(request, _("SMS attempt logged."))

    if request.headers.get("HX-Request"):
        profile = submission.profile
        context = {
            "submission": submission,
            "profile": profile,
        }
        context.update(_screening_outreach_context(coach, profile))
        return render(request, "crush_lu/_screening_tab.html", context)

    return redirect("crush_lu:coach_review_profile", submission_id=submission.id)


@coach_required
@require_http_methods(["POST"])
def coach_log_whatsapp_sent(request, submission_id):
    """Log a WhatsApp template sent attempt - HTMX endpoint."""
    from .models import CallAttempt

    coach = request.coach
    submission = get_object_or_404(
        ProfileSubmission.objects.select_related("profile__user"),
        id=submission_id,
        coach=coach,
    )

    CallAttempt.objects.create(
        submission=submission,
        result="whatsapp_sent",
        coach=coach,
        notes=_("WhatsApp template sent via coach review page"),
    )

    messages.success(request, _("WhatsApp attempt logged."))

    if request.headers.get("HX-Request"):
        profile = submission.profile
        context = {
            "submission": submission,
            "profile": profile,
        }
        context.update(_screening_outreach_context(coach, profile))
        return render(request, "crush_lu/_screening_tab.html", context)

    return redirect("crush_lu:coach_review_profile", submission_id=submission.id)


#: A rejection is lifted only by a coach who sees the member at an event (the
#: door Verify button) or by an administrator in crush-admin (Tom,
#: 2026-12-13). A rejection usually means the person or the photos did not
#: match, which a call cannot settle, so the two remote coach paths (the
#: review page and the panel) refuse a rejected profile.
REJECTION_LIFT_REFUSAL = _(
    "This member was rejected. Only a coach who sees them at an event, or an "
    "administrator, can approve them again."
)


def _close_overtaken_review(submission, decision, when):
    """A reject or revision decision reached a member verified elsewhere.

    The profile stays verified (`transition_unverified_profile` refused), so
    the row must not be saved as "rejected" or "revision": the member's pages
    read their latest submission, and `complete_profile_submission` treats any
    rejected row as a rejected member. The coach's notes are kept and the row
    is closed the way the pivot cleanup closes a review nobody will finish.
    Does not save: the caller's `submission.save()` follows.
    """
    submission.status = "expired"
    note = (
        f"[{when.isoformat()}] Coach decision '{decision}' not applied: the "
        "member was already verified by another path."
    )
    submission.coach_notes = (
        (submission.coach_notes + "\n" if submission.coach_notes else "") + note
    ).strip()


@coach_required
def coach_review_profile(request, submission_id):
    """Review a profile submission"""
    coach = request.coach

    submission = get_object_or_404(ProfileSubmission, id=submission_id, coach=coach)

    # "expired" rows were closed out by the post-pivot cleanup and their
    # users routed to self-serve verification. A stale /coach/review/<id>/
    # link must not let a coach re-open one and pull the user back into
    # the legacy review flow — nor an older assigned row hidden behind a
    # newer expired row (latest_for_profile None ⇒ the member's newest
    # submission is expired, so they are a self-serve case).
    if (
        submission.status == "expired"
        or ProfileSubmission.latest_for_profile(submission.profile) is None
    ):
        messages.info(
            request,
            _(
                "This submission was closed out — the member now verifies "
                "their identity self-serve. It can no longer be reviewed."
            ),
        )
        return redirect("crush_lu:coach_verification_channel")

    # Block changes to already-reviewed submissions
    if submission.status in ("approved", "rejected") and submission.reviewed_at:
        messages.info(
            request,
            _(
                "This profile has already been reviewed. No further changes are allowed."
            ),
        )
        return redirect("crush_lu:coach_verification_channel")

    if request.method == "POST":
        form = ProfileReviewForm(request.POST, instance=submission)
        if form.is_valid():
            submission = form.save(commit=False)
            reviewed_at = timezone.now()
            submission.reviewed_at = reviewed_at

            # Update profile approval status and send notifications
            if submission.status == "approved":
                # REQUIRE screening call before approval
                if not submission.review_call_completed:
                    messages.error(
                        request,
                        _(
                            "You must complete a screening call before approving this profile."
                        ),
                    )
                    form = ProfileReviewForm(instance=submission)
                    context = {
                        "coach": coach,
                        "submission": submission,
                        "form": form,
                    }
                    return TemplateResponse(
                        request, "crush_lu/coach_review_profile.html", context
                    )
                # The same refusals the coach panel and the door apply. This
                # page only needs the coach to hold the review, and a review
                # can be older than what makes it wrong to approve: the coach's
                # own profile, a banned account, a member who has since chosen
                # another coach as Premium.
                refusal = {
                    "self": _("You cannot verify your own profile."),
                    "inactive": _("This member's account is not active."),
                    "banned": _("This member is banned from Crush.lu."),
                    "premium_other": _(
                        "This premium member is verified by their own coach."
                    ),
                    "underage": UNDERAGE_REFUSAL,
                }.get(coach_verification_refusal(coach, submission.profile))
                if not refusal and (
                    submission.profile.verification_status == "rejected"
                ):
                    refusal = REJECTION_LIFT_REFUSAL
                if refusal:
                    messages.error(request, refusal)
                    return redirect(
                        "crush_lu:coach_review_profile", submission_id=submission.id
                    )
                # The screening call is required above, so this is a
                # verification on a call. Never from "rejected": see
                # REJECTION_LIFT_REFUSAL.
                claimed = claim_profile_verification(
                    submission.profile,
                    method="coach_call",
                    approved_at=reviewed_at,
                    claim_from=("incomplete", "pending"),
                )
                if claimed:
                    from .services.verification_claim import grant_verifying_coach

                    grant_verifying_coach(submission.profile, coach, reviewed_at)
                    messages.success(request, _("Profile approved!"))

                    # Only the winning verification path owns referral and
                    # approval-notification side effects.
                    try:
                        check_and_apply_profile_approved_reward(submission.profile)
                    except Exception:
                        # Referral work is best-effort. A transient failure
                        # must not strand the already-claimed verification
                        # before the submission and notification are saved.
                        logger.exception(
                            "Failed to apply profile-approved referral reward "
                            "for submission %s",
                            submission.pk,
                        )

                    try:
                        # The atomic QuerySet.update() deliberately bypasses
                        # post_save. Re-run the previous full-save Outlook
                        # behavior explicitly, without a second profile write
                        # that could reintroduce the stale-instance race.
                        from .signals import sync_profile_to_outlook

                        sync_profile_to_outlook(
                            sender=CrushProfile,
                            instance=submission.profile,
                            created=False,
                            update_fields=None,
                        )
                    except Exception:
                        logger.exception(
                            "Failed to sync coach-approved profile %s to Outlook",
                            submission.profile_id,
                        )

                    # Send approval notification to user (push first, email fallback)
                    try:
                        result = notify_profile_approved(
                            user=submission.profile.user,
                            profile=submission.profile,
                            coach_notes=submission.feedback_to_user,
                            request=request,
                        )
                        if result.any_delivered:
                            logger.info(
                                f"Profile approval notification sent: push={result.push_success}, email={result.email_sent}"
                            )
                    except Exception as e:
                        logger.error(
                            f"Failed to send profile approval notification: {e}"
                        )
                else:
                    messages.info(
                        request,
                        _(
                            "This member was already verified by another path. "
                            "The review was saved without changing their verification."
                        ),
                    )

            elif submission.status == "rejected":
                transitioned = transition_unverified_profile(
                    submission.profile,
                    target_status="rejected",
                )
                if transitioned:
                    messages.info(request, _("Profile rejected."))

                    # Send rejection notification to user (push first, email fallback)
                    try:
                        result = notify_profile_rejected(
                            user=submission.profile.user,
                            profile=submission.profile,
                            feedback=submission.feedback_to_user,
                            request=request,
                        )
                        if result.any_delivered:
                            logger.info(
                                f"Profile rejection notification sent: push={result.push_success}, email={result.email_sent}"
                            )
                    except Exception as e:
                        logger.error(
                            f"Failed to send profile rejection notification: {e}"
                        )
                else:
                    _close_overtaken_review(submission, "rejected", reviewed_at)
                    messages.info(
                        request,
                        _(
                            "This member was already verified by another path. "
                            "The rejection review was saved without de-verifying them."
                        ),
                    )

            elif submission.status == "revision":
                # Unlock only a profile that is still unverified. A LuxID or
                # event claim that committed first must never be undone by
                # this stale coach form.
                transitioned = transition_unverified_profile(
                    submission.profile,
                    target_status="incomplete",
                )
                if transitioned:
                    # Track that this submission has been through a coach
                    # review cycle. The next time a coach opens it (after the
                    # user resubmits) the review template surfaces a
                    # "resubmission" banner with the prior feedback already
                    # saved on the row.
                    submission.revision_round = (submission.revision_round or 0) + 1

                    # Release the submission back to the verification channel
                    # so any coach can pick it up again once the user
                    # resubmits. The user's resubmission flow also clears
                    # coach=None, but setting it here keeps state consistent
                    # between request and resubmit.
                    submission.coach = None

                    messages.info(request, _("Revision requested."))

                    # Send revision request to user (push first, email fallback)
                    try:
                        result = notify_profile_revision(
                            user=submission.profile.user,
                            profile=submission.profile,
                            feedback=submission.feedback_to_user,
                            request=request,
                        )
                        if result.any_delivered:
                            logger.info(
                                f"Profile revision notification sent: push={result.push_success}, email={result.email_sent}"
                            )
                    except Exception as e:
                        logger.error(f"Failed to send profile revision request: {e}")
                else:
                    _close_overtaken_review(submission, "revision", reviewed_at)
                    messages.info(
                        request,
                        _(
                            "This member was already verified by another path. "
                            "The revision review was saved without de-verifying them."
                        ),
                    )

            elif submission.status == "recontact_coach":
                messages.info(request, _("User asked to recontact coach."))

                # Send notification to user
                try:
                    from .notification_service import notify_profile_recontact

                    result = notify_profile_recontact(
                        user=submission.profile.user,
                        profile=submission.profile,
                        coach=coach,
                        request=request,
                    )
                    if result.any_delivered:
                        logger.info(
                            f"Recontact notification sent: push={result.push_success}, email={result.email_sent}"
                        )
                except Exception as e:
                    logger.error(f"Failed to send recontact notification: {e}")

            submission.save()
            return redirect("crush_lu:coach_verification_channel")
    else:
        form = ProfileReviewForm(instance=submission)

    # Get social login provider if exists
    social_account = submission.profile.user.socialaccount_set.first()

    profile = submission.profile
    prefetch_related_objects([profile], "qualities", "defects", "sought_qualities")
    outreach = _screening_outreach_context(coach, profile)

    from django.conf import settings as _settings

    pre_screening_enabled = getattr(_settings, "PRE_SCREENING_ENABLED", False)
    can_send_prescreening_sms = bool(profile.phone_number and profile.phone_verified)

    # Status-strip lookups: latest call attempt + next/most-recent booked slot.
    # Keep these out of the template so the strip stays cheap to render.
    last_call_attempt = submission.call_attempts.order_by("-attempt_date").first()
    latest_booked_slot = (
        submission.booked_slots.filter(status="booked").order_by("start_at").first()
    )

    context = {
        "submission": submission,
        "profile": profile,
        "form": form,
        "social_account": social_account,
        "pre_screening_enabled": pre_screening_enabled,
        "can_send_prescreening_sms": can_send_prescreening_sms,
        "last_call_attempt": last_call_attempt,
        "latest_booked_slot": latest_booked_slot,
    }
    context.update(outreach)
    return TemplateResponse(request, "crush_lu/coach_review_profile.html", context)


@coach_required
@require_http_methods(["POST"])
def coach_set_screening_mode(request, submission_id):
    """Let a Coach switch between legacy (5-section) and calibration (3-section).

    Called from both tab templates. Re-renders the tab via HTMX so the coach
    can toggle mid-flow without losing the page.
    """
    coach = request.coach
    submission = get_object_or_404(
        ProfileSubmission.objects.select_related("profile__user"),
        id=submission_id,
        coach=coach,
    )
    if submission.review_call_completed:
        return HttpResponse(status=410)
    mode = request.POST.get("mode")
    if mode not in ("legacy", "calibration"):
        return HttpResponse(status=400)
    # Legacy-only path: only allow calibration if pre-screening was submitted.
    if mode == "calibration" and not submission.pre_screening_submitted_at:
        return HttpResponse(status=400)
    submission.screening_call_mode = mode
    submission.save(update_fields=["screening_call_mode"])

    profile = submission.profile
    context = {
        "submission": submission,
        "profile": profile,
    }
    context.update(_screening_outreach_context(coach, profile))
    return render(request, "crush_lu/_screening_tab.html", context)


@coach_required
@require_http_methods(["POST"])
def coach_send_pre_screening_reminder(request, submission_id):
    """HTMX: log that the Coach opened an SMS reminder for pre-screening.

    Returns a small HTML fragment containing the tel: SMS link the Coach's
    device can open, and records a CallAttempt so the outreach is auditable.
    """
    from django.conf import settings as _settings
    from django.urls import reverse
    from django.utils import translation
    from urllib.parse import quote
    from .models import CallAttempt
    from .models.site_config import CrushSiteConfig

    if not getattr(_settings, "PRE_SCREENING_ENABLED", False):
        return HttpResponse(status=410)

    coach = request.coach
    submission = get_object_or_404(
        ProfileSubmission.objects.select_related("profile__user"),
        id=submission_id,
        coach=coach,
    )
    profile = submission.profile

    # Mirror the eligibility checks in the automated invite/reminder path
    # (pre_screening_notifications.send_pre_screening_invite_email) so a
    # direct POST can't send stale reminders or log misleading
    # `sms_sent` audit rows for closed flows.
    closed = (
        submission.pre_screening_submitted_at is not None
        or submission.status != "pending"
        or submission.review_call_completed
        or submission.is_paused
    )
    if closed:
        return HttpResponse(
            '<p class="text-xs text-red-600 dark:text-red-400">'
            + str(_("Pre-screening is no longer active for this submission."))
            + "</p>",
            status=400,
        )

    if not (profile.phone_number and profile.phone_verified):
        return HttpResponse(
            '<p class="text-xs text-red-600 dark:text-red-400">'
            + str(_("No verified phone number on file."))
            + "</p>",
            status=400,
        )

    config = CrushSiteConfig.get_config()
    lang = getattr(profile, "preferred_language", "en") or "en"
    template_field = f"pre_screening_reminder_sms_{lang}"
    template = (
        getattr(config, template_field, config.pre_screening_reminder_sms_en)
        or config.pre_screening_reminder_sms_en
    )
    coach_name = coach.user.first_name or "Your coach"
    first_name = profile.user.first_name or ""
    with translation.override(lang):
        link = request.build_absolute_uri(reverse("crush_lu:pre_screening"))
    sms_body = template.format(first_name=first_name, coach_name=coach_name, link=link)
    sms_href = f"sms:{profile.phone_number}?&body={quote(sms_body)}"

    CallAttempt.objects.create(
        submission=submission,
        profile=profile,
        result="sms_sent",
        coach=coach,
        notes=_("Pre-screening reminder SMS drafted"),
    )

    html = (
        '<a href="' + sms_href + '" '
        'class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold '
        'bg-green-600 text-white hover:bg-green-700">'
        + str(_("Open SMS app →"))
        + "</a>"
        '<p class="text-xs text-gray-500 dark:text-gray-400 mt-1">'
        + str(_("Attempt logged."))
        + "</p>"
    )
    return HttpResponse(html)


@coach_required
@require_http_methods(["POST"])
def coach_offer_self_booking(request, submission_id):
    """HTMX: coach manually offers self-booking — bypasses 48h SLA wait.

    Mints booking_token, sets fallback_offered_at, logs system action, and
    enqueues the same email the SLA sweep would send. Idempotent: returns
    a status partial without re-sending if fallback_offered_at is already
    set. Mirrors the eligibility gates of api_admin_hybrid.sla_sweep so a
    direct POST can't bypass the same closed-flow guards.
    """
    from django.conf import settings as _settings
    from .api_admin_hybrid import (
        mark_fallback_offered,
        mark_fallback_sent,
        revert_fallback_offer,
    )
    from .tasks import (
        SLA_EMAIL_AMBIGUOUS,
        SLA_EMAIL_FAILED,
        SLA_EMAIL_STALE,
        deliver_sla_fallback_email,
    )

    coach = request.coach
    submission = get_object_or_404(
        ProfileSubmission.objects.select_related("profile__user"),
        id=submission_id,
        coach=coach,
    )

    if not getattr(_settings, "HYBRID_COACH_SYSTEM_ENABLED", False):
        return HttpResponse(
            '<p class="text-xs text-red-600 dark:text-red-400">'
            + str(_("Hybrid coach system is disabled."))
            + "</p>",
            status=410,
        )

    # An offer whose email outcome is still unknown (claimed, never marked
    # sent) may be re-sent by the coach, with the SAME token. Anything already
    # sent (or offered before the lease fields existed) is only re-rendered.
    unsent_claim = bool(
        submission.fallback_offered_at
        and submission.booking_token
        and submission.fallback_offer_claimed_at
        and not submission.fallback_offer_sent_at
    )

    # Already offered — render current status, do not re-send.
    if submission.fallback_offered_at and not unsent_claim:
        return render(
            request,
            "crush_lu/_self_booking_offer.html",
            {"submission": submission},
        )

    closed = (
        submission.status != "pending"
        or submission.review_call_completed
        or submission.is_paused
    )
    if closed:
        return HttpResponse(
            '<p class="text-xs text-red-600 dark:text-red-400">'
            + str(_("Self-booking can no longer be offered for this submission."))
            + "</p>",
            status=400,
        )

    now = timezone.now()
    recovered = False
    try:
        with transaction.atomic():
            submission = get_object_or_404(
                ProfileSubmission.objects.select_for_update(),
                pk=submission_id,
                coach=coach,
            )
            invite = getattr(submission, "call_invite", None)
            if not submission.is_self_booking_open() or (
                invite and invite.status in ("offered", "booked", "requested")
            ):
                return HttpResponse(
                    _("Self-booking can no longer be offered for this submission."),
                    status=409,
                )
            recovered = mark_fallback_offered(
                submission,
                now,
                actor=f"coach:{coach.user.username}",
                reason="coach_initiated",
            )
    except Exception:
        logger.exception(
            "[coach_offer_self_booking] Failed for submission %s", submission.pk
        )
        return HttpResponse(
            '<p class="text-xs text-red-600 dark:text-red-400">'
            + str(_("Could not send the booking offer. Try again."))
            + "</p>",
            status=500,
        )

    # Send only after the offer is committed; if the mail did not go out, undo
    # the offer so the coach can try again instead of seeing a dead "offered".
    outcome = deliver_sla_fallback_email(
        submission.pk, request.get_host(), request.is_secure()
    )
    if outcome in (SLA_EMAIL_FAILED, SLA_EMAIL_STALE):
        # A re-send of an earlier claim keeps its token: that mail may have
        # reached the member, so only a fresh offer is undone.
        if not recovered or outcome == SLA_EMAIL_STALE:
            revert_fallback_offer(
                submission.pk, submission.booking_token, reason="email_not_sent"
            )
        return HttpResponse(
            '<p class="text-xs text-red-600 dark:text-red-400">'
            + str(_("Could not send the booking offer. Try again."))
            + "</p>",
            status=500,
        )
    if outcome != SLA_EMAIL_AMBIGUOUS:
        # Unknown outcome: keep the token, leave the claim unsent so the sweep's
        # lease retry re-sends the same link.
        mark_fallback_sent(submission.pk)

    return render(
        request,
        "crush_lu/_self_booking_offer.html",
        {"submission": submission},
    )


@coach_required
def coach_preview_email(request, submission_id):
    """Preview the email that will be sent for a review decision"""
    import traceback
    from django.utils import translation
    from django.utils.translation import gettext as _
    from .utils.i18n import get_user_preferred_language
    from .email_helpers import (
        get_email_context_with_unsubscribe,
        get_email_base_urls,
        get_user_language_url,
    )
    from django.template.loader import render_to_string

    coach = request.coach

    # Wrap entire function in try-except to catch any errors
    try:
        submission = get_object_or_404(ProfileSubmission, id=submission_id, coach=coach)

        # Get parameters from request
        status = request.GET.get("status", "")
        feedback = request.GET.get("feedback_to_user", "")
        coach_notes = request.GET.get("coach_notes", "")

        profile = submission.profile
        user = profile.user

        # Get user's preferred language
        lang = get_user_preferred_language(user=user, request=request, default="en")

        # If no valid status selected, show a helpful message
        if not status or status == "pending":
            preview_html = """
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <title>Email Preview</title>
            <style>
                body {
                    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
                    margin: 0;
                    padding: 40px;
                    background: #f3f4f6;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    min-height: 100vh;
                }
                .message {
                    background: white;
                    padding: 32px;
                    border-radius: 12px;
                    box-shadow: 0 4px 6px rgba(0,0,0,0.1);
                    text-align: center;
                    max-width: 500px;
                }
                .message h2 {
                    margin: 0 0 16px 0;
                    color: #6366f1;
                    font-size: 24px;
                }
                .message p {
                    margin: 0;
                    color: #6b7280;
                    line-height: 1.6;
                }
            </style>
        </head>
        <body>
            <div class="message">
                <h2>📧 No Preview Available</h2>
                <p>Please select a decision (Approved, Rejected, Revision Requested, or Recontact Coach) to preview the email that will be sent.</p>
            </div>
        </body>
        </html>
            """
            response = HttpResponse(preview_html, content_type="text/html")
            response["X-Frame-Options"] = "SAMEORIGIN"
            return response

        # Build context based on decision type
        if status == "approved":
            events_url = get_user_language_url(user, "crush_lu:event_list", request)
            context = get_email_context_with_unsubscribe(
                user,
                request,
                first_name=user.first_name,
                coach_notes=feedback or coach_notes,
                events_url=events_url,
            )
            template = "crush_lu/emails/profile_approved.html"
            with translation.override(lang):
                subject = _("Welcome to Crush.lu - Your Profile is Approved!")

        elif status == "rejected":
            base_urls = get_email_base_urls(user, request)
            context = {
                "user": user,
                "first_name": user.first_name,
                "reason": feedback,
                "LANGUAGE_CODE": lang,
                **base_urls,
            }
            template = "crush_lu/emails/profile_rejected.html"
            with translation.override(lang):
                subject = _("Profile Not Approved - Crush.lu")

        elif status == "revision":
            edit_profile_url = get_user_language_url(
                user, "crush_lu:edit_profile", request
            )
            base_urls = get_email_base_urls(user, request)
            context = {
                "user": user,
                "first_name": user.first_name,
                "feedback": feedback,
                "edit_profile_url": edit_profile_url,
                "LANGUAGE_CODE": lang,
                **base_urls,
            }
            template = "crush_lu/emails/profile_revision_request.html"
            with translation.override(lang):
                subject = _("Profile Review Feedback - Crush.lu")

        elif status == "recontact_coach":
            base_urls = get_email_base_urls(user, request)
            context = {
                "user": user,
                "first_name": user.first_name,
                "coach": coach,
                "LANGUAGE_CODE": lang,
                **base_urls,
            }
            template = "crush_lu/emails/profile_recontact.html"
            with translation.override(lang):
                subject = _("Your Crush Coach Needs to Speak With You")
        else:
            return HttpResponse("Invalid status", status=400)

        # Render preview with language override
        try:
            with translation.override(lang):
                html_content = render_to_string(template, context)
        except Exception as e:
            logger.error(f"Error rendering email template: {e}")
            logger.error(traceback.format_exc())
            return HttpResponse(
                "An error occurred. Please try again later.",
                status=500,
            )

        # Wrap in preview container
        preview_html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>Email Preview</title>
        <style>
            body {{
                font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
                margin: 0;
                padding: 20px;
                background: #f3f4f6;
            }}
            .preview-header {{
                background: white;
                padding: 16px 24px;
                border-radius: 8px;
                margin-bottom: 16px;
                box-shadow: 0 1px 3px rgba(0,0,0,0.1);
            }}
            .preview-header h2 {{
                margin: 0 0 8px 0;
                font-size: 18px;
                color: #111827;
            }}
            .preview-header p {{
                margin: 0;
                font-size: 14px;
                color: #6b7280;
            }}
            .email-container {{
                background: white;
                border-radius: 8px;
                box-shadow: 0 1px 3px rgba(0,0,0,0.1);
                overflow: hidden;
            }}
        </style>
    </head>
    <body>
        <div class="preview-header">
            <h2>📧 {subject}</h2>
            <p>Language: {lang.upper()} | To: {user.email}</p>
        </div>
        <div class="email-container">
            {html_content}
        </div>
    </body>
    </html>
    """

        response = HttpResponse(preview_html, content_type="text/html")
        response["X-Frame-Options"] = "SAMEORIGIN"
        return response

    except Exception as e:
        logger.error(f"Error in coach_preview_email: {e}")
        logger.error(traceback.format_exc())
        error_html = """
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <title>Preview Error</title>
            <style>
                body {
                    font-family: monospace;
                    padding: 20px;
                    background: #fee;
                }
                .error {
                    background: white;
                    padding: 20px;
                    border: 2px solid #f00;
                    border-radius: 8px;
                }
                h2 { color: #c00; }
            </style>
        </head>
        <body>
            <div class="error">
                <h2>Preview Error</h2>
                <p>An error occurred while generating the email preview. Please check the server logs for details.</p>
            </div>
        </body>
        </html>
        """
        return HttpResponse(error_html, status=500)


@coach_required
def coach_sessions(request):
    """View and manage coach sessions"""
    coach = request.coach

    sessions = CoachSession.objects.filter(coach=coach).order_by("-created_at")

    context = {
        "coach": coach,
        "sessions": sessions,
    }
    return TemplateResponse(request, "crush_lu/coach_sessions.html", context)


@coach_required
def coach_edit_profile(request):
    """Edit coach profile (bio, specializations, photo) - separate from dating profile"""
    coach = request.coach

    if request.method == "POST":
        form = CrushCoachForm(request.POST, request.FILES, instance=coach)
        if form.is_valid():
            form.save()
            messages.success(request, _("Coach profile updated successfully!"))
            return redirect("crush_lu:coach_dashboard")
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(
                        request, f"{field.replace('_', ' ').title()}: {error}"
                    )
    else:
        form = CrushCoachForm(instance=coach)

    # Check if coach also has a dating profile
    try:
        request.user.crushprofile  # raises DoesNotExist when absent
        has_dating_profile = True
    except CrushProfile.DoesNotExist:
        has_dating_profile = False

    context = {
        "coach": coach,
        "form": form,
        "has_dating_profile": has_dating_profile,
    }
    return TemplateResponse(request, "crush_lu/coach_edit_profile.html", context)


# ============================================================================
# COACH JOURNEY MANAGEMENT - Manage Wonderland Journey Experiences
# ============================================================================


@coach_required
def coach_journey_dashboard(request):
    """Coach dashboard for managing all active journeys and their challenges"""
    coach = request.coach

    from .models import JourneyConfiguration, JourneyProgress
    from django.db.models import Count

    # Get all active journeys with aggregated progress counts (single query)
    active_journeys = (
        JourneyConfiguration.objects.filter(is_active=True)
        .select_related("special_experience")
        .prefetch_related("chapters__challenges")
        .annotate(
            total_users=Count("journeyprogress"),
            completed_users=Count(
                "journeyprogress", filter=Q(journeyprogress__is_completed=True)
            ),
        )
    )

    # Get recent progress per journey (1 query per journey, but avoids 3N pattern)
    journeys_with_progress = []
    for journey in active_journeys:
        progress_list = (
            JourneyProgress.objects.filter(journey=journey)
            .select_related("user")
            .order_by("-last_activity")[:5]
        )

        journeys_with_progress.append(
            {
                "journey": journey,
                "recent_progress": progress_list,
                "total_users": journey.total_users,
                "completed_users": journey.completed_users,
                "total_challenges": sum(
                    len(chapter.challenges.all()) for chapter in journey.chapters.all()
                ),
            }
        )

    context = {
        "coach": coach,
        "journeys_with_progress": journeys_with_progress,
    }
    return TemplateResponse(request, "crush_lu/coach_journey_dashboard.html", context)


@coach_required
def coach_edit_journey(request, journey_id):
    """Edit a journey's chapters and challenges"""
    coach = request.coach

    from .models import JourneyConfiguration

    journey = get_object_or_404(JourneyConfiguration, id=journey_id)

    # Get all chapters with challenges
    chapters = journey.chapters.all().prefetch_related("challenges", "rewards")

    context = {
        "coach": coach,
        "journey": journey,
        "chapters": chapters,
    }
    return TemplateResponse(request, "crush_lu/coach_edit_journey.html", context)


@coach_required
def coach_edit_challenge(request, challenge_id):
    """Edit an individual challenge's question and content"""
    coach = request.coach

    from .models import JourneyChallenge, ChallengeAttempt

    challenge = get_object_or_404(JourneyChallenge, id=challenge_id)

    if request.method == "POST":
        # Update challenge fields
        challenge.question = request.POST.get("question", challenge.question)
        challenge.correct_answer = request.POST.get(
            "correct_answer", challenge.correct_answer
        )
        challenge.success_message = request.POST.get(
            "success_message", challenge.success_message
        )

        # Update hints
        challenge.hint_1 = request.POST.get("hint_1", challenge.hint_1)
        challenge.hint_2 = request.POST.get("hint_2", challenge.hint_2)
        challenge.hint_3 = request.POST.get("hint_3", challenge.hint_3)

        # Update points
        try:
            challenge.points_awarded = int(
                request.POST.get("points_awarded", challenge.points_awarded)
            )
            challenge.hint_1_cost = int(
                request.POST.get("hint_1_cost", challenge.hint_1_cost)
            )
            challenge.hint_2_cost = int(
                request.POST.get("hint_2_cost", challenge.hint_2_cost)
            )
            challenge.hint_3_cost = int(
                request.POST.get("hint_3_cost", challenge.hint_3_cost)
            )
        except ValueError:
            messages.error(request, _("Points must be valid numbers."))
            return redirect("crush_lu:coach_edit_challenge", challenge_id=challenge_id)

        challenge.save()
        messages.success(
            request, f'Challenge "{challenge.question[:50]}..." updated successfully!'
        )
        return redirect(
            "crush_lu:coach_edit_journey", journey_id=challenge.chapter.journey.id
        )

    # Get all user answers for this challenge
    all_attempts = (
        ChallengeAttempt.objects.filter(challenge=challenge)
        .select_related("chapter_progress__journey_progress__user")
        .order_by("-attempted_at")
    )

    context = {
        "coach": coach,
        "challenge": challenge,
        "all_attempts": all_attempts,
        "total_responses": all_attempts.count(),
    }
    return TemplateResponse(request, "crush_lu/coach_edit_challenge.html", context)


def _attach_registration_stats(events, *, statuses=SEAT_HOLDING_STATUSES):
    """Attach gender_stats, avg_age, and per-gender avg ages to each event."""
    for event in events:
        regs = EventRegistration.objects.filter(
            event=event, status__in=statuses
        ).select_related("user__crushprofile")

        gender_counts = {"M": 0, "F": 0, "other": 0}
        ages = {"M": [], "F": [], "other": [], "all": []}
        for r in regs:
            profile = getattr(r.user, "crushprofile", None)
            if not profile:
                continue
            if profile.gender == "M":
                gender_counts["M"] += 1
                key = "M"
            elif profile.gender == "F":
                gender_counts["F"] += 1
                key = "F"
            else:
                gender_counts["other"] += 1
                key = "other"
            if profile.age is not None:
                ages[key].append(profile.age)
                ages["all"].append(profile.age)

        def _avg(lst):
            return round(sum(lst) / len(lst), 1) if lst else None

        event.gender_stats = gender_counts
        event.avg_age = _avg(ages["all"])
        event.avg_age_m = _avg(ages["M"])
        event.avg_age_f = _avg(ages["F"])
        event.avg_age_other = _avg(ages["other"])
    return events


def _attach_curated_event_overview(events, now):
    """Attach a cheap coach summary without running the grouping projector."""
    from .models.events import CuratedEventGroup
    from .services.curated_group_insights import (
        CURRENT_GENERATION_STATUSES,
        NEXT_ACTION_LABELS,
        NEXT_CANCELLED,
        NEXT_PAST_START_UNGENERATED,
        NEXT_START,
        _stage,
    )

    curated = [event for event in events if event.uses_curated_registration]
    if not curated:
        return
    event_ids = [event.pk for event in curated]
    counts = {}
    for row in (
        EventRegistration.objects.filter(event_id__in=event_ids)
        .exclude(status="cancelled")
        .values("event_id", "status", "payment_confirmed")
        .annotate(total=Count("pk"))
    ):
        summary = counts.setdefault(
            row["event_id"], {"due": 0, "paid": 0, "holding": 0, "expected": 0}
        )
        if row["status"] == "pending" and not row["payment_confirmed"]:
            summary["due"] += row["total"]
        if row["payment_confirmed"]:
            summary["paid"] += row["total"]
        if row["status"] in SEAT_HOLDING_STATUSES:
            summary["holding"] += row["total"]
        if row["status"] == "confirmed":
            summary["expected"] += row["total"]

    groups_by_event = {}
    for group in CuratedEventGroup.objects.filter(
        event_id__in=event_ids, status__in=CURRENT_GENERATION_STATUSES
    ).order_by("event_id", "-generation", "group_number"):
        current = groups_by_event.setdefault(group.event_id, [])
        if not current or current[0].generation == group.generation:
            current.append(group)

    for event in curated:
        summary = counts.get(event.pk, {})
        event.coach_payment_due_count = summary.get("due", 0)
        event.coach_payment_complete_count = summary.get("paid", 0)
        event.coach_holding_count = summary.get("holding", 0)
        event.coach_expected_count = summary.get("expected", 0)
        event.coach_group_stage = _stage(event, groups_by_event.get(event.pk, []))
        event.coach_group_stage_label = _curated_stage_label(
            event.coach_group_stage, event
        )
        if event.is_cancelled:
            event.coach_group_stage_label = _("Cancelled")
            event.coach_next_step = NEXT_ACTION_LABELS[NEXT_CANCELLED]
        elif event.coach_group_stage == "none" and now >= event.date_time:
            event.coach_next_step = NEXT_ACTION_LABELS[NEXT_PAST_START_UNGENERATED]
        elif event.coach_group_stage == "none":
            event.coach_next_step = (
                _("Wait for applications to close")
                if now < event.registration_deadline
                else (
                    _("Review the pool and generate groups")
                    if event.group_size
                    else _("Review applications and select participants")
                )
            )
        else:
            event.coach_next_step = {
                # The event page checks whether a draft needs regeneration or
                # must wait for a reopened deadline. Keep this list card
                # neutral instead of suggesting approval of a stale draft.
                "draft": _("Open the event to check the next group action"),
                "provisional": _("Track invitations and payments"),
                "locked": NEXT_ACTION_LABELS[NEXT_START],
                "started": _("Rounds underway"),
                "degraded": _("Repair the group"),
            }[event.coach_group_stage]


def _curated_stage_label(stage, event):
    if stage == "none":
        if not event.is_published:
            return _("Not published")
        return (
            _("Applications open")
            if event.is_registration_accepting
            else _("Applications closed")
        )
    return {
        "draft": _("Draft groups"),
        "provisional": _("Selected groups"),
        "locked": _("Locked groups"),
        "started": _("Rounds underway"),
        "degraded": _("Group needs repair"),
    }[stage]


# One bucket per registration status, in the order the coach page lists them.
# Every non-cancelled registration lands in exactly one bucket, so the tile
# counts add up to the total; cancelled rows only show on their own tab.
ROSTER_BUCKET_ORDER = (
    "pending",
    "confirmed",
    "attended",
    "waitlist",
    "waitlist_closed",
    "applied",
    "not_selected",
    "no_show",
)
# Old ?status= values (bookmarks, links in emails to coaches) and what they
# show now. "confirmed" used to mean confirmed + attended; it now means the
# confirmed seats that have not checked in, which is what coaches look for.
ROSTER_FILTER_ALIASES = {"other": "all", "checked_in": "attended"}

_ONLINE_PROVIDERS = ("mollie", "sumup")


def _roster_payments_by_registration(registrations):
    """Event payment transactions per registration, newest first."""
    from .models import PaymentTransaction

    ids = [r.pk for r in registrations]
    by_reg = {}
    if not ids:
        return by_reg
    for tx in PaymentTransaction.objects.filter(
        event_registration_id__in=ids,
        purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
    ).order_by("-created_at"):
        by_reg.setdefault(tx.event_registration_id, []).append(tx)
    return by_reg


def _roster_status(registration, event, started):
    """(label, tone) for the status badge. Tones map to badge colours."""
    status = registration.status
    if status == "confirmed":
        if started and not event.is_cancelled:
            return _("Not checked in"), "red"
        return _("Confirmed"), "green"
    if status == "attended":
        return _("Checked in"), "emerald"
    if status == "pending":
        if event.registration_fee > 0:
            return _("Pending payment"), "amber"
        return _("Pending"), "blue"
    if status == "waitlist":
        position = getattr(registration, "waitlist_position", None)
        if position:
            return _("Waitlist #%(n)s") % {"n": position}, "yellow"
        return _("Waitlist"), "yellow"
    if status == "waitlist_closed":
        return _("Waitlist closed"), "gray"
    if status == "no_show":
        return _("No-show"), "red"
    if status == "applied":
        return registration.get_status_display(), "purple"
    return registration.get_status_display(), "gray"


def _coach_roster_rows(registrations, event, payments_by_reg=None):
    """Present payment and arrival separately from the registration status."""
    payments_by_reg = payments_by_reg or {}
    started = event.date_time <= timezone.now()
    rows = []
    for registration in registrations:
        txs = payments_by_reg.get(registration.pk, [])
        paid_providers = {t.provider for t in txs if t.status == "paid"}
        payment_tone = "gray"
        if event.registration_fee <= 0:
            payment = _("No payment required")
        elif registration.payment_confirmed:
            payment_tone = "green"
            labels = []
            if paid_providers & set(_ONLINE_PROVIDERS):
                labels.append(_("Paid online"))
            if "manual" in paid_providers:
                labels.append(_("Paid cash"))
            if "credit" in paid_providers:
                labels.append(_("Paid with credit"))
            payment = " + ".join(str(label) for label in labels) or _(
                "Payment complete"
            )
        elif registration.status == "pending":
            payment = _("Payment due")
            payment_tone = "amber"
        elif registration.status in ("confirmed", "attended"):
            payment = _("Payment not recorded")
            payment_tone = "amber"
        else:
            payment = _("Not due")
        if registration.status == "cancelled" and any(
            t.status == "refunded" for t in txs
        ):
            payment = _("Refunded")
            payment_tone = "gray"

        # What happened to the online checkout of an unpaid seat. The
        # checkout_* stamps come from the abandoned-checkout sweep and are
        # read defensively so this works before and after that ships.
        payment_notes = []
        if (
            event.registration_fee > 0
            and registration.status == "pending"
            and not registration.payment_confirmed
        ):
            online = [t for t in txs if t.provider in _ONLINE_PROVIDERS]
            if not online:
                payment_notes.append(_("No online checkout started"))
            elif online[0].status == "pending":
                payment_notes.append(
                    _("Checkout open since %(time)s")
                    % {"time": _short_time(online[0].created_at)}
                )
            else:
                payment_notes.append(
                    _("Checkout abandoned %(time)s")
                    % {"time": _short_time(online[0].created_at)}
                )
            reminder_at = getattr(registration, "checkout_reminder_at", None)
            if reminder_at:
                payment_notes.append(
                    _("Reminder sent %(time)s") % {"time": _short_time(reminder_at)}
                )
        if registration.status == "cancelled" and getattr(
            registration, "checkout_released_at", None
        ):
            payment_notes.append(_("Seat released: checkout not paid"))

        arrival = {
            "applied": _("Awaiting selection"),
            "not_selected": _("Not selected"),
            "pending": _("Awaiting payment"),
            "confirmed": _("Expected"),
            "attended": _("Checked in"),
            "no_show": _("No-show"),
            "waitlist": _("Waitlist"),
            "waitlist_closed": _("No spot"),
        }.get(registration.status, registration.get_status_display())
        if registration.status == "confirmed" and started and not event.is_cancelled:
            arrival = _("Never checked in")
        elif registration.status == "cancelled" and registration.cancelled_at:
            arrival = _("Cancelled %(time)s") % {
                "time": _short_time(registration.cancelled_at)
            }
        # Cash-at-the-door seat holders are asked ~2 days before whether they
        # are still coming; show the answer next to the payment label.
        attendance_check = ""
        if registration.status == "pending" and not registration.payment_confirmed:
            if registration.attendance_confirmed_at:
                attendance_check = _("Coming ✓")
            elif registration.attendance_check_sent_at:
                attendance_check = _("Asked, no answer")
        status_label, status_tone = _roster_status(registration, event, started)
        rows.append(
            {
                "registration": registration,
                "payment": payment,
                "payment_tone": payment_tone,
                "payment_notes": payment_notes,
                "arrival": arrival,
                "attendance_check": attendance_check,
                "status_label": status_label,
                "status_tone": status_tone,
            }
        )
    return rows


def _short_time(value):
    """Local "Nov 20, 18:42" for roster notes."""
    from django.utils import formats

    return formats.date_format(timezone.localtime(value), "M j, H:i")


@coach_required
def coach_event_list(request):
    """Coach dashboard for managing events and viewing attendees"""
    now = timezone.now()

    lookback = MeetupEvent.live_lookback_cutoff(now)
    upcoming_events = list(
        MeetupEvent.objects.filter(date_time__gte=lookback, is_published=True)
        .with_registration_counts()
        .order_by("date_time")
    )
    upcoming_events = [event for event in upcoming_events if event.end_time >= now]

    # Past = ended. Split so the scan stays bounded: events started within the
    # duration-ceiling window need the precise end_time check; anything older
    # is certainly over and can be limited in the database.
    boundary_past = [
        event
        for event in MeetupEvent.objects.filter(
            date_time__gte=lookback, date_time__lt=now, is_published=True
        )
        .with_registration_counts()
        .order_by("-date_time")
        if event.end_time < now
    ]
    older_past = list(
        MeetupEvent.objects.filter(date_time__lt=lookback, is_published=True)
        .with_registration_counts()
        .order_by("-date_time")[:10]
    )
    past_events = (boundary_past + older_past)[:10]

    _attach_registration_stats(upcoming_events)
    _attach_registration_stats(past_events, statuses=("attended",))
    _attach_curated_event_overview(upcoming_events, now)

    from .services.event_conflicts import event_conflict_pairs

    conflict_pairs = event_conflict_pairs(
        upcoming_events + past_events, request.coach, viewer=request.user
    )
    for event in upcoming_events + past_events:
        event.coach_conflict_count = len(conflict_pairs.get(event.pk, ()))

    context = {
        "coach": request.coach,
        "now": now,
        "upcoming_events": upcoming_events,
        "past_events": past_events,
    }
    return TemplateResponse(request, "crush_lu/coach_event_list.html", context)


def _menu_summary(registrations):
    """[(formula name, guests, total €)] for registrations with a formula."""
    from decimal import Decimal

    rows = {}
    for reg in registrations:
        if not reg.menu_option_name:
            continue
        count, total = rows.get(reg.menu_option_name, (0, Decimal("0")))
        rows[reg.menu_option_name] = (
            count + 1,
            total + (reg.menu_option_price or Decimal("0")),
        )
    return sorted(
        ((name, count, total) for name, (count, total) in rows.items()),
        key=lambda row: (-row[1], row[0]),
    )


def _roster_status_tiles(event, bucket_counts, cancelled_count, total, started):
    """Clickable count tiles for the coach event page, one per status.

    Core statuses always show (a zero is information: nobody waiting); the
    curated-only and after-the-fact ones only when someone is in them.
    """
    paid = event.registration_fee > 0
    confirmed_label = (
        _("Not checked in") if started and not event.is_cancelled else _("Confirmed")
    )
    confirmed_hint = (
        _("seat, never scanned")
        if started and not event.is_cancelled
        else _("expected at the door")
    )
    spec = [
        ("all", _("All"), total, "purple", _("active registrations"), True),
        (
            "confirmed",
            confirmed_label,
            bucket_counts["confirmed"],
            "red" if started and not event.is_cancelled else "green",
            confirmed_hint,
            True,
        ),
        (
            "attended",
            _("Checked in"),
            bucket_counts["attended"],
            "emerald",
            _("scanned at the door"),
            True,
        ),
        (
            "pending",
            _("Pending payment") if paid else _("Pending"),
            bucket_counts["pending"],
            "amber",
            _("seat held, not paid") if paid else _("seat held"),
            paid or bucket_counts["pending"] > 0,
        ),
        (
            "waitlist",
            _("Waitlist"),
            bucket_counts["waitlist"],
            "yellow",
            _("no seat yet"),
            True,
        ),
        (
            "waitlist_closed",
            _("Waitlist closed"),
            bucket_counts["waitlist_closed"],
            "gray",
            _("event over, no seat came free"),
            bucket_counts["waitlist_closed"] > 0,
        ),
        (
            "applied",
            _("Applications"),
            bucket_counts["applied"],
            "purple",
            _("awaiting selection"),
            bucket_counts["applied"] > 0,
        ),
        (
            "not_selected",
            _("Not selected"),
            bucket_counts["not_selected"],
            "gray",
            _("no place given"),
            bucket_counts["not_selected"] > 0,
        ),
        (
            "no_show",
            _("No-show"),
            bucket_counts["no_show"],
            "red",
            _("recorded as no-show"),
            bucket_counts["no_show"] > 0,
        ),
        (
            "cancelled",
            _("Cancelled"),
            cancelled_count,
            "gray",
            _("not counted above"),
            True,
        ),
    ]
    return [
        {"key": key, "label": label, "count": count, "tone": tone, "hint": hint}
        for key, label, count, tone, hint, show in spec
        if show
    ]


@coach_required
def coach_event_detail(request, event_id):
    """Detailed view of event registrations for coaches"""
    event = get_object_or_404(MeetupEvent, id=event_id)

    all_regs = list(
        EventRegistration.objects.filter(event=event)
        .exclude(status="cancelled")
        .select_related("user__crushprofile", "preference")
        .order_by("registered_at", "pk")
    )

    from .services.event_conflicts import event_conflict_pairs

    pairs = event_conflict_pairs([event], request.coach, viewer=request.user).get(
        event.pk, ()
    )
    registrations_by_user = {reg.user_id: reg for reg in all_regs}

    # Use the already-loaded roster and its display convention, never contacts.
    def conflict_name(user_id):
        user = registrations_by_user[user_id].user
        profile = getattr(user, "crushprofile", None)
        if profile and (
            user.first_name or (profile.show_full_name and user.get_full_name())
        ):
            return profile.display_name
        return user.first_name or _("Participant %(id)s") % {
            "id": registrations_by_user[user_id].pk
        }

    event_conflicts = [
        (conflict_name(first), conflict_name(second))
        for first, second in pairs
        if first in registrations_by_user and second in registrations_by_user
    ]

    # A pending payment holds capacity, but is neither confirmed nor paid.
    # Keep the displayed roster buckets disjoint from the capacity count.
    seat_holders = [r for r in all_regs if r.status in SEAT_HOLDING_STATUSES]
    all_confirmed = [r for r in all_regs if r.status in ("confirmed", "attended")]
    all_waitlisted = [r for r in all_regs if r.status == "waitlist"]
    all_other = [r for r in all_regs if r.status in ("pending", "no_show")]
    # Curated applications. A bucket of their own rather than folded into
    # `all_other`: they hold no seat, so they must stay out of confirmed_count
    # and spots_remaining, but the organiser still has to see them — this is
    # the pool the group gets composed from, and the preference chips that
    # inform that choice render on these very cards.
    all_applied = [r for r in all_regs if r.status == "applied"]

    # Members the waitlist gave a seat to whom no email or push got through
    # (incident 2026-10-10, event 27). A blank outcome next to a promotion
    # time means the notice crashed before recording one, so it counts too.
    # Only worth a banner while the coach can still reach them, and never for
    # a cancelled event, whose registrations stay confirmed/pending.
    reached = (
        EventRegistration.PromotionNotice.EMAIL,
        EventRegistration.PromotionNotice.PUSH,
    )
    unnotified_promotions = []
    if event.date_time > timezone.now() and not event.is_cancelled:
        unnotified_promotions = [
            r
            for r in all_regs
            if r.status in ("confirmed", "pending")
            and r.waitlist_promoted_at
            and r.promotion_notice not in reached
        ]

    from .services.booking_attention import coach_unreached_members

    booking_email_failed = coach_unreached_members(
        event, request.coach, request.user, all_regs
    )

    # Annotate each waitlisted registration with its global queue position and
    # per-gender-pool position so the coach can see who is next in line.
    pool_counters = {}
    for i, reg in enumerate(all_waitlisted, start=1):
        reg.waitlist_position = i
        if event.gender_limits_active:
            gender = getattr(getattr(reg.user, "crushprofile", None), "gender", None)
            pool = event.get_gender_pool(gender) if gender else None
            reg.waitlist_pool = pool
            if pool:
                pool_counters[pool] = pool_counters.get(pool, 0) + 1
                reg.waitlist_position_in_pool = pool_counters[pool]
                if event.cache_balanced_teams:
                    reg.waitlist_position = reg.waitlist_position_in_pool
            else:
                reg.waitlist_position_in_pool = None
        else:
            reg.waitlist_pool = None
            reg.waitlist_position_in_pool = None

    # Gender pool stats — one entry per active pool, shown as summary pills
    gender_pool_stats = None
    if event.gender_limits_active:
        pool_held_counts = {}
        for r in seat_holders:
            gender = getattr(getattr(r.user, "crushprofile", None), "gender", None)
            pool = event.get_gender_pool(gender) if gender else None
            if pool:
                pool_held_counts[pool] = pool_held_counts.get(pool, 0) + 1
        pool_waitlist_counts = {p: c for p, c in pool_counters.items() if p}
        gender_pool_stats = [
            entry
            for entry in [
                {
                    "key": "m",
                    "symbol": "♂",
                    "label": _("Male"),
                    "held": pool_held_counts.get("m", 0),
                    "waitlist": pool_waitlist_counts.get("m", 0),
                    "limit": event.max_participants_m,
                },
                {
                    "key": "f",
                    "symbol": "♀",
                    "label": _("Female"),
                    "held": pool_held_counts.get("f", 0),
                    "waitlist": pool_waitlist_counts.get("f", 0),
                    "limit": event.max_participants_f,
                },
                {
                    "key": "nb",
                    "symbol": "⚬",
                    "label": _("Non-binary"),
                    "held": pool_held_counts.get("nb", 0),
                    "waitlist": pool_waitlist_counts.get("nb", 0),
                    "limit": event.max_participants_nb,
                },
            ]
            if entry["limit"]
        ]

    # Curated "Groups" panel: stage, projector preflight, one card per group
    # of the current generation, and who is left out and why. None on a
    # direct event or a legacy curated event without a group size, and then
    # the template renders nothing new and the tab does not exist.
    from .services.curated_group_insights import coach_group_panel

    curated_groups_panel = coach_group_panel(event, all_regs, blocked_user_pairs=pairs)

    # Status filter — one tile per status bucket, plus the legacy aliases.
    status_filter = request.GET.get("status", "all")
    status_filter = ROSTER_FILTER_ALIASES.get(status_filter, status_filter)
    status_filters = ("all", "cancelled", "payment_due", "payment_complete")
    status_filters += ROSTER_BUCKET_ORDER
    if curated_groups_panel is not None:
        status_filters += ("groups",)
    if status_filter not in status_filters:
        status_filter = "all"
    view_mode = "cards" if request.GET.get("view") == "cards" else "list"

    # Batch-query latest ProfileSubmission per registered user
    user_ids = [r.user_id for r in all_regs]
    latest_submissions = {}
    if user_ids:
        for sub in (
            ProfileSubmission.objects.filter(profile__user_id__in=user_ids)
            .select_related("profile")
            .order_by("-submitted_at")
        ):
            if sub.profile.user_id not in latest_submissions:
                latest_submissions[sub.profile.user_id] = sub

    for reg in all_confirmed + all_waitlisted + all_other + all_applied:
        reg.latest_submission = latest_submissions.get(reg.user_id)

    confirmed_count = len(all_confirmed)
    seat_holding_count = len(seat_holders)
    # A free event has no payment state: a pending row there is a held place,
    # not a payment due, so both payment counts stay at zero.
    paid_event = event.registration_fee > 0
    payment_due_count = (
        sum(r.status == "pending" and not r.payment_confirmed for r in all_regs)
        if paid_event
        else 0
    )
    payment_complete_count = (
        sum(r.payment_confirmed for r in all_regs) if paid_event else 0
    )
    checked_in_count = sum(r.status == "attended" for r in all_regs)
    expected_count = sum(r.status == "confirmed" for r in all_regs)
    bucket_counts = {key: 0 for key in ROSTER_BUCKET_ORDER}
    for r in all_regs:
        if r.status in bucket_counts:
            bucket_counts[r.status] += 1
    cancelled_regs = []
    if status_filter == "cancelled":
        cancelled_regs = list(
            EventRegistration.objects.filter(event=event, status="cancelled")
            .select_related("user__crushprofile", "preference")
            .order_by("-cancelled_at", "-registered_at")
        )
        cancelled_count = len(cancelled_regs)
    else:
        cancelled_count = EventRegistration.objects.filter(
            event=event, status="cancelled"
        ).count()

    bucket_rank = {key: i for i, key in enumerate(ROSTER_BUCKET_ORDER)}
    if status_filter == "all":
        roster_registrations = sorted(
            all_regs, key=lambda r: bucket_rank.get(r.status, len(bucket_rank))
        )
    elif status_filter == "cancelled":
        roster_registrations = cancelled_regs
    elif status_filter == "payment_due":
        roster_registrations = [
            r for r in all_regs if r.status == "pending" and not r.payment_confirmed
        ]
    elif status_filter == "payment_complete":
        roster_registrations = [r for r in all_regs if r.payment_confirmed]
    elif status_filter == "groups":
        roster_registrations = []
    else:
        roster_registrations = [r for r in all_regs if r.status == status_filter]
    roster_rows = _coach_roster_rows(
        roster_registrations,
        event,
        _roster_payments_by_registration(roster_registrations),
    )
    # Section headers in the All view: one per status, with its count.
    for row in roster_rows:
        row["group_label"] = row["status_label"]
    if status_filter == "all":
        previous = None
        for row in roster_rows:
            status = row["registration"].status
            row["group_start"] = status != previous
            row["group_count"] = bucket_counts.get(status, 0)
            previous = status
            if status == "waitlist":
                row["group_label"] = _("Waitlist")

    started = event.date_time <= timezone.now()
    status_tiles = _roster_status_tiles(
        event, bucket_counts, cancelled_count, len(all_regs), started
    )
    waitlist_count = len(all_waitlisted)
    other_count = len(all_other)
    spots_remaining = max(0, event.max_participants - seat_holding_count)

    # Seat holders never checked in, offered for no-show recording only when
    # the POST would accept it (so the card never shows a refused button).
    from .services.no_shows import (
        NO_SHOW_CANDIDATE_STATUSES,
        candidate_fingerprint,
        no_show_refusal,
    )

    no_show_candidate_ids = [
        r.pk
        for r in all_regs
        if r.status in NO_SHOW_CANDIDATE_STATUSES and r.checked_in_at is None
    ]
    if no_show_candidate_ids and no_show_refusal(event) is not None:
        no_show_candidate_ids = []

    # Post-event activity: connections and sparks
    from .models.crush_spark import CrushSpark

    connections = EventConnection.objects.filter(event=event)
    connection_count = connections.count()
    mutual_connections = connections.filter(
        status__in=["accepted", "coach_reviewing", "coach_approved", "shared"]
    ).count()

    sparks = CrushSpark.objects.filter(event=event)
    spark_count = sparks.count()
    sparks_pending = sparks.filter(
        status__in=[CrushSpark.Status.PENDING_REVIEW, CrushSpark.Status.REQUESTED]
    ).count()

    has_quiz = hasattr(event, "quiz")
    is_quiz_night = event.uses_table_rotation

    from .services.cache_access import can_manage
    from .services.cache_christmas import can_host_christmas_walk
    from .views_crush_cache import _cache_enabled

    can_manage_cache_hunt = (
        hasattr(event, "cache_hunt")
        and _cache_enabled(request, event.cache_hunt, allow_draft=True)
        and can_manage(request.user, event.cache_hunt)
    )
    can_setup_christmas_walk = (
        _cache_enabled(request)
        and can_host_christmas_walk(event)
        and not hasattr(event, "cache_hunt")
        and event.coaches.filter(
            pk=request.coach.pk, is_active=True, user__is_active=True
        ).exists()
    )

    # Per-coach recap: of users this coach onboarded (approved), how many
    # attended, how many sent connection requests, how many had a mutual
    # match, and how many connections of theirs still need an intro approved.
    coach = request.coach
    onboarded_user_ids = set(
        ProfileSubmission.objects.filter(coach=coach, status="approved").values_list(
            "profile__user_id", flat=True
        )
    )
    coach_recap = None
    if onboarded_user_ids:
        attended_user_ids = {
            r.user_id
            for r in all_confirmed
            if r.status == "attended" and r.user_id in onboarded_user_ids
        }
        attended_count_mine = len(attended_user_ids)

        # Connections from this event involving the coach's onboarded users
        connections_for_event = EventConnection.objects.filter(event=event)
        senders_with_mine = (
            connections_for_event.filter(requester_id__in=attended_user_ids)
            .values("requester_id")
            .distinct()
        )
        senders_count = senders_with_mine.count()

        annotated_conns = connections_for_event.annotate_is_mutual().filter(
            requester_id__in=attended_user_ids
        )
        mutual_user_ids = {
            c.requester_id for c in annotated_conns if c.is_mutual_annotated
        }
        mutual_count = len(mutual_user_ids)

        coach_recap = {
            "onboarded_count": len(
                {r.user_id for r in all_regs if r.user_id in onboarded_user_ids}
            ),
            "attended_count": attended_count_mine,
            "senders_count": senders_count,
            "mutual_count": mutual_count,
        }

    # Feedback aggregates (only meaningful after the event has ended).
    from .models import EventFeedback

    feedback_qs = EventFeedback.objects.filter(event=event)
    feedback_total = feedback_qs.count()
    feedback_summary = None
    feedback_responses = []
    if feedback_total:
        promoters = sum(1 for f in feedback_qs if f.is_promoter)
        detractors = sum(1 for f in feedback_qs if f.is_detractor)
        nps = round(((promoters - detractors) * 100.0) / feedback_total)
        avg_score = round(sum(f.nps_score for f in feedback_qs) / feedback_total, 1)
        recommend_count = sum(1 for f in feedback_qs if f.would_recommend)
        feedback_summary = {
            "total": feedback_total,
            "nps": nps,
            "avg_score": avg_score,
            "promoters": promoters,
            "detractors": detractors,
            "recommend_count": recommend_count,
            "recommend_pct": round(recommend_count * 100 / feedback_total),
        }
        feedback_responses = list(
            feedback_qs.select_related("user").order_by("-created_at")
        )

    # Event Lobby preview link: only render it while the lobby feature is
    # live, otherwise the coach would hit the lobby's 404 wall. That same wall
    # (_get_lobby_event) also rejects unpublished and cancelled events, so
    # those must not render the card either.
    from .services.event_lobby import lobby_feature_enabled

    event_lobby_enabled = (
        lobby_feature_enabled() and event.is_published and not event.is_cancelled
    )

    curated_stage_label = None
    if curated_groups_panel:
        curated_stage_label = (
            _("Cancelled")
            if event.is_cancelled
            else _curated_stage_label(
                curated_groups_panel["stage"],
                event,
            )
        )

    # Wine Tasting: guests per formula among seat holders -- the numbers the
    # venue plans glasses and invoices from (paid to the venue on site).
    menu_summary = _menu_summary(seat_holders)

    context = {
        "coach": request.coach,
        "event": event,
        "confirmed_registrations": all_confirmed,
        "event_conflicts": event_conflicts,
        "waitlist_registrations": all_waitlisted,
        "other_registrations": all_other,
        "applied_registrations": all_applied,
        "applied_count": len(all_applied),
        "unnotified_promotions": unnotified_promotions,
        "booking_email_failed": booking_email_failed,
        "confirmed_count": confirmed_count,
        "seat_holding_count": seat_holding_count,
        "payment_due_count": payment_due_count,
        "payment_complete_count": payment_complete_count,
        "checked_in_count": checked_in_count,
        "expected_count": expected_count,
        "waitlist_count": waitlist_count,
        "other_count": other_count,
        "spots_remaining": spots_remaining,
        "total_registrations": len(all_regs),
        "roster_rows": roster_rows,
        "status_filter": status_filter,
        "status_tiles": status_tiles,
        "cancelled_count": cancelled_count,
        "view_mode": view_mode,
        "curated_groups_panel": curated_groups_panel,
        "curated_stage_label": curated_stage_label,
        "gender_pool_stats": gender_pool_stats,
        "menu_summary": menu_summary,
        "connection_count": connection_count,
        "mutual_connections": mutual_connections,
        "spark_count": spark_count,
        "sparks_pending": sparks_pending,
        "has_quiz": has_quiz,
        "is_quiz_night": is_quiz_night,
        "event_lobby_enabled": event_lobby_enabled,
        "can_manage_cache_hunt": can_manage_cache_hunt,
        "can_setup_christmas_walk": can_setup_christmas_walk,
        "feedback_summary": feedback_summary,
        "feedback_responses": feedback_responses,
        "coach_recap": coach_recap,
        "no_show_candidate_count": len(no_show_candidate_ids),
        "no_show_candidates": candidate_fingerprint(no_show_candidate_ids),
    }
    return TemplateResponse(request, "crush_lu/coach_event_detail.html", context)


@coach_required
@require_http_methods(["POST"])
def coach_cache_christmas_setup(request, event_id):
    """Prepare a draft for the assigned coach without publishing or starting it."""
    from .services.cache_christmas import (
        ChristmasSetupUnavailable,
        setup_christmas_hunt,
    )
    from .views_crush_cache import _cache_enabled

    if not _cache_enabled(request):
        raise Http404
    try:
        hunt, created = setup_christmas_hunt(event_id, request.coach.pk)
    except ChristmasSetupUnavailable as exc:
        raise Http404 from exc

    if created:
        messages.success(
            request, _("Draft created. Check all four GPS locations before starting.")
        )
    else:
        messages.info(request, _("This event already has a hunt. Nothing changed."))
    return redirect("crush_lu:cache_coach_dashboard", event_id=hunt.event_id)


@coach_required
@require_http_methods(["POST"])
def coach_mark_paid_cash(request, event_id, registration_id):
    """Record cash a member paid at the door (``services.manual_payments``).

    Open to every active coach, like the other door actions. Posted from the
    check-in page and the event roster; ``next`` sends the coach back to the
    page they used, and only a same-site path is accepted.
    """
    from django.utils.http import url_has_allowed_host_and_scheme

    from .services.manual_payments import CashPaymentRefused, record_cash_payment

    registration = get_object_or_404(
        EventRegistration, pk=registration_id, event_id=event_id
    )
    try:
        record_cash_payment(registration.pk, actor=request.user)
    except CashPaymentRefused as exc:
        messages.error(
            request,
            _("Cash payment not recorded: %(reason)s") % {"reason": exc},
        )
    else:
        messages.success(
            request,
            _("Cash payment recorded for %(name)s.")
            % {"name": _member_display_name(registration)},
        )
    target = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect("crush_lu:coach_event_checkin", event_id=event_id)
    return redirect(target)


def _member_display_name(registration):
    profile = getattr(registration.user, "crushprofile", None)
    return (
        getattr(profile, "display_name", "")
        or registration.user.first_name
        or registration.user.username
    )


@coach_required
@require_http_methods(["POST"])
def coach_mark_event_no_shows(request, event_id):
    """Record the event's no-shows: seat holders who were never checked in.

    The same work and guards as the MeetupEvent admin action
    (``services.no_shows``): refused until the check-in window has closed, for
    a cancelled event, and when nobody was checked in at all. Open to every
    active coach, like the door actions on the same event.
    """
    from .services.no_shows import (
        candidate_fingerprint,
        mark_unattended_no_show,
        no_show_refusal,
        unattended_registrations,
    )

    event = get_object_or_404(MeetupEvent, id=event_id)
    reason = no_show_refusal(event)
    if reason is not None:
        messages.error(
            request,
            _("No-shows were not recorded: %(reason)s.") % {"reason": reason},
        )
        return redirect("crush_lu:coach_event_detail", event_id=event.id)
    # Only the list the coach confirmed. A replayed offline POST or a page
    # left open while someone else changed the roster must not mark more.
    shown_ids = list(unattended_registrations(event).values_list("pk", flat=True))
    if request.POST.get("candidates", "") != candidate_fingerprint(shown_ids):
        messages.error(
            request,
            _(
                "The list of members changed since the page was loaded, so "
                "nothing was recorded. Check it and try again."
            ),
        )
        return redirect("crush_lu:coach_event_detail", event_id=event.id)

    # only_ids: a row restored between the check above and the update is not
    # in the list the coach confirmed, so it is never marked.
    [result] = mark_unattended_no_show(
        [event],
        context=f"Coach no-show (coach {request.coach.pk})",
        only_ids=shown_ids,
        guard=no_show_refusal,
    )
    if result.refusal is not None:
        # The locked re-check caught a change since the check above: the event
        # was cancelled or rescheduled, or a curated group was certified.
        messages.error(
            request,
            _("No-shows were not recorded: %(reason)s.") % {"reason": result.refusal},
        )
        return redirect("crush_lu:coach_event_detail", event_id=event.id)
    updated, left = result.updated, result.left
    # .update() leaves no trace of who did it; this line is the record.
    logger.info(
        "Coach %s marked %s registration(s) of event %s as no-show (%s left)",
        request.coach.pk,
        updated,
        event.pk,
        left,
    )
    if updated or not left:
        messages.success(
            request,
            ngettext(
                "Marked %(count)s registration as no-show.",
                "Marked %(count)s registrations as no-show.",
                updated,
            )
            % {"count": updated},
        )
    if left:
        # Held back by the Google Wallet cap, untouched: the card shows them
        # again on reload, and the next press records them.
        messages.warning(
            request,
            ngettext(
                "%(count)s more member is still to be marked. Press the button "
                "again to finish.",
                "%(count)s more members are still to be marked. Press the button "
                "again to finish.",
                left,
            )
            % {"count": left},
        )
    return redirect("crush_lu:coach_event_detail", event_id=event.id)


@coach_required
def coach_event_checkin(request, event_id):
    """Coach check-in scanner page for scanning attendee QR codes."""
    event = get_object_or_404(MeetupEvent, id=event_id)

    registrations = (
        EventRegistration.objects.filter(event=event)
        .exclude(status="cancelled")
        .select_related("user__crushprofile__assigned_coach__user")
        .order_by("registered_at")
    )

    # "pending" (Pending Payment) holds a seat on a paid event, so those people
    # are expected at the door and must appear on the coach's roster -- omitting
    # them would leave a scannable ticket with no matching row on screen.
    confirmed = [r for r in registrations if r.status in SEAT_HOLDING_STATUSES]
    attended_count = sum(1 for r in confirmed if r.status == "attended")
    # Waitlisted walk-ups: shown in their own section so a coach can promote
    # and check one in without leaving the scanner (the common move once
    # no-shows free up seats).
    waitlisted = [r for r in registrations if r.status == "waitlist"]

    # Ensure all confirmed registrations have check-in tokens for manual fallback
    from crush_lu.views_ticket import _generate_checkin_token

    # Curated evening, selection closed: members left out who may still walk
    # in. A coach admits one with the same one-tap endpoint as a waitlisted
    # walk-up (it seats them in the rebuilt group first).
    not_selected = (
        [r for r in registrations if r.status == "not_selected"]
        if event.uses_curated_registration and event.group_size
        else []
    )

    door_rows = confirmed + waitlisted + not_selected

    # Tokens for confirmed/attended rows ONLY. Promotion is addressed by
    # registration id, not a signed token, so a waitlisted row never needs
    # one — and minting it is not free: _generate_checkin_token saves the
    # registration, and that save fires
    # trigger_wallet_pass_update_on_registration_change, which refreshes
    # Apple/Google Wallet synchronously (the Google call allows 30s). Doing
    # that for every waitlisted row would put a multi-second stall in front
    # of the one page that has to load instantly at the door.
    for reg in confirmed:
        if not reg.checkin_token:
            _generate_checkin_token(reg)

    # Pre-fetch coach assignments for all profiles in one query (avoids N+1)
    from django.urls import reverse as _reverse
    from django.contrib.auth import get_user_model as _get_user_model

    from crush_lu.services.public_verification import annotate_badges

    # Gold-badge and LuxID evidence for every door row in one query.
    _evidence = {
        row.pk: row
        for row in annotate_badges(
            _get_user_model()
            .objects.filter(pk__in=[r.user_id for r in door_rows])
            .only("pk")
        )
    }

    for reg in door_rows:
        try:
            profile = reg.user.crushprofile
            reg.photo_url = (
                _reverse(
                    "crush_lu:serve_profile_photo",
                    kwargs={"user_id": reg.user_id, "photo_field": "photo_1"},
                )
                if profile.photo_1
                else None
            )
            # Trust facts kept apart from approval: approved remotely is not
            # met in person. Same evidence as the public gold badge.
            profile._badge_evidence = _evidence.get(reg.user_id)
            if profile._badge_evidence is None:
                del profile._badge_evidence
            _verification = profile.public_verification
            reg.met_in_person = _verification.kind == "met"
            reg.has_luxid = _verification.luxid
            reg.photo_verified = profile.is_photo_verified
            # The member's PERMANENT coach, not whoever last reviewed their
            # profile. This row is the surface where attendance grants that
            # coach (PR #698), so showing the reviewing coach here described a
            # different relationship under the same word — and, worse, made an
            # attendee with no coach at all look identical to one who has one.
            # A coachless attendee is only repairable at the door: a re-scan
            # never re-fires the assignment signal.
            reg.coach_name = None
            if profile.assigned_coach_id:
                coach_user = profile.assigned_coach.user
                reg.coach_name = (
                    f"{coach_user.first_name} {coach_user.last_name}".strip()
                    or coach_user.username
                )
        except Exception:
            reg.photo_url = None
            reg.coach_name = None

    # Live gender split of who is actually in the room. The waitlist decision
    # at the door depends on the current balance, and the coach dashboard
    # already computes exactly this one page over.
    gender_checked_in = {"F": 0, "M": 0, "other": 0}
    gender_expected = {"F": 0, "M": 0, "other": 0}
    for reg in confirmed:
        gender = getattr(getattr(reg.user, "crushprofile", None), "gender", None)
        key = gender if gender in ("F", "M") else "other"
        gender_expected[key] += 1
        if reg.status == "attended":
            gender_checked_in[key] += 1

    # Quiz table assignment data
    import json

    is_quiz_night = event.uses_table_rotation
    table_assignments = {}
    num_tables = 0
    table_fill = []
    quiz_event = None
    if is_quiz_night:
        try:
            quiz_event = event.quiz
        except Exception:
            pass
    if quiz_event and quiz_event.num_tables:
        from crush_lu.models.quiz import QuizTableMembership

        num_tables = quiz_event.num_tables
        for m in QuizTableMembership.objects.filter(
            table__quiz=quiz_event
        ).select_related("table"):
            table_assignments[m.user_id] = m.table.table_number

        # Build table fill summary
        from collections import Counter

        fill_counts = Counter(table_assignments.values())
        for t in range(1, num_tables + 1):
            table_fill.append({"number": t, "count": fill_counts.get(t, 0)})

    context = {
        "coach": request.coach,
        "event": event,
        "registrations": confirmed,
        "waitlisted": waitlisted,
        "waitlist_count": len(waitlisted),
        "not_selected_walk_ups": not_selected,
        "confirmed_count": len(confirmed),
        "attended_count": attended_count,
        # In the last fifteen minutes the question is who has NOT arrived, and
        # answering it used to mean a subtraction plus scrolling.
        "outstanding_count": len(confirmed) - attended_count,
        "gender_checked_in": gender_checked_in,
        "gender_expected": gender_expected,
        "is_quiz_night": is_quiz_night and quiz_event is not None,
        "table_assignments_json": json.dumps(
            {str(k): v for k, v in table_assignments.items()}
        ),
        "num_tables": num_tables,
        "table_fill_json": json.dumps(table_fill),
    }
    return TemplateResponse(request, "crush_lu/coach_event_checkin.html", context)


def _most_recently_active_first(queryset, user_path):
    """Order ``queryset`` by when the member behind each row last used Crush.lu.

    ``user_path`` is the lookup from a row to its user (``"user"``,
    ``"profile__user"``). ``UserActivity`` only exists once a member has opened a
    page while signed in, so members without one fall back to their last sign-in
    and then to their signup date. Each row carries the date as ``last_active``.
    """
    return queryset.annotate(
        last_active=Coalesce(
            f"{user_path}__activity__last_seen",
            f"{user_path}__last_login",
            f"{user_path}__date_joined",
        )
    ).order_by("-last_active", "-pk")


@coach_required
def coach_event_sms_invite(request, event_id):
    """Page listing eligible profiles with verified phones for SMS event invites."""
    from datetime import date
    from urllib.parse import quote

    from django.db.models import OuterRef, Q, Subquery
    from django.urls import reverse
    from django.utils.formats import date_format

    from .models import CallAttempt
    from .models.site_config import CrushSiteConfig

    event = get_object_or_404(MeetupEvent, id=event_id)
    coach = request.coach
    config = CrushSiteConfig.get_config()
    coach_name = coach.user.first_name or "Coach"

    # event_url is built per-profile inside _build_sms_uri using the recipient's language

    # --- Age filter boundaries (same pattern as user_segments._age_range_queryset) ---
    today = date.today()
    max_dob = date(today.year - event.min_age, today.month, today.day)
    min_dob = date(today.year - event.max_age - 1, today.month, today.day)
    has_age_filter = event.min_age != 18 or event.max_age != 99

    age_q = Q(date_of_birth__gt=min_dob, date_of_birth__lte=max_dob)
    age_q_lenient = age_q | Q(
        date_of_birth__isnull=True
    )  # include profiles missing DOB
    # For age-restricted events use strict filter — NULL DOB profiles are rejected
    # at registration and would bounce on click-through if invited.
    age_filter = age_q if has_age_filter else age_q_lenient

    # Age filter through profile__ FK (for ProfileSubmission queries).
    # Mirrors `age_filter` above: on an age-restricted event `event_register`
    # refuses a NULL date_of_birth outright before registration, so inviting
    # those profiles spends an SMS on a click-through that always bounces.
    sub_age_q_strict = Q(
        profile__date_of_birth__gt=min_dob, profile__date_of_birth__lte=max_dob
    )
    sub_age_q = (
        sub_age_q_strict
        if has_age_filter
        else sub_age_q_strict | Q(profile__date_of_birth__isnull=True)
    )

    # --- Language filter ---
    lang_q = Q()
    sub_lang_q = Q()
    has_language_filter = bool(event.languages)
    if has_language_filter:
        for code in event.languages:
            lang_q |= Q(event_languages__contains=[code])
            sub_lang_q |= Q(profile__event_languages__contains=[code])

    # --- Base phone filters ---
    phone_q = Q(phone_number__isnull=False, phone_verified=True) & ~Q(phone_number="")
    sub_phone_q = Q(
        profile__phone_number__isnull=False, profile__phone_verified=True
    ) & ~Q(profile__phone_number="")

    # --- Build profile pools based on event.profile_requirement ---
    pending_submissions_qs = ProfileSubmission.objects.none()
    profile_pool_qs = CrushProfile.objects.none()
    pool_label = ""

    if event.profile_requirement == "unverified":
        # Current behavior: pending/recontact submissions + profiles with no submission
        latest_status_for_submission = Subquery(
            ProfileSubmission.objects.filter(profile=OuterRef("profile_id"))
            .order_by("-submitted_at")
            .values("status")[:1]
        )
        pending_submissions_qs = (
            ProfileSubmission.objects.filter(
                status__in=["pending", "recontact_coach"],
            )
            .filter(sub_phone_q)
            .filter(sub_age_q)
            # De-dupe against the expired-latest pool below: a profile whose
            # newest row is expired lands there as "no submission", so an
            # older surviving pending/recontact row must not list the same
            # member a second time here.
            .annotate(profile_latest_status=latest_status_for_submission)
            .exclude(profile_latest_status="expired")
        )
        if has_language_filter:
            pending_submissions_qs = pending_submissions_qs.filter(sub_lang_q)
        pending_submissions_qs = _most_recently_active_first(
            pending_submissions_qs.select_related("profile__user", "coach__user"),
            "profile__user",
        )

        # "No submission" here follows the expired-latest invariant: a profile
        # whose newest submission is expired (closed out by the pivot cleanup)
        # behaves like one with no submission at all, so that cohort stays
        # invitable to unverified/entry events. Approved profiles are excluded
        # to mirror event_register, which rejects is_approved users for
        # unverified events — e.g. a cleanup user who has since verified via
        # LuxID while their expired row remains the latest.
        latest_submission_status = Subquery(
            ProfileSubmission.objects.filter(profile=OuterRef("pk"))
            .order_by("-submitted_at")
            .values("status")[:1]
        )
        profile_pool_qs = (
            CrushProfile.objects.filter(phone_q)
            .filter(age_filter)
            .filter(is_approved=False)
            # A profile rejected without a ProfileSubmission row has
            # latest_submission_status NULL, so the submission filter below
            # lets it through — and the registration gate then refuses it.
            .exclude(verification_status="rejected")
            .annotate(latest_submission_status=latest_submission_status)
            .filter(
                Q(latest_submission_status__isnull=True)
                | Q(latest_submission_status="expired")
            )
        )
        if has_language_filter:
            # Strict match, like the other branches: registration calls
            # user_meets_language_requirement, which refuses a profile with no
            # overlapping event language — including one that declares none at
            # all. Admitting empty/NULL here invited exactly those members and
            # the gate then bounced them.
            profile_pool_qs = profile_pool_qs.filter(lang_q)
        profile_pool_qs = profile_pool_qs.select_related("user")
        pool_label = _("Incomplete Profiles")

    elif event.profile_requirement == "completed":
        # Entry event: anyone with a completed (phone-verified) profile is a
        # candidate to invite — verified or not. They get verified in person
        # when they attend. Mirror the event_register allowlist: only verified
        # or pending (submitted) profiles qualify — never incomplete/rejected,
        # who would be bounced at registration even with a verified phone.
        profile_pool_qs = (
            CrushProfile.objects.filter(phone_q)
            .filter(verification_status__in=["verified", "pending"])
            .filter(age_filter)
        )
        if has_language_filter:
            # Strict match — registration calls user_meets_language_requirement,
            # which rejects profiles with no overlapping event language (empty or
            # NULL included). Don't invite users who'd be bounced on click-through.
            profile_pool_qs = profile_pool_qs.filter(lang_q)
        profile_pool_qs = profile_pool_qs.select_related("user")
        pool_label = _("Completed Profiles (entry event)")

    elif event.profile_requirement == "approved":
        profile_pool_qs = CrushProfile.objects.filter(
            phone_q, verification_status="verified"
        ).filter(age_filter)
        if has_language_filter:
            profile_pool_qs = profile_pool_qs.filter(lang_q)
        profile_pool_qs = profile_pool_qs.select_related("user")
        pool_label = _("Approved Profiles")

    elif event.profile_requirement == "coach_assigned":
        # Not a Premium pool: `assigned_coach` is granted free on first
        # attendance, so this is "has a coach", not "has paid". Rejected
        # profiles keep their coach (nothing clears it), so exclude them or the
        # invite leads to a registration that refuses them.
        profile_pool_qs = (
            CrushProfile.objects.filter(phone_q, assigned_coach__isnull=False)
            .exclude(verification_status="rejected")
            .filter(age_filter)
        )
        if has_language_filter:
            profile_pool_qs = profile_pool_qs.filter(lang_q)
        profile_pool_qs = profile_pool_qs.select_related("user", "assigned_coach__user")
        pool_label = _("Members with an assigned coach")

    elif event.profile_requirement == "profile_exists":
        # Mirror the gate: any profile except rejected.
        profile_pool_qs = (
            CrushProfile.objects.filter(phone_q)
            .exclude(verification_status="rejected")
            .filter(age_filter)
        )
        if has_language_filter:
            profile_pool_qs = profile_pool_qs.filter(lang_q)
        profile_pool_qs = profile_pool_qs.select_related("user")
        pool_label = _("All profiles (except rejected)")

    else:  # "none"
        profile_pool_qs = CrushProfile.objects.filter(phone_q).filter(age_filter)
        if has_language_filter:
            # Strict match — see the `unverified` branch above. `none` waives the
            # *profile* requirement, not the language one: event_register still
            # calls user_meets_language_requirement for any event with languages.
            profile_pool_qs = profile_pool_qs.filter(lang_q)
        profile_pool_qs = profile_pool_qs.select_related("user")
        pool_label = _("All Profiles")

    profile_pool_qs = _most_recently_active_first(profile_pool_qs, "user")

    # Get IDs of submissions already sent an invite for this event
    already_sent_submission_ids = set(
        CallAttempt.objects.filter(
            event=event, result="event_invite_sms", submission__isnull=False
        ).values_list("submission_id", flat=True)
    )

    # Get IDs of profiles (without submission) already sent an invite.
    # Also counts attempts logged against a submission — e.g. an invite sent
    # while the row was still pending before the pivot cleanup expired it —
    # so an expired-latest profile landing in the no-submission pool keeps
    # its sent state instead of inviting the member twice.
    already_sent_profile_ids = set(
        CallAttempt.objects.filter(
            event=event, result="event_invite_sms", profile__isnull=False
        ).values_list("profile_id", flat=True)
    ) | set(
        CallAttempt.objects.filter(
            event=event, result="event_invite_sms", submission__isnull=False
        ).values_list("submission__profile_id", flat=True)
    )

    # Users already registered for this event
    registered_user_ids = set(
        EventRegistration.objects.filter(event=event)
        .exclude(status="cancelled")
        .values_list("user_id", flat=True)
    )

    # Bulk-load assigned coaches for pool profiles via their latest submission
    pool_profile_ids = list(profile_pool_qs.values_list("id", flat=True))
    profile_to_coach = {}
    if pool_profile_ids:
        for sub in (
            ProfileSubmission.objects.filter(profile_id__in=pool_profile_ids)
            .select_related("coach__user")
            .order_by("-submitted_at")
        ):
            profile_to_coach.setdefault(sub.profile_id, sub.coach)

    submitted_profiles = []
    unsubmitted_profiles = []
    waitlisted_profiles = []
    gender_counts = {"F": 0, "M": 0, "other": 0}
    already_sent_count = 0
    already_registered_count = 0

    def _build_sms_uri(profile, template_prefix="sms_event_invite_template"):
        """Build SMS URI for a profile using the given template prefix."""
        from django.utils import translation as _translation

        lang = getattr(profile, "preferred_language", "en") or "en"
        field = f"{template_prefix}_{lang}"
        fallback_field = f"{template_prefix}_en"
        template = getattr(config, field, None) or getattr(config, fallback_field, None)
        if not template:
            template = config.sms_event_invite_template_en
        first_name = profile.user.first_name or ""
        # Activate recipient's language so event.title (modeltranslation) and
        # the URL prefix both use their language, not the coach's.
        with _translation.override(lang):
            profile_event_url = request.build_absolute_uri(
                reverse("crush_lu:event_detail", args=[event.id])
            )
            event_title = event.title
            event_date_str = date_format(
                event.date_time, format="SHORT_DATE_FORMAT", use_l10n=True
            )
        sms_body = template.format(
            first_name=first_name,
            coach_name=coach_name,
            event_title=event_title,
            event_date=event_date_str,
            event_url=profile_event_url,
        )
        return lang, f"sms:{profile.phone_number}?body={quote(sms_body, safe='')}"

    def _count_gender(gender):
        if gender == "F":
            gender_counts["F"] += 1
        elif gender == "M":
            gender_counts["M"] += 1
        else:
            gender_counts["other"] += 1

    # Process submissions (only for "unverified" events)
    for sub in pending_submissions_qs:
        profile = sub.profile

        lang, sms_uri = _build_sms_uri(profile)
        _lm_lang, sms_uri_lm = _build_sms_uri(
            profile, "sms_last_minute_invite_template"
        )

        sent = sub.id in already_sent_submission_ids
        if sent:
            already_sent_count += 1

        registered = profile.user_id in registered_user_ids
        if registered:
            already_registered_count += 1

        gender = profile.gender
        _count_gender(gender)

        submitted_profiles.append(
            {
                "submission": sub,
                "profile": profile,
                "row_id": f"sub-{sub.id}",
                "display_name": profile.display_name,
                "gender": gender,
                "age": profile.age,
                "language": lang,
                "status": sub.status,
                "sms_uri": sms_uri,
                "sms_uri_last_minute": sms_uri_lm,
                "already_sent": sent,
                "already_registered": registered,
                "assigned_coach": sub.coach,
                "last_active": sub.last_active,
            }
        )

    # Process profile pool
    for profile in profile_pool_qs:
        lang, sms_uri = _build_sms_uri(profile)
        _lm_lang, sms_uri_lm = _build_sms_uri(
            profile, "sms_last_minute_invite_template"
        )

        sent = profile.id in already_sent_profile_ids
        if sent:
            already_sent_count += 1

        registered = profile.user_id in registered_user_ids
        if registered:
            already_registered_count += 1

        gender = profile.gender
        _count_gender(gender)

        unsubmitted_profiles.append(
            {
                "submission": None,
                "profile": profile,
                "row_id": f"prof-{profile.id}",
                "display_name": profile.display_name,
                "gender": gender,
                "age": profile.age,
                "language": lang,
                "status": "no_submission",
                "sms_uri": sms_uri,
                "sms_uri_last_minute": sms_uri_lm,
                "already_sent": sent,
                "already_registered": registered,
                "assigned_coach": profile_to_coach.get(profile.id),
                "last_active": profile.last_active,
            }
        )

    # Build waitlisted profiles list (priority targets for last-minute mode).
    # Kept in registration order: a freed spot goes to whoever waited longest.
    waitlisted_qs = EventRegistration.objects.filter(
        event=event, status="waitlist"
    ).select_related("user__crushprofile")
    for reg in waitlisted_qs:
        profile = getattr(reg.user, "crushprofile", None)
        if not profile or not profile.phone_number or not profile.phone_verified:
            continue
        lang, sms_uri = _build_sms_uri(profile)
        _lm_lang, sms_uri_lm = _build_sms_uri(
            profile, "sms_last_minute_invite_template"
        )
        already_sent = profile.id in already_sent_profile_ids
        waitlisted_profiles.append(
            {
                "submission": None,
                "profile": profile,
                "row_id": f"wait-{profile.id}",
                "display_name": profile.display_name,
                "gender": profile.gender,
                "age": profile.age,
                "language": lang,
                "status": "waitlist",
                "sms_uri": sms_uri,
                "sms_uri_last_minute": sms_uri_lm,
                "already_sent": already_sent,
                "already_registered": True,
                "assigned_coach": profile_to_coach.get(profile.id),
            }
        )

    cancelled_count = EventRegistration.objects.filter(
        event=event, status="cancelled"
    ).count()

    # Each row's photo looks up its coach-set focus (photo_framing): one
    # query for the page, not one per row.
    prefetch_related_objects(
        [
            row["profile"]
            for row in (
                *submitted_profiles,
                *unsubmitted_profiles,
                *waitlisted_profiles,
            )
        ],
        "photo_framings",
    )

    context = {
        "event": event,
        "submitted_profiles": submitted_profiles,
        "unsubmitted_profiles": unsubmitted_profiles,
        "waitlisted_profiles": waitlisted_profiles,
        "total_eligible": len(submitted_profiles) + len(unsubmitted_profiles),
        "submitted_count": len(submitted_profiles),
        "unsubmitted_count": len(unsubmitted_profiles),
        "waitlisted_count": len(waitlisted_profiles),
        "gender_counts": gender_counts,
        "already_sent_count": already_sent_count,
        "already_registered_count": already_registered_count,
        "cancelled_count": cancelled_count,
        "coach": coach,
        "profile_requirement": event.profile_requirement,
        "profile_requirement_display": event.get_profile_requirement_display(),
        "has_age_filter": has_age_filter,
        "min_age": event.min_age,
        "max_age": event.max_age,
        "has_language_filter": has_language_filter,
        "event_languages_display": event.get_languages_display,
        "pool_label": pool_label,
    }
    return TemplateResponse(request, "crush_lu/coach_event_sms_invite.html", context)


def _build_last_minute_sms_uri(request, event, profile, coach_name):
    """Build the last-minute SMS URI independently of the main view's nested helper."""
    from urllib.parse import quote

    from django.urls import reverse
    from django.utils import translation as _translation
    from django.utils.formats import date_format

    from .models.site_config import CrushSiteConfig

    config = CrushSiteConfig.get_config()
    template_prefix = "sms_last_minute_invite_template"
    lang = getattr(profile, "preferred_language", "en") or "en"
    field = f"{template_prefix}_{lang}"
    fallback_field = f"{template_prefix}_en"
    template = getattr(config, field, None) or getattr(config, fallback_field, None)
    if not template:
        template = config.sms_event_invite_template_en
    first_name = profile.user.first_name or ""
    with _translation.override(lang):
        profile_event_url = request.build_absolute_uri(
            reverse("crush_lu:event_detail", args=[event.id])
        )
        event_title = event.title
        event_date_str = date_format(
            event.date_time, format="SHORT_DATE_FORMAT", use_l10n=True
        )
    sms_body = template.format(
        first_name=first_name,
        coach_name=coach_name,
        event_title=event_title,
        event_date=event_date_str,
        event_url=profile_event_url,
    )
    return f"sms:{profile.phone_number}?body={quote(sms_body, safe='')}"


@coach_required
@require_http_methods(["POST"])
def coach_log_event_sms_sent(request, event_id, submission_id):
    """Log that an event invite SMS was sent - HTMX endpoint."""
    from .models import CallAttempt

    event = get_object_or_404(MeetupEvent, id=event_id)
    coach = request.coach
    submission = get_object_or_404(
        ProfileSubmission.objects.select_related("profile__user"),
        id=submission_id,
    )

    # Prevent duplicate logging
    already_exists = CallAttempt.objects.filter(
        submission=submission, event=event, result="event_invite_sms"
    ).exists()

    if not already_exists:
        CallAttempt.objects.create(
            submission=submission,
            result="event_invite_sms",
            coach=coach,
            event=event,
            notes=_("Event invite SMS sent for: %(event)s") % {"event": event.title},
        )

    sms_uri_last_minute = _build_last_minute_sms_uri(
        request, event, submission.profile, coach.user.first_name or "Coach"
    )
    return render(
        request,
        "crush_lu/_sms_invite_row_sent.html",
        {
            "submission": submission,
            "event": event,
            "sms_uri_last_minute": sms_uri_last_minute,
        },
    )


@coach_required
@require_http_methods(["POST"])
def coach_log_event_sms_sent_by_profile(request, event_id, profile_id):
    """Log SMS sent for a profile that has no submission yet."""
    from .models import CallAttempt

    event = get_object_or_404(MeetupEvent, id=event_id)
    coach = request.coach
    profile = get_object_or_404(CrushProfile, id=profile_id)

    # Prevent duplicate logging
    already_exists = CallAttempt.objects.filter(
        profile=profile, event=event, result="event_invite_sms"
    ).exists()

    if not already_exists:
        CallAttempt.objects.create(
            profile=profile,
            result="event_invite_sms",
            coach=coach,
            event=event,
            notes=_("Event invite SMS sent for: %(event)s") % {"event": event.title},
        )

    sms_uri_last_minute = _build_last_minute_sms_uri(
        request, event, profile, coach.user.first_name or "Coach"
    )
    return render(
        request,
        "crush_lu/_sms_invite_row_sent.html",
        {"event": event, "sms_uri_last_minute": sms_uri_last_minute},
    )


def _real_person_overview_card(coach, member, profile):
    """Status card for the member page: the latest Connect real-person check.

    Status only: never notes, checklist or the checking coach. This page is
    open to every coach, and to the member too when they are a coach, so two
    kinds of outcome are held back:

    * what the member is never told (unreachable, released, suspected fake,
      revoked), when they read their own page, in line with what the GDPR
      export holds back;
    * integrity outcomes (suspected fake, revoked) from a coach who is neither
      a superuser nor the coach who made that check. A suspected fake is "a
      superuser-only fact" (``ConnectRealPersonCheck.__str__``), and the claim
      page keeps a pending report just as vague; they read "Closed" here.
    """
    from .models import ConnectRealPersonCheck
    from .services.real_person_check import (
        granted_badge_medium,
        real_person_badge_visible,
    )

    now = timezone.now()
    is_self = member.pk == coach.user_id
    latest = (
        ConnectRealPersonCheck.objects.filter(profile=profile)
        .order_by("-claimed_at", "-pk")
        .first()
    )
    check = None
    if latest is not None:
        live = latest.is_live(now) or (
            latest.purpose == "connect_week" and latest.coach_id is None
        )
        # A lapsed claim is a released one; the row is only closed lazily.
        status = (
            latest.status
            if latest.status != ConnectRealPersonCheck.STATUS_OPEN or live
            else ConnectRealPersonCheck.STATUS_RELEASED
        )
        if not is_self or status in (
            ConnectRealPersonCheck.STATUS_OPEN,
            ConnectRealPersonCheck.STATUS_PASSED,
            ConnectRealPersonCheck.STATUS_DECLINED,
        ):
            label = dict(ConnectRealPersonCheck.STATUS_CHOICES)[status]
            if status in (
                ConnectRealPersonCheck.STATUS_SUSPECTED_FAKE,
                ConnectRealPersonCheck.STATUS_REVOKED,
            ) and not (coach.user.is_superuser or latest.coach_id == coach.pk):
                # Not even the context carries the verdict.
                status, label = "closed", _("Closed")
            check = {
                "purpose": latest.purpose,
                "status": status,
                "status_label": label,
                "medium_label": latest.get_medium_display() if latest.medium else "",
                "at": latest.decided_at or latest.claimed_at,
                # Only the claiming coach gets a way back in, never the member.
                "open_id": (
                    latest.pk
                    if live and latest.coach_id == coach.pk and not is_self
                    else None
                ),
            }
    return {
        "is_self": is_self,
        "check": check,
        "badge_medium": granted_badge_medium(profile),
        "badge_visible": real_person_badge_visible(),
    }


@coach_required
def coach_member_overview(request, user_id):
    """Coach view of a member's profile, event history, and connections"""
    from django.contrib.auth.models import User
    from .services.real_person_check import real_person_check_enabled

    member = get_object_or_404(User, id=user_id)

    # Get profile (may not exist for invitation-only guests)
    try:
        profile = member.crushprofile
    except CrushProfile.DoesNotExist:
        profile = None

    # All profile submissions (for full history) + latest
    all_submissions = (
        ProfileSubmission.objects.filter(profile=profile)
        .select_related("coach")
        .order_by("-submitted_at")
        if profile
        else ProfileSubmission.objects.none()
    )
    latest_submission = all_submissions.first() if profile else None

    # Social login provider (same pattern as coach_review_profile)
    social_account = member.socialaccount_set.first() if profile else None

    # Event history
    event_registrations = (
        EventRegistration.objects.filter(user=member)
        .select_related("event")
        .order_by("-event__date_time")
    )

    # Connections made. A pre-`shared` crush lead is visible only to its
    # routed coach: this page renders both directions including the incoming
    # requester's name, so without the filter an unrelated coach — or the
    # recipient's own co-coach, before the two coaches have agreed the
    # introduction is happening — would learn the crusher's identity here.
    # Unrouted pool leads stay hidden too; this is a member record, not a
    # triage surface. `shared` rows are a completed introduction.
    connections = (
        EventConnection.objects.filter(Q(requester=member) | Q(recipient=member))
        .exclude(
            Q(flow=EventConnection.FLOW_CRUSH)
            & ~Q(status="shared")
            & ~Q(assigned_coach=request.coach)
        )
        .select_related("event", "requester", "recipient")
        .order_by("-requested_at")[:10]
    )

    # Available coaches for reassignment dropdown
    all_coaches = CrushCoach.objects.filter(is_active=True).select_related("user")

    # Personality traits
    if profile:
        qualities = profile.qualities.all()
        defects = profile.defects.all()
        sought_qualities = profile.sought_qualities.all()
    else:
        from .models import Trait

        qualities = defects = sought_qualities = Trait.objects.none()

    # Zodiac info (computed from date_of_birth)
    zodiac_info = None
    if profile and profile.astro_enabled and profile.date_of_birth:
        western_sign = get_western_zodiac(profile.date_of_birth)
        chinese_animal = get_chinese_zodiac(profile.date_of_birth)
        zodiac_info = {
            "western_sign": ZODIAC_SIGN_LABELS.get(western_sign, western_sign),
            "western_emoji": ZODIAC_SIGN_EMOJIS.get(western_sign, ""),
            "western_element": get_western_element(western_sign),
            "chinese_animal": CHINESE_ANIMAL_LABELS.get(chinese_animal, chinese_animal),
            "chinese_emoji": CHINESE_ANIMAL_EMOJIS.get(chinese_animal, ""),
        }

    # Call attempts. Contact attempts of a Connect real-person check are left
    # out: their notes are the checking coach's, and this page is open to every
    # coach, including the member themself when they are a coach too. The
    # check's own page shows them (spec: ai-memory-hub/specs/
    # 2026-10-24-crush-connect-real-person-check.md).
    call_attempts = (
        CallAttempt.objects.filter(profile=profile, real_person_check__isnull=True)
        .select_related("coach", "event")
        .order_by("-attempt_date")[:20]
        if profile
        else CallAttempt.objects.none()
    )

    # Coach sessions
    coach_sessions = (
        CoachSession.objects.filter(user=member)
        .select_related("coach")
        .order_by("-created_at")[:20]
    )

    # User activity
    try:
        user_activity = member.activity
    except UserActivity.DoesNotExist:
        user_activity = None

    # Crush sparks
    crush_sparks = (
        CrushSpark.objects.filter(Q(sender=member) | Q(recipient=member))
        .select_related("event", "sender", "recipient", "assigned_coach")
        .order_by("-created_at")[:10]
    )

    context = {
        "coach": request.coach,
        "member": member,
        "profile": profile,
        "latest_submission": latest_submission,
        # Claim and Reassign only act on a review that is still open: on a
        # closed one they would rewrite who reviewed the member.
        "review_open": bool(
            latest_submission
            and latest_submission.status in ProfileSubmission.ACTIVE_REVIEW_STATUSES
        ),
        "all_submissions": all_submissions,
        "social_account": social_account,
        "event_registrations": event_registrations,
        "connections": connections,
        "all_coaches": all_coaches,
        "qualities": qualities,
        "defects": defects,
        "sought_qualities": sought_qualities,
        "zodiac_info": zodiac_info,
        "call_attempts": call_attempts,
        "coach_sessions": coach_sessions,
        "user_activity": user_activity,
        "crush_sparks": crush_sparks,
        # Behind the flag, and only for a member who has a profile.
        "real_person_card": (
            _real_person_overview_card(request.coach, member, profile)
            if profile is not None and real_person_check_enabled()
            else None
        ),
    }
    return TemplateResponse(request, "crush_lu/coach_member_overview.html", context)


@coach_required
@require_http_methods(["POST"])
def coach_verify_member(request, user_id):
    """Handle older overview forms still open when the workspace replaced them.

    Records ``admin`` — "Verified by Crush.lu" — and deliberately NOT
    ``coach_event``: `CrushProfile.has_attended_event` and
    `services.crush_connect.filter_connect_identity_verified` read
    ``coach_event``/``premium_coach`` as proof that somebody stood in front of
    a coach at a door, and this action carries no such proof.
    """
    from django.contrib.auth.models import User

    coach = request.coach
    now = timezone.now()
    member = get_object_or_404(User, id=user_id)

    # A deliberate second step, not a decorated form: this is the one
    # verification path with no QR scan and no screening call behind it, so
    # the coach has to say they checked rather than land on it by a stray POST.
    if request.POST.get("confirm") != "yes":
        messages.error(
            request,
            _("Confirm you have checked this member's identity before verifying."),
        )
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    try:
        profile = member.crushprofile
    except CrushProfile.DoesNotExist:
        messages.error(request, _("This member has no profile to verify."))
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    # The list already excludes these, but this endpoint reloads any user by
    # id: a stale link or a hand-made POST would otherwise verify a banned or
    # deactivated account — and then pay its referrer and mail it a welcome.
    # A ban leaves the profile row in place, so it has to be checked here too.
    # Same rule the door enforces in `_attest_and_record_photo`: a coach who
    # is also a member must not verify themselves. This surface makes it
    # easier, not harder — the team-wide list shows the coach their own
    # unverified profile with an "Open profile" link straight to the form.
    if member.pk == coach.user_id:
        logger.warning(
            "[PANEL-VERIFY] Refused self-verification: coach %s targeted their "
            "own profile",
            coach.pk,
        )
        messages.error(request, _("You cannot verify your own profile."))
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    if not member.is_active or not profile.is_active:
        messages.error(request, _("This member's account is not active."))
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    consent = UserDataConsent.objects.filter(user=member).first()
    if consent is None or not consent.crushlu_consent_given:
        # The list filters these out; this endpoint has to refuse them
        # independently. Verifying somebody who abandoned the consent screen
        # would write an approval record, pay a referrer and mail an approval
        # to an account that never agreed to the Crush.lu profile layer.
        messages.error(request, _("This member has not consented to Crush.lu."))
        return redirect("crush_lu:coach_member_overview", user_id=user_id)
    if consent.crushlu_banned:
        messages.error(request, _("This member is banned from Crush.lu."))
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    # The coach signs "their photo matches", which is not a statement anyone
    # can make about a profile with no photo — and the page surfaces exactly
    # these under the "No photo" signal, so the form is one click away. A
    # coach who did meet them in person has the door path, which carries a
    # scan instead of a checkbox.
    current_photo_key = getattr(profile.photo_1, "name", "") or ""
    if not current_photo_key:
        messages.error(
            request,
            _("This member has no photo yet, so it cannot be checked here."),
        )
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    # Check the displayed key here and its approval again under lock.
    if (request.POST.get("photo_key") or "") != current_photo_key:
        messages.error(
            request,
            _("This member's photo changed. Reload and check the new one."),
        )
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    # Same entitlement gate as the door's Verify button, and for the same
    # reason: `assigned_coach` is granted free on first attendance, so keying
    # off the FK would make an ordinary member "premium" and lock every other
    # coach out of verifying them.
    if profile.premium_locked_to_other_coach(coach):
        messages.error(
            request, _("This premium member is verified by their own coach.")
        )
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    # This page never meets the member in person: see REJECTION_LIFT_REFUSAL.
    if profile.verification_status == "rejected":
        messages.error(request, REJECTION_LIFT_REFUSAL)
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    # A date of birth on file (typed, or LuxID's own) says under 18.
    if is_underage(profile):
        messages.error(request, UNDERAGE_REFUSAL)
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    reason = (request.POST.get("reason") or "").strip()[:500]
    # How the coach checked. "On a call" is saved as its own method so the
    # team can see how many members the call queue verifies; anything else
    # stays "Verified by Crush.lu". Neither counts as seen in person.
    method = "coach_call" if request.POST.get("how") == "call" else "admin"

    with transaction.atomic():
        if not lock_approved_main_photo(profile, current_photo_key):
            messages.error(
                request,
                _("Approve the current main photo before verifying this member."),
            )
            return redirect("crush_lu:coach_verify_workspace", profile_id=profile.pk)
        claimed = claim_profile_verification(
            profile,
            method=method,
            approved_at=now,
            claim_from=("incomplete", "pending"),
        )
        if not claimed:
            profile.refresh_from_db()
            if profile.verification_status == "verified":
                messages.info(request, _("This member is already verified."))
            else:
                messages.error(
                    request, _("Could not verify this profile. Please try again.")
                )
            return redirect("crush_lu:coach_member_overview", user_id=user_id)

        _record_panel_verification(profile, coach, now, reason)
        # The coach who verified becomes the member's coach (as at the door).
        from .services.verification_claim import grant_verifying_coach

        grant_verifying_coach(profile, coach, now)

    logger.info(
        "Coach %s verified user %s from the coach panel (method=%s)",
        coach.pk,
        member.pk,
        method,
    )

    try:
        # `claim_profile_verification` is a QuerySet.update() and so bypasses
        # post_save. Same explicit re-run the coach-review approve and the
        # door-reject paths make, or the shared-mailbox contact keeps serving
        # the old pending/rejected status until some unrelated save happens.
        from .signals import sync_profile_to_outlook

        sync_profile_to_outlook(
            sender=CrushProfile,
            instance=profile,
            created=False,
            update_fields=None,
        )
    except Exception:
        logger.exception(
            "Failed to sync panel-verified profile %s to Outlook", profile.pk
        )

    # Referral credit + welcome email, shared with the door so a member
    # verified here is not silently denied the reward and the welcome mail
    # every other verification path sends.
    _run_post_verification_side_effects(member, profile, request, f"panel:{member.pk}")

    messages.success(
        request,
        _("%(name)s is now verified.") % {"name": profile.display_name or member.email},
    )
    return redirect("crush_lu:coach_member_overview", user_id=user_id)


def _record_panel_verification(profile, coach, now, reason):
    """Leave a durable, coach-attributed record of a panel verification.

    Not `views_checkin._apply_verification`, and the difference is the point:
    that helper only ever *updates* a submission, because at a door there is
    always a registration to hang the decision on. Here the common case is a
    member with no submission at all, or one the pivot cleanup expired — and a
    verification whose only trace is a log line is not auditable. So an open
    submission is closed in place where one exists, and a terminal approved row
    is written where none does. Either way the decision lands in
    `coach_verification_history` under the coach who made it.
    """
    note = _panel_verification_note(coach, reason)

    # `latest_for_profile` returns None when the newest row is expired: that
    # story is closed and must not be reopened, so those profiles take the
    # create branch and get a fresh terminal row instead.
    #
    # Every still-open review state closes here, not just "pending": a
    # `recontact_coach` or `revision` row left open keeps the member in
    # `coach_profiles`, which selects those statuses directly and does not
    # exclude verified profiles — so the original coach would go on being
    # asked to chase somebody who is already verified.
    closable = ProfileSubmission.ACTIVE_REVIEW_STATUSES + ("rejected",)
    # LOCK ORDER: CrushProfile → ProfileSubmission → ScreeningSlot, the order
    # every verification path uses. The caller's `claim_profile_verification`
    # UPDATE already holds the profile row; the submission lock comes next, and
    # before the booked-slot read below. `ScreeningSlot.claim_for_submission`
    # takes this same lock before it books, so a concurrent self-booking either
    # commits first — its slot is then visible here and released — or waits and
    # then sees "approved" and is refused. Unlocked, the slot query could run
    # before that booking committed and leave it active for a verified member.
    submission = ProfileSubmission.latest_for_profile(profile, for_update=True)
    if submission is not None and submission.status in closable:
        reopened = submission.status == "rejected"
        submission.status = "approved"
        submission.reviewed_at = now
        # `review_call_completed` is deliberately left alone. This path
        # requires no screening call — unlike `coach_review_profile`, which
        # refuses to approve without one — so setting it would invent a call
        # that never happened: the member overview would show "Call Completed"
        # and `business_plan_metrics` would count the row in
        # `calls_with_review`. An existing True is a real call and survives.
        # The acting coach owns this decision — unlike the door's
        # `_apply_verification`, which only fills an empty coach because the
        # scan records attendance rather than a review. This helper exists to
        # put the verification in `coach_verification_history`, and that view
        # filters on `coach=coach`: leaving the previous owner on the row
        # credits them with a review they did not do and hides it from the
        # coach who did it.
        submission.coach = coach
        entry = f"{note} (rejection overturned)" if reopened else note
        submission.coach_notes = (
            (submission.coach_notes + "\n" if submission.coach_notes else "") + entry
        ).strip()
        _release_booked_screening_slots(submission, coach)
        submission.save(
            update_fields=[
                "status",
                "reviewed_at",
                "coach_notes",
                "coach",
                "system_actions",
            ]
        )
        return submission

    if submission is not None and submission.status == "approved":
        # Already-approved latest alongside an unverified profile is a split
        # state the claim above just repaired. The earlier approval genuinely
        # happened, so its coach and `reviewed_at` stay put — overwriting them
        # would falsify a decision somebody else made at another time, and a
        # second approved row would add noise rather than audit. The repair is
        # appended instead, so the form's promise that the note reaches the
        # review record holds here too.
        submission.coach_notes = (
            (submission.coach_notes + "\n" if submission.coach_notes else "")
            + f"{note} (repaired a verified/approved split; "
            "the original approval record is unchanged)"
        ).strip()
        # A slot booked against this submission is just as obsolete here as on
        # the closable branch — the member ends up verified either way.
        _release_booked_screening_slots(submission, coach)
        submission.save(update_fields=["coach_notes", "system_actions"])
        return submission

    # `review_call_completed` left at its default for the same reason: no
    # screening call happens on this path, and claiming one corrupts both the
    # member's record and the coach-operations metrics.
    return ProfileSubmission.objects.create(
        profile=profile,
        coach=coach,
        status="approved",
        reviewed_at=now,
        coach_notes=note,
    )


def _release_booked_screening_slots(submission, coach):
    """The panel's release of a closed submission's future screening calls.

    Shared with LuxID verification — see
    `services.profile_verification.release_booked_screening_slots`. Does not
    save the submission: the caller batches `system_actions` into its own
    `update_fields`.
    """
    return release_booked_screening_slots(
        submission,
        now=timezone.now(),
        actor=f"coach:{coach.pk}",
        reason="verified_from_coach_panel",
        cancelled_reason="verified_by_coach",
    )


def _panel_verification_note(coach, reason):
    """The audit line written onto the submission for a panel verification."""
    coach_name = (
        f"{coach.user.first_name} {coach.user.last_name}".strip() or coach.user.username
    )
    note = f"Verified from the coach panel by {coach_name}"
    if reason:
        note = f"{note}: {reason}"
    return note


def _verified_profiles_by_user(user_ids):
    """Batch-fetch verified+active, photo-unmoderated profiles keyed by user_id.

    One query instead of one CrushProfile lookup per match score; the
    verified + is_active + not photo-moderated filter is the coach-facing
    eligibility rule and must stay identical everywhere match counterparts
    are displayed.
    """
    return {
        p.user_id: p
        for p in CrushProfile.objects.filter(
            user_id__in=user_ids,
            verification_status="verified",
            is_active=True,
        ).exclude(photo_review_status__in=_MODERATED_PHOTO_STATUSES)
    }


@coach_required
def coach_member_matches(request, user_id):
    """Show top matches for a member's profile (coach matchmaking view)."""
    from django.contrib.auth.models import User
    from .matching import get_matches_for_user, get_score_display

    member = get_object_or_404(User, id=user_id)

    try:
        profile = member.crushprofile
    except CrushProfile.DoesNotExist:
        messages.error(request, _("This member does not have a profile."))
        return redirect("crush_lu:coach_dashboard")

    if not profile.is_approved:
        messages.warning(request, _("This profile is not yet approved."))
        return redirect("crush_lu:coach_member_overview", user_id=user_id)

    # Trait matching is Crush Connect-only now — sought-qualities live on the
    # membership (not the profile), and that's what the scorer reads. Gate the
    # match list on the membership so coaches see the matches that actually exist.
    membership = getattr(member, "crush_connect_membership", None)
    has_traits = bool(membership and membership.sought_qualities.exists())
    matches = []

    # A moderated member is recommended to no one, so list no one for them.
    if has_traits and profile.photo_review_status not in _MODERATED_PHOTO_STATUSES:
        match_scores = get_matches_for_user(member)

        profiles_by_user = _verified_profiles_by_user(
            {
                ms.user_b_id if ms.user_a_id == member.pk else ms.user_a_id
                for ms in match_scores
            }
        )

        for ms in match_scores:
            other_user = ms.user_b if ms.user_a == member else ms.user_a
            other_profile = profiles_by_user.get(other_user.pk)
            if other_profile is None:
                continue

            score_display = get_score_display(ms.score_final)
            if score_display:
                matches.append(
                    {
                        "profile": other_profile,
                        "user": other_user,
                        "score": ms.score_final,
                        "score_percent": int(ms.score_final * 100),
                        "display": score_display,
                    }
                )

    paginator = Paginator(matches, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "coach": request.coach,
        "member": member,
        "profile": profile,
        "page_obj": page_obj,
        "matches": page_obj.object_list,
        "has_traits": has_traits,
    }
    return TemplateResponse(request, "crush_lu/coach_member_matches.html", context)


@coach_required
def coach_match_pairs(request):
    """Show the top match for each of this coach's assigned profiles."""
    from .matching import get_score_display, THRESHOLD_GOOD
    from .models import MatchScore

    coach = request.coach

    # Step 1: Find user IDs of profiles assigned to this coach
    my_user_ids = set(
        ProfileSubmission.objects.filter(coach=coach, status="approved")
        .values_list("profile__user_id", flat=True)
        .distinct()
    )

    if not my_user_ids:
        pairs = []
    else:
        # Step 2: Get good+ match scores where at least one side is this coach's profile
        match_scores = list(
            MatchScore.objects.filter(
                Q(user_a_id__in=my_user_ids) | Q(user_b_id__in=my_user_ids),
                score_final__gte=THRESHOLD_GOOD,
            )
            .select_related("user_a", "user_b")
            .order_by("-score_final")
        )

        # Step 3: Collect all user IDs involved
        all_user_ids = set()
        for ms in match_scores:
            all_user_ids.add(ms.user_a_id)
            all_user_ids.add(ms.user_b_id)

        # Step 4: Batch-fetch profiles (only approved+active)
        profiles_by_user = _verified_profiles_by_user(all_user_ids)

        # Step 5: Batch-fetch assigned coaches via latest approved submission
        coach_map = {}
        seen_profiles = set()
        for sub in (
            ProfileSubmission.objects.filter(
                profile__user_id__in=all_user_ids,
                status="approved",
            )
            .select_related("coach__user", "profile")
            .order_by("-reviewed_at")
        ):
            uid = sub.profile.user_id
            if uid not in seen_profiles:
                seen_profiles.add(uid)
                coach_map[uid] = sub.coach

        # Step 6: Build pairs — one per coach's profile (their top match only)
        # Since match_scores is sorted by score desc, the first valid pair
        # for each of the coach's profiles is their best match.
        seen_my_profiles = set()
        pairs = []
        for ms in match_scores:
            profile_a = profiles_by_user.get(ms.user_a_id)
            profile_b = profiles_by_user.get(ms.user_b_id)
            if not profile_a or not profile_b:
                continue

            score_display = get_score_display(ms.score_final)
            if not score_display:
                continue

            # Determine which side is the coach's profile
            # A pair may have both sides as coach's profiles
            my_uid = None
            if ms.user_a_id in my_user_ids and ms.user_a_id not in seen_my_profiles:
                my_uid = ms.user_a_id
            elif ms.user_b_id in my_user_ids and ms.user_b_id not in seen_my_profiles:
                my_uid = ms.user_b_id

            if my_uid is None:
                continue

            seen_my_profiles.add(my_uid)

            # Always put the coach's profile on the left (profile_a)
            if my_uid == ms.user_a_id:
                pa, pb = profile_a, profile_b
                ca, cb = coach_map.get(ms.user_a_id), coach_map.get(ms.user_b_id)
            else:
                pa, pb = profile_b, profile_a
                ca, cb = coach_map.get(ms.user_b_id), coach_map.get(ms.user_a_id)

            pairs.append(
                {
                    "profile_a": pa,
                    "profile_b": pb,
                    "coach_a": ca,
                    "coach_b": cb,
                    "score": ms.score_final,
                    "score_percent": int(ms.score_final * 100),
                    "score_qualities": int(ms.score_qualities * 100),
                    "score_zodiac_west": int(ms.score_zodiac_west * 100),
                    "score_zodiac_cn": int(ms.score_zodiac_cn * 100),
                    "score_language": int(ms.score_language * 100),
                    "score_age_fit": int(ms.score_age_fit * 100),
                    "display": score_display,
                }
            )

    paginator = Paginator(pairs, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "coach": coach,
        "page_obj": page_obj,
        "pairs": page_obj.object_list,
        "total_pairs": len(pairs),
    }
    return TemplateResponse(request, "crush_lu/coach_match_pairs.html", context)


@coach_required
@require_http_methods(["POST"])
def coach_reassign_submission(request, submission_id):
    """Claim or reassign an open profile review.

    Both actions follow the call-queue claim rules
    (``services.verification_claim``): this view used to write
    ``submission.coach`` directly, which let any coach take a member another
    coach was working on, a Premium member who chose someone else, or their
    own profile, and rewrote the coach on reviews that were already closed.
    """
    from .services.verification_claim import (
        ClaimError,
        hand_over_review,
        take_review,
    )

    # Not locked here: the services lock the profile first and the
    # submission second, the order every verification path uses.
    submission = get_object_or_404(
        ProfileSubmission.objects.select_related("profile__user", "coach"),
        id=submission_id,
    )
    overview = redirect(
        "crush_lu:coach_member_overview", user_id=submission.profile.user_id
    )
    if has_active_call_invite(submission):
        messages.error(
            request, _("Cancel the current call invitation before changing coaches.")
        )
        return overview

    action = request.POST.get("action")

    if action == "claim":
        old_coach = submission.coach
        try:
            take_review(request.coach, submission)
        except ClaimError as exc:
            messages.error(request, exc.message)
            return overview
        logger.info(
            f"Coach {request.coach} claimed submission #{submission.id} "
            f"(was: {old_coach})"
        )
        messages.success(
            request,
            _("You have claimed this profile review."),
        )
    elif action == "reassign":
        # Reassign to a specific coach
        target_coach_id = request.POST.get("target_coach_id")
        if not target_coach_id:
            messages.error(request, _("Please select a coach."))
            return overview
        target_coach = get_object_or_404(CrushCoach, id=target_coach_id, is_active=True)
        old_coach = submission.coach
        try:
            hand_over_review(
                request.coach,
                submission,
                target_coach,
                override=request.user.is_superuser,
            )
        except ClaimError as exc:
            messages.error(request, exc.message)
            return overview
        logger.info(
            f"Coach {request.coach} reassigned submission #{submission.id} "
            f"from {old_coach} to {target_coach}"
        )
        messages.success(
            request,
            _("Profile review reassigned to %(coach)s.")
            % {"coach": target_coach.user.get_full_name()},
        )
    else:
        messages.error(request, _("Invalid action."))

    return overview


@coach_required
def coach_view_user_progress(request, progress_id):
    """View a specific user's journey progress and answers - Enhanced Report View"""
    coach = request.coach

    from .models import (
        JourneyProgress,
        ChallengeAttempt,
        JourneyChapter,
        JourneyChallenge,
    )
    from collections import defaultdict

    progress = get_object_or_404(
        JourneyProgress.objects.select_related("user", "journey"), id=progress_id
    )

    # Get all chapters for this journey with their challenges
    chapters = (
        JourneyChapter.objects.filter(journey=progress.journey)
        .prefetch_related("challenges")
        .order_by("chapter_number")
    )

    # Get all challenge attempts for this journey
    all_attempts = (
        ChallengeAttempt.objects.filter(chapter_progress__journey_progress=progress)
        .select_related("challenge", "challenge__chapter", "chapter_progress__chapter")
        .order_by("attempted_at")
    )

    # Build a structured report: for each challenge, get the FINAL successful attempt
    # or the last attempt if none were successful
    challenge_results = {}  # challenge_id -> best attempt
    challenge_attempt_counts = defaultdict(int)  # challenge_id -> total attempts

    for attempt in all_attempts:
        challenge_id = attempt.challenge_id
        challenge_attempt_counts[challenge_id] += 1

        # Keep the attempt if:
        # 1. No attempt recorded yet for this challenge
        # 2. This attempt is correct (overrides incorrect)
        # 3. This attempt earned more points
        if challenge_id not in challenge_results:
            challenge_results[challenge_id] = attempt
        elif attempt.is_correct and not challenge_results[challenge_id].is_correct:
            challenge_results[challenge_id] = attempt
        elif attempt.points_earned > challenge_results[challenge_id].points_earned:
            challenge_results[challenge_id] = attempt

    # Build chapter data with challenges and results
    chapter_data = []
    total_challenges = 0
    completed_challenges = 0
    questionnaire_responses = []

    for chapter in chapters:
        chapter_info = {
            "chapter": chapter,
            "challenges": [],
            "chapter_points": 0,
            "is_completed": False,
        }

        # Check if chapter is completed
        chapter_progress = progress.chapter_completions.filter(chapter=chapter).first()
        if chapter_progress:
            chapter_info["is_completed"] = chapter_progress.is_completed
            chapter_info["chapter_points"] = chapter_progress.points_earned

        for challenge in chapter.challenges.all():
            total_challenges += 1
            result = challenge_results.get(challenge.id)
            attempt_count = challenge_attempt_counts.get(challenge.id, 0)

            # Determine if this is a questionnaire challenge (no correct answer)
            is_questionnaire = (
                not challenge.correct_answer
                or challenge.challenge_type in ["open_text", "would_you_rather"]
            )

            # Parse the user's answer for multiple choice to show the full option text
            display_answer = None
            if result:
                completed_challenges += 1
                display_answer = result.user_answer

                # For multiple choice, map the letter to the full option
                if challenge.challenge_type == "multiple_choice" and challenge.options:
                    answer_key = result.user_answer.strip().upper()
                    if answer_key in challenge.options:
                        display_answer = (
                            f"{answer_key}: {challenge.options[answer_key]}"
                        )

                # For timeline sorting, show as readable list
                if challenge.challenge_type == "timeline_sort" and challenge.options:
                    try:
                        order = result.user_answer.split(",")
                        items = challenge.options.get("items") or challenge.options.get(
                            "events", []
                        )
                        if items:
                            display_answer = [
                                items[int(i)]
                                for i in order
                                if i.strip().isdigit() and int(i) < len(items)
                            ]
                    except (ValueError, IndexError):
                        pass

                # Collect questionnaire responses for insights section
                if is_questionnaire and result.user_answer:
                    questionnaire_responses.append(
                        {
                            "chapter": chapter,
                            "challenge": challenge,
                            "answer": result.user_answer,
                            "display_answer": display_answer,
                        }
                    )

            challenge_info = {
                "challenge": challenge,
                "result": result,
                "attempt_count": attempt_count,
                "is_questionnaire": is_questionnaire,
                "display_answer": display_answer,
                "options": challenge.options,
            }
            chapter_info["challenges"].append(challenge_info)

        chapter_data.append(chapter_info)

    # Calculate journey statistics
    journey_duration = None
    if progress.started_at and progress.final_response_at:
        journey_duration = progress.final_response_at - progress.started_at

    stats = {
        "total_challenges": total_challenges,
        "completed_challenges": completed_challenges,
        "total_attempts": sum(challenge_attempt_counts.values()),
        "avg_attempts_per_challenge": round(
            sum(challenge_attempt_counts.values()) / max(completed_challenges, 1), 1
        ),
        "journey_duration": journey_duration,
        "hardest_challenge": (
            max(challenge_attempt_counts.items(), key=lambda x: x[1])
            if challenge_attempt_counts
            else None
        ),
    }

    # Find the hardest challenge details
    if stats["hardest_challenge"]:
        hardest_id = stats["hardest_challenge"][0]
        hardest_challenge = JourneyChallenge.objects.filter(id=hardest_id).first()
        stats["hardest_challenge_obj"] = hardest_challenge
        stats["hardest_challenge_attempts"] = stats["hardest_challenge"][1]

    context = {
        "coach": coach,
        "progress": progress,
        "chapter_data": chapter_data,
        "stats": stats,
        "questionnaire_responses": questionnaire_responses,
        "all_attempts": all_attempts,  # Keep for backward compatibility
    }
    return TemplateResponse(request, "crush_lu/coach_view_user_progress.html", context)


@coach_required
def coach_verification_history(request):
    """Browse all past profile verifications with filters"""
    coach = request.coach

    submissions = (
        ProfileSubmission.objects.filter(
            coach=coach,
            status__in=["approved", "rejected", "revision", "recontact_coach"],
        )
        .select_related("profile__user")
        .order_by("-reviewed_at")
    )

    # Filter by status
    status_filter = request.GET.get("status", "all")
    if status_filter in ("approved", "rejected", "revision", "recontact_coach"):
        submissions = submissions.filter(status=status_filter)

    # Filter by gender
    gender_filter = request.GET.get("gender", "all")
    if gender_filter == "F":
        submissions = submissions.filter(profile__gender="F")
    elif gender_filter == "M":
        submissions = submissions.filter(profile__gender="M")
    elif gender_filter == "other":
        submissions = submissions.filter(profile__gender__in=["NB", "O", "P", ""])

    # Filter by date range
    date_from = request.GET.get("date_from", "")
    date_to = request.GET.get("date_to", "")
    if date_from:
        try:
            from datetime import datetime

            dt = datetime.strptime(date_from, "%Y-%m-%d")
            submissions = submissions.filter(reviewed_at__date__gte=dt.date())
        except ValueError:
            pass
    if date_to:
        try:
            from datetime import datetime

            dt = datetime.strptime(date_to, "%Y-%m-%d")
            submissions = submissions.filter(reviewed_at__date__lte=dt.date())
        except ValueError:
            pass

    paginator = Paginator(submissions, 20)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    context = {
        "coach": coach,
        "page_obj": page_obj,
        "status_filter": status_filter,
        "gender_filter": gender_filter,
        "date_from": date_from,
        "date_to": date_to,
        "total_count": paginator.count,
    }
    return TemplateResponse(
        request, "crush_lu/coach_verification_history.html", context
    )


# ============================================================================
# COACH CONNECTION MANAGEMENT - Review and approve post-event connections
# ============================================================================


def _profile_display_name(user):
    profile = getattr(user, "crushprofile", None)
    if profile and getattr(profile, "display_name", None):
        return profile.display_name
    return user.first_name or user.username


def _stale_owner_recoverable(conn):
    """Whether a *deactivated* routed coach should count as unassigned.

    Normally they do: ``coach_required`` locks a deactivated coach out of every
    coach view, so keeping the row theirs would strand it — unworkable,
    invisible, and silently missing its 48h SLA. Letting another coach see and
    claim it is the recovery path.

    But recovery only makes sense while there is work left to recover. On a
    closed crush lead (`shared`, `declined`) there is none, so the fallthrough
    stops being recovery and becomes pure disclosure — of the pair on the
    detail page, and of `requester_note` once a claim flips
    `show_requester_note`. A cancelled crush stays private.

    Legacy rows keep unconditional recovery: they carry no coach-private note.

    Keyed on ``CLOSED_LEAD_STATUSES``, not on the complement of
    ``OPEN_LEAD_STATUSES``: ``accepted`` is in neither list, and treating it as
    closed would make a live lead unclaimable and 404 to everyone.
    """
    return (
        conn.flow != EventConnection.FLOW_CRUSH
        or conn.status not in EventConnection.CLOSED_LEAD_STATUSES
    )


def _consent_answer(request):
    """Parse a coach-recorded yes/no consent answer, or ``None`` if malformed.

    Both consent actions used ``POST.get("consent") == "yes"``, which reads a
    missing or unexpected value as a *refusal* — and both refusal paths are
    terminal: they close the lead, and the crusher is never told. A truncated
    form or a client regression could therefore cancel a live introduction
    nobody declined. One helper so the two branches cannot drift apart, which
    is exactly how the recipient-side branch was missed the first time.
    """
    raw = (request.POST.get("consent") or "").strip().lower()
    if raw not in ("yes", "no"):
        return None
    return raw == "yes"


def _claim_blocked(conn):
    """Whether ``claim`` must be refused on ``conn``.

    An active routed coach owns the row outright. Otherwise — no routed coach
    at all, or one since deactivated — the row is claimable only while it is
    still recoverable (see ``_stale_owner_recoverable``).

    Those two cases deliberately share a branch. An unrouted lead is not
    automatically fair game: the blocking service can flip a pool lead to
    ``declined`` before any coach claims it, and claiming a cancelled crush
    does nothing but flip ``show_requester_note`` for the claimer.
    """
    routed = conn.assigned_coach
    if routed is not None and routed.is_active:
        return True
    return not _stale_owner_recoverable(conn)


def _compute_connection_next_action(conn, current_coach):
    """Plain-language summary of who needs to act next on a connection.

    Returns a dict consumed by coach_connections.html so the row can show
    "Waiting on Sarah to consent" instead of just "Approved" — much faster
    triage for a coach scanning the inbox.
    """
    requester_name = _profile_display_name(conn.requester)
    recipient_name = _profile_display_name(conn.recipient)

    if conn.status == "shared":
        return {
            "kind": "done",
            "who_label": "",
            "what_label": _("Introduction made"),
            "is_for_coach": False,
            "icon": "check",
        }

    if conn.status == "declined":
        return {
            "kind": "declined",
            "who_label": "",
            "what_label": _("Declined"),
            "is_for_coach": False,
            "icon": "x",
        }

    if conn.status == "pending":
        # Awaiting the recipient's response (accept/decline). When mutual,
        # the reverse row exists in 'pending' too and the system will flip
        # both to 'accepted' — but from the recipient's perspective on this
        # row, they still owe a response.
        return {
            "kind": "wait_recipient",
            "who_label": recipient_name,
            "what_label": _("Respond to the request"),
            "is_for_coach": False,
            "icon": "user",
        }

    if conn.status == "accepted":
        if conn.assigned_coach is None:
            return {
                "kind": "coach_claim",
                "who_label": _("Any coach"),
                "what_label": _("Claim & start review"),
                "is_for_coach": True,
                "icon": "hand",
            }
        is_for_me = (
            current_coach is not None and conn.assigned_coach_id == current_coach.id
        )
        coach_label = (
            _("You")
            if is_for_me
            else (
                conn.assigned_coach.user.first_name or conn.assigned_coach.user.username
            )
        )
        return {
            "kind": "coach_review",
            "who_label": coach_label,
            "what_label": _("Start the review"),
            "is_for_coach": is_for_me,
            "icon": "review",
        }

    if conn.status == "coach_reviewing":
        is_for_me = (
            current_coach is not None and conn.assigned_coach_id == current_coach.id
        )
        coach_label = _("You")
        if not is_for_me and conn.assigned_coach:
            coach_label = (
                conn.assigned_coach.user.first_name or conn.assigned_coach.user.username
            )
        if not (conn.coach_introduction or "").strip():
            return {
                "kind": "coach_write_intro",
                "who_label": coach_label,
                "what_label": _("Write the introduction"),
                "is_for_coach": is_for_me,
                "icon": "pencil",
            }
        return {
            "kind": "coach_approve",
            "who_label": coach_label,
            "what_label": _("Approve to share contacts"),
            "is_for_coach": is_for_me,
            "icon": "check",
        }

    if conn.status == "coach_approved":
        missing = []
        if not conn.requester_consents_to_share:
            missing.append(requester_name)
        if not conn.recipient_consents_to_share:
            missing.append(recipient_name)
        if missing:
            return {
                "kind": "await_consent",
                "who_label": " & ".join(missing),
                "what_label": _("Consent to share contact info"),
                "is_for_coach": False,
                "icon": "user",
            }
        return {
            "kind": "ready_to_share",
            "who_label": _("System"),
            "what_label": _("Both consented — ready to share"),
            "is_for_coach": False,
            "icon": "check",
        }

    return {
        "kind": "unknown",
        "who_label": "",
        "what_label": "",
        "is_for_coach": False,
        "icon": "info",
    }


# Stage progress: returns a list of (label, completed) tuples for the dot bar.
_CONNECTION_STAGES = [
    ("requested", "pending"),  # always reached
    ("accepted", "accepted"),
    ("reviewed", "coach_reviewing"),
    ("approved", "coach_approved"),
    ("shared", "shared"),
]
_STAGE_RANK = {
    "pending": 0,
    "accepted": 1,
    "coach_reviewing": 2,
    "coach_approved": 3,
    "shared": 4,
    "declined": -1,
}


def _compute_connection_stages(conn):
    """Five-step progress dots for the row (requested → shared)."""
    rank = _STAGE_RANK.get(conn.status, -1)
    intro_done = bool((conn.coach_introduction or "").strip())
    return [
        {"label": _("Requested"), "done": rank >= 0},
        {"label": _("Accepted"), "done": rank >= 1},
        {"label": _("Reviewed"), "done": rank >= 2 and intro_done},
        {"label": _("Approved"), "done": rank >= 3},
        {"label": _("Shared"), "done": rank >= 4},
    ]


def _onboarding_coaches(user_ids):
    """Map user id -> coach who approved their most recent ProfileSubmission."""
    by_user = {}
    if not user_ids:
        return by_user
    approved_subs = (
        ProfileSubmission.objects.filter(
            profile__user_id__in=user_ids, status="approved"
        )
        .select_related("coach__user", "profile")
        .order_by("-reviewed_at", "-id")
    )
    for sub in approved_subs:
        by_user.setdefault(sub.profile.user_id, sub.coach)
    return by_user


@coach_required
def coach_matches(request):
    """Read-only overview of the matches between members (2026-11-21).

    Every active coach sees every match: post-event swipe matches plus the
    older connections whose introduction was completed. Only the pair, the
    event, when they matched and how the conversation is going are shown,
    never the messages or private notes. Blocked pairs and encounter
    removals are left out (see ``services.coach_matches``).
    """
    from .services import coach_matches as svc
    from .services.event_swipes import event_swipe_stats

    coach = request.coach

    event = None
    event_id = request.GET.get("event", "")
    if event_id.isdigit():
        event = MeetupEvent.objects.filter(pk=int(event_id)).first()
    if event is None:
        event_id = ""

    query = request.GET.get("q", "").strip()[:60]
    chat_filter = request.GET.get("chat", svc.CHAT_ALL)
    if chat_filter not in svc.CHAT_FILTERS:
        chat_filter = svc.CHAT_ALL

    rows = svc.visible_matches(event=event, query=query)
    counters = svc.match_counters(rows)
    rows = svc.filter_by_chat(rows, chat_filter)

    paginator = Paginator(rows, 25)
    page_obj = paginator.get_page(request.GET.get("page"))

    user_ids = set()
    for conn in page_obj.object_list:
        user_ids.update((conn.requester_id, conn.recipient_id))
    onboarding = _onboarding_coaches(user_ids)
    for conn in page_obj.object_list:
        conn.requester_display_name = _profile_display_name(conn.requester)
        conn.recipient_display_name = _profile_display_name(conn.recipient)
        conn.requester_onboarding_coach = onboarding.get(conn.requester_id)
        conn.recipient_onboarding_coach = onboarding.get(conn.recipient_id)

    events_with_matches = MeetupEvent.objects.filter(
        id__in=EventConnection.objects.filter(status="shared").values("event_id")
    ).order_by("-date_time")[:50]

    context = {
        "coach": coach,
        "page_obj": page_obj,
        "counters": counters,
        "chat_filter": chat_filter,
        "query": query,
        "event": event,
        "event_id": event_id,
        "event_stats": event_swipe_stats(event) if event else None,
        "events_with_matches": events_with_matches,
    }
    return TemplateResponse(request, "crush_lu/coach_matches.html", context)


@coach_required
def coach_event_matches(request):
    """Old URL of the swipe matches list: now part of ``coach_matches``."""
    url = reverse("crush_lu:coach_matches")
    event_id = request.GET.get("event", "")
    if event_id.isdigit():
        url += f"?event={event_id}"
    return redirect(url)


@coach_required
def coach_connections(request):
    """Old coach connection queue: now redirects to ``coach_matches``.

    Post-event swiping replaced the coach-led "My Crush!" leads, nothing
    creates queue entries any more and the last open leads were closed on
    2026-11-21. Single connections stay reachable through
    ``coach_connection_review`` so their history remains readable.
    """
    url = reverse("crush_lu:coach_matches")
    event_id = request.GET.get("event", "")
    if event_id.isdigit():
        url += f"?event={event_id}"
    return redirect(url)


@coach_required
@require_http_methods(["GET", "POST"])
def coach_connection_review(request, connection_id):
    """Coach review of an individual connection - write introduction and approve."""
    coach = request.coach

    connection = get_object_or_404(
        EventConnection.objects.select_related(
            "requester__crushprofile",
            "recipient__crushprofile",
            "event",
            "assigned_coach__user",
        ),
        id=connection_id,
    )

    # Swipe matches are the members' own private chat: coaches see them only
    # read-only on coach_event_matches, never through this action page.
    if connection.flow == EventConnection.FLOW_SWIPE:
        raise Http404

    # Crush leads authorize on GET as well as POST: the ownership check below
    # only blocks writes, so without this any coach — including the
    # recipient's own co-coach, whose whole task is built to withhold the
    # crusher's identity — could open this page and read the coach-only
    # `requester_note`. Same 404 as a non-existent id: the response must not
    # confirm the lead exists.
    # A deactivated routed coach counts as unassigned only while the lead is
    # still recoverable. On a `declined` lead there is nothing to recover, so
    # without that qualifier the guard falls through and hands any active coach
    # the full detail page — both identities, photos, ages, and consent state —
    # for a crush that was cancelled. `_stale_owner_recoverable` is the same
    # rule `claim` enforces; the two must not disagree, or the page that
    # refuses the claim still renders what the claim was after.
    # An *unrouted* lead is covered by the same rule, not by a null check: the
    # blocking service can flip a pool lead to `declined` before any coach
    # claims it, and with no owner to compare against it would otherwise be
    # open to everyone. The routed coach themselves is never shut out.
    routed_coach = connection.assigned_coach
    is_routed_here = routed_coach is not None and routed_coach.id == coach.id
    routed_elsewhere = not is_routed_here and (
        (routed_coach is not None and routed_coach.is_active)
        or not _stale_owner_recoverable(connection)
    )
    if (
        connection.flow == EventConnection.FLOW_CRUSH
        and connection.status != "shared"
        and routed_elsewhere
    ):
        raise Http404

    # Get messages for this connection
    connection_messages = connection.messages.select_related("sender").order_by(
        "sent_at"
    )

    # Check for the reverse connection (mutual)
    reverse_connection = EventConnection.objects.filter(
        requester=connection.recipient,
        recipient=connection.requester,
        event=connection.event,
    ).first()

    # Reciprocal "My Crush!" declarations are two independent leads, each
    # routed on its own requester (§5) — so they can belong to different
    # coaches. Writing through to the reverse row here would hijack the other
    # coach's lead and promote it to a consent-open status before that coach
    # had made their own call. Mutual pairs are *flagged* to both coaches
    # (see `is_mutual_crush` below), never merged. A crush row on either side
    # is enough to break the coupling.
    couple_reverse = (
        reverse_connection is not None
        and connection.flow != EventConnection.FLOW_CRUSH
        and reverse_connection.flow != EventConnection.FLOW_CRUSH
    )

    if request.method == "POST":
        # Defaulted, not left as None: the crush branch below dispatches on
        # `action.startswith("crush_")`, which raises AttributeError on a POST
        # with no `action` field — turning a harmless malformed submission
        # into a 500. Every other branch compares by equality, so "" simply
        # falls through to the no-op tail.
        action = request.POST.get("action") or ""

        # Ownership check: only the assigned coach (or unassigned) can act.
        #
        # `crush_start_review` joins `claim` in the exemption, and for the same
        # reason: it is the *other* way to adopt a lead nobody is working. The
        # inner guard it hits instead applies `_claim_blocked`, which is
        # stricter than this one — it still refuses an actively-owned lead, and
        # refuses a closed one even when the owner is deactivated.
        #
        # Without the exemption a lead whose routed coach was deactivated is a
        # dead end: `_stale_owner_recoverable` lets any coach *open* it, the
        # pool section now puts it in every coach's inbox linking here, and
        # then this check — which only asks whether an owner exists, not
        # whether they are active — refuses the claim. Surfacing work nobody is
        # permitted to take is worse than not surfacing it.
        if action not in ("claim", "crush_start_review"):
            if connection.assigned_coach and connection.assigned_coach != coach:
                messages.error(
                    request, _("This connection is assigned to another coach.")
                )
                return redirect("crush_lu:coach_connections")

        if action == "start_review":
            # Coach starts reviewing - transition from accepted to coach_reviewing
            if connection.status == "accepted":
                with transaction.atomic():
                    connection.status = "coach_reviewing"
                    connection.assigned_coach = coach
                    connection.save(update_fields=["status", "assigned_coach"])
                    if couple_reverse and reverse_connection.status == "accepted":
                        reverse_connection.status = "coach_reviewing"
                        reverse_connection.assigned_coach = coach
                        reverse_connection.save(
                            update_fields=["status", "assigned_coach"]
                        )
                messages.success(request, _("Connection is now under your review."))

        elif action == "save_notes":
            # Save coach notes and introduction without changing status
            connection.coach_notes = request.POST.get("coach_notes", "").strip()
            connection.coach_introduction = request.POST.get(
                "coach_introduction", ""
            ).strip()
            connection.assigned_coach = coach
            connection.save(
                update_fields=["coach_notes", "coach_introduction", "assigned_coach"]
            )
            messages.success(request, _("Notes saved."))

        elif action == "approve":
            # A declined crush lead is over: the co-coach recorded the
            # recipient's refusal, the requester refused on the call, or a
            # member blocked the pair. A shared one is over too: the
            # introduction already happened, and flipping it back to
            # `coach_approved` would hide the contacts and conversation from
            # the members again while `shared_at` stays populated — lifecycle
            # and KPI state contradicting each other. This handler sets
            # `coach_approved` unconditionally, so without the guard a routed
            # coach holding a page from before the decline or the share can
            # reopen a finished lead.
            # Deliberately narrow: only the terminal states are rejected.
            # `accepted` is not a closed state, and legacy rows keep their
            # old behaviour.
            if connection.flow == EventConnection.FLOW_CRUSH and connection.status in (
                "declined",
                "shared",
            ):
                messages.info(request, _("This lead is closed."))
                return redirect(
                    "crush_lu:coach_connection_review", connection_id=connection.id
                )

            # Approve the connection - move to coach_approved
            with transaction.atomic():
                # Re-read under the lock: the decline or share this guard
                # defends against can land between the check above and the
                # write.
                if connection.flow == EventConnection.FLOW_CRUSH:
                    locked = (
                        EventConnection.objects.select_for_update()
                        .only("id", "status")
                        .get(pk=connection.pk)
                    )
                    if locked.status in ("declined", "shared"):
                        messages.info(request, _("This lead is closed."))
                        return redirect(
                            "crush_lu:coach_connection_review",
                            connection_id=connection.id,
                        )
                connection.coach_notes = request.POST.get("coach_notes", "").strip()
                connection.coach_introduction = request.POST.get(
                    "coach_introduction", ""
                ).strip()
                connection.status = "coach_approved"
                connection.assigned_coach = coach
                connection.coach_approved_at = timezone.now()
                connection.save(
                    update_fields=[
                        "coach_notes",
                        "coach_introduction",
                        "status",
                        "assigned_coach",
                        "coach_approved_at",
                    ]
                )

                # Also approve the reverse connection if it exists
                if couple_reverse and reverse_connection.status in [
                    "accepted",
                    "coach_reviewing",
                ]:
                    reverse_connection.status = "coach_approved"
                    reverse_connection.assigned_coach = coach
                    reverse_connection.coach_approved_at = timezone.now()
                    reverse_connection.coach_notes = connection.coach_notes
                    reverse_connection.coach_introduction = (
                        connection.coach_introduction
                    )
                    reverse_connection.save(
                        update_fields=[
                            "status",
                            "assigned_coach",
                            "coach_approved_at",
                            "coach_notes",
                            "coach_introduction",
                        ]
                    )

            messages.success(
                request,
                _(
                    "Connection approved! Both users can now consent to share contact info."
                ),
            )
            return redirect("crush_lu:coach_connections")

        elif action == "claim":
            # Claim is deliberately exempt from the ownership check above, so
            # without this guard it is an ownership takeover: any coach could
            # POST `claim` on an already-routed row. For a crush lead that is
            # also a privacy hole — a `shared` lead is openable by any coach,
            # and claiming it flips `show_requester_note`, handing over the
            # note the routed coach was promised sole sight of.
            # An inactive routed coach still counts as unassigned — that is
            # exactly the stale-lead recovery path this view offers. But only
            # while the lead is still *open*: on a `shared` or `declined` crush
            # lead there is no recovery work left, so the fallthrough would be
            # pure disclosure — the claim flips `show_requester_note` and hands
            # the note over on a completed or cancelled lead. Legacy rows keep
            # the unconditional stale-owner recovery they have always had.
            if _claim_blocked(connection):
                messages.error(
                    request, _("This connection is assigned to another coach.")
                )
                return redirect("crush_lu:coach_connections")

            # Claim unassigned connection
            with transaction.atomic():
                # Lock and re-read before writing: two coaches can pass the
                # guard above against the same stale instance, and without
                # the re-check both claims report success while the last save
                # silently replaces the first coach — both then begin the
                # promised outreach on a lead only one of them owns.
                # `status` and `flow` are re-read too: the routed coach can
                # close the lead in the same window, which would otherwise
                # turn a legitimate stale-owner claim into that same
                # disclosure on a just-closed lead.
                # `recipient_coach` and `system_actions` are loaded here, not
                # deferred: both are *read* below, and reading them off the
                # instance loaded at request entry would be a stale read of a
                # row another coach may have written since.
                locked = (
                    EventConnection.objects.select_for_update()
                    .only(
                        "id",
                        "assigned_coach",
                        "status",
                        "flow",
                        "recipient_coach",
                        "system_actions",
                    )
                    .get(pk=connection.pk)
                )
                if _claim_blocked(locked):
                    messages.error(
                        request, _("This connection is assigned to another coach.")
                    )
                    return redirect("crush_lu:coach_connections")
                locked.assigned_coach = coach
                claim_fields = ["assigned_coach"]
                # Same reconciliation as `crush_start_review`: claiming a lead
                # you are already the co-coach of would put you on both halves.
                # Reachable here too — this is the other door into the same
                # room, and the pool section feeds both.
                #
                # Written through the *locked* row. `log_system_action` is a
                # read-modify-write of a JSON column: appending to the entry
                # list on a pre-transaction instance would silently drop any
                # entry the co-coach's surface committed in between. Assigning
                # a scalar from a stale instance was harmless, which is why
                # this block did not need the locked row until an audit append
                # was added to it.
                if locked.recipient_coach_id == coach.id:
                    locked.recipient_coach = None
                    locked.log_system_action(
                        "crush_recipient_coach_cleared_on_claim",
                        actor=coach.user.username,
                        reason="claimer was also the recipient coach",
                    )
                    claim_fields += ["recipient_coach", "system_actions"]
                locked.save(update_fields=claim_fields)
                # Keep the in-request instance consistent with what was just
                # written — later code and the redirect target read from it.
                connection.assigned_coach = coach
                if "recipient_coach" in claim_fields:
                    connection.recipient_coach = None
                    connection.system_actions = locked.system_actions
                if couple_reverse:
                    reverse_connection.assigned_coach = coach
                    reverse_connection.save(update_fields=["assigned_coach"])
            messages.success(request, _("Connection claimed."))

        # --- "My Crush!" lead workspace (spec §7) -------------------------
        # A crush lead has no recipient-acceptance step, so it never reaches
        # `accepted` and the legacy start/approve controls above never apply.
        # These are also the only writers of the call-tracking fields the
        # queue and the 24h reminder key off — without them a worked lead
        # stays "untouched" forever, keeps getting reminded, and never leaves
        # `open_crush_leads()`.
        elif action.startswith("crush_"):
            if connection.flow != EventConnection.FLOW_CRUSH:
                messages.error(request, _("Not a My Crush! lead."))
                return redirect(
                    "crush_lu:coach_connection_review", connection_id=connection.id
                )

            # An unrouted pool lead passes the ownership check above, because
            # that only rejects a row assigned to *someone else*. Opening and
            # claiming one is deliberate (it is how a lead gets triaged), but
            # every other write needs an owner: otherwise any active coach can
            # mark an unowned lead's call completed — dropping it out of
            # `open_crush_leads()` while it still belongs to nobody — or move
            # its consent and audit state without taking responsibility for it.
            if action != "crush_start_review" and connection.assigned_coach is None:
                messages.error(request, _("Claim this lead before working it."))
                return redirect(
                    "crush_lu:coach_connection_review", connection_id=connection.id
                )

            actor = f"coach:{coach.user.username}"
            now = timezone.now()

            # Every branch below appends to `system_actions` and saves the
            # whole JSON field. Reading it from the instance loaded at request
            # entry would overwrite an entry the co-coach's surface committed
            # in between — the business fields survive, the append-only trail
            # does not. Lock and re-read once here and dispatch inside the
            # lock, the same way both co-coach branches do.
            with transaction.atomic():
                connection = (
                    EventConnection.objects.select_for_update(of=("self",))
                    .select_related(
                        "requester",
                        "recipient",
                        "event",
                        "assigned_coach",
                        "recipient_coach",
                    )
                    .get(pk=connection.pk)
                )

                # A lead the co-coach declined, or a member blocked, is over.
                # Without this a stale workspace page could log a call or move
                # the consent state of a cancelled pair.
                if connection.status not in EventConnection.OPEN_LEAD_STATUSES:
                    messages.info(request, _("This lead is closed."))
                    return redirect(
                        "crush_lu:coach_connection_review",
                        connection_id=connection.id,
                    )

                # The unassigned check above ran on the instance read at request
                # entry, and `crush_start_review` is exempt from it precisely so
                # it can adopt a pool lead. Another coach can claim that lead in
                # the window before this request wins the row lock, so without a
                # re-check the start-review would quietly reassign it — leaving
                # both coaches told they own it and both beginning the promised
                # outreach. The locked row is the only trustworthy owner.
                #
                # Uses the same rule as the `claim` action rather than a bare
                # null check. A lead whose routed coach was *deactivated* has a
                # non-null owner but is stranded, and the pool section now puts
                # exactly those leads in every coach's inbox — linking here. A
                # null-owner check would surface them and then refuse the
                # claim, which is a dead end rather than a recovery path.
                # `_claim_blocked` already encodes when that fallthrough is
                # legitimate (open leads only; a closed one is pure
                # disclosure), and the status guard above has already returned
                # for closed leads anyway.
                if connection.assigned_coach_id != coach.id and _claim_blocked(
                    connection
                ):
                    messages.error(
                        request, _("This connection is assigned to another coach.")
                    )
                    return redirect(
                        "crush_lu:coach_connection_review",
                        connection_id=connection.id,
                    )

                if action == "crush_start_review":
                    # `pending` is the normal starting state here — waiting for
                    # `accepted` would wait forever.
                    if connection.status == "pending":
                        connection.status = "coach_reviewing"
                        connection.assigned_coach = coach
                        fields = ["status", "assigned_coach", "system_actions"]
                        # Claiming a lead you are already the co-coach of would
                        # otherwise put you on both halves. Reachable since the
                        # pool section shipped: a Phase D lead routed to A with
                        # `recipient_coach = B` returns to the pool when A is
                        # deactivated, and B sees it there like everyone else.
                        #
                        # One person on both halves is the state
                        # `assign_recipient_coach()` refuses to create — it
                        # produces an owned call *and* a co-coach outreach task
                        # addressed to the same person, while
                        # `has_active_recipient_coach` disables the routed
                        # workspace's own recipient-answer controls in favour of
                        # that task. Clearing the co-coach side restores the
                        # supported "one coach covers both halves"
                        # configuration; the audit entry records that it was the
                        # claim that did it, not a lost write.
                        if connection.recipient_coach_id == coach.id:
                            connection.recipient_coach = None
                            connection.log_system_action(
                                "crush_recipient_coach_cleared_on_claim",
                                actor=actor,
                                reason="claimer was also the recipient coach",
                            )
                            fields.append("recipient_coach")
                        connection.log_system_action("crush_start_review", actor=actor)
                        connection.save(update_fields=fields)
                        messages.success(request, _("Lead is now under your review."))
                    else:
                        messages.info(request, _("This lead is already under review."))

                elif action == "crush_schedule_call":
                    raw = request.POST.get("scheduled_at", "").strip()
                    scheduled = parse_datetime(raw) if raw else None
                    if scheduled is None:
                        messages.error(request, _("Enter a valid date and time."))
                    else:
                        if timezone.is_naive(scheduled):
                            scheduled = timezone.make_aware(scheduled)
                        connection.coach_call_scheduled_at = scheduled
                        connection.log_system_action(
                            "crush_call_scheduled",
                            actor=actor,
                            scheduled_at=scheduled.isoformat(),
                        )
                        connection.save(
                            update_fields=["coach_call_scheduled_at", "system_actions"]
                        )
                        messages.success(request, _("Call scheduled."))

                elif action == "crush_complete_call":
                    outcome = request.POST.get("call_outcome", "")
                    valid = {c[0] for c in EventConnection.CALL_OUTCOME_CHOICES}
                    if outcome not in valid:
                        messages.error(request, _("Choose a call outcome."))
                    else:
                        connection.call_outcome = outcome
                        fields = [
                            "call_outcome",
                            "coach_call_completed_at",
                            "system_actions",
                        ]
                        # Only a genuinely completed call closes the SLA. A
                        # no-answer / unreachable lead stays open and keeps its
                        # queue row — that is the point of tracking the outcome.
                        if outcome == "completed":
                            connection.coach_call_completed_at = now
                        else:
                            # Correcting a completed call to a non-completed
                            # outcome has to withdraw the completion too. Left
                            # set, the lead reads as completed, stays out of
                            # `open_crush_leads()` and off the queue — so the
                            # re-armed reminder below would never fire either,
                            # and the correction would quietly lose the lead.
                            connection.coach_call_completed_at = None
                            # Re-arm the reminder so an unreachable member gets
                            # chased again rather than silently dropped.
                            connection.reminder_sent_at = None
                            fields.append("reminder_sent_at")
                            # The appointment that produced this outcome is in
                            # the past. Left set, `reminder_due()` and
                            # `reminder_candidates()` treat the lead as touched
                            # forever — so the re-armed reminder could never
                            # fire — and the workspace keeps showing an
                            # obsolete slot. A genuinely re-booked call comes
                            # back through `crush_schedule_call`.
                            connection.coach_call_scheduled_at = None
                            fields.append("coach_call_scheduled_at")
                        connection.log_system_action(
                            "crush_call_logged", actor=actor, outcome=outcome
                        )
                        connection.save(update_fields=fields)
                        messages.success(request, _("Call outcome recorded."))

                elif action == "crush_record_consent":
                    # The crusher consents verbally on the call — the member-side
                    # consent form is closed for crush leads (§7), so the routed
                    # coach is the only one who can record it.
                    # Validated rather than read as "anything but yes means
                    # no": the refusal branch closes the lead irreversibly.
                    consented = _consent_answer(request)
                    if consented is None:
                        messages.error(
                            request, _("Record the answer as either yes or no.")
                        )
                        return redirect(
                            "crush_lu:coach_connection_review",
                            connection_id=connection.id,
                        )
                    connection.requester_consents_to_share = consented
                    fields = ["requester_consents_to_share", "system_actions"]
                    if consented:
                        connection.log_system_action(
                            "crush_requester_consent", actor=actor, consented=True
                        )
                        connection.save(update_fields=fields)
                        messages.success(request, _("Consent recorded."))
                    else:
                        # A verbal "no" on the call ends the lead, the same way
                        # a recipient decline does: the introduction it refuses
                        # is the only reason the lead exists. `declined` drops
                        # the co-coach's outreach task (it filters
                        # OPEN_LEAD_STATUSES), so the recipient is never
                        # contacted about a pair the requester already refused —
                        # and never told why.
                        connection.log_system_action(
                            "crush_requester_decline", actor=actor
                        )
                        connection.status = "declined"
                        fields.append("status")
                        connection.save(update_fields=fields)
                        messages.success(
                            request,
                            _("Requester decline recorded — the lead is closed."),
                        )

                elif action == "crush_record_recipient_consent":
                    # No live co-coach means no co-coach task exists, and the
                    # recipient has no consent form of their own — so without
                    # this nothing could ever write `recipient_consents_to_share`
                    # and `can_share_contacts` would stay false forever, leaving
                    # the lead stuck at `coach_approved`. The routed coach makes
                    # both calls in that case, which is exactly what
                    # `assign_recipient_coach` returning None already assumes.
                    if connection.has_active_recipient_coach:
                        messages.error(
                            request,
                            _("The recipient's own coach records their answer."),
                        )
                    elif connection.recipient_response is not None:
                        messages.info(
                            request,
                            _(
                                "This answer was already recorded and cannot be changed."
                            ),
                        )
                    elif _consent_answer(request) is None:
                        # Same validation as `crush_record_consent`: this
                        # branch's refusal is equally terminal — it writes
                        # `recipient_response`, which is one-shot, and closes
                        # the lead without ever telling the crusher.
                        messages.error(
                            request, _("Record the answer as either yes or no.")
                        )
                    else:
                        consented = _consent_answer(request)
                        connection.recipient_response = (
                            EventConnection.RECIPIENT_RESPONSE_CONSENTED
                            if consented
                            else EventConnection.RECIPIENT_RESPONSE_DECLINED
                        )
                        connection.recipient_response_at = now
                        connection.recipient_consents_to_share = consented
                        fields = [
                            "recipient_response",
                            "recipient_response_at",
                            "recipient_consents_to_share",
                            "system_actions",
                        ]
                        connection.log_system_action(
                            "recipient_consent" if consented else "recipient_decline",
                            actor=actor,
                            by_routed_coach=True,
                        )
                        if connection.recipient_outreach_at is None:
                            # Same back-fill the co-coach surface does: an
                            # answer can only exist because someone spoke to
                            # them, so the SLA must not read as never contacted.
                            connection.recipient_outreach_at = now
                            connection.log_system_action(
                                "recipient_outreach", actor=actor, inferred=True
                            )
                            fields.append("recipient_outreach_at")
                        if not consented:
                            # A decline ends the lead, and the crusher is never
                            # told they were refused.
                            connection.status = "declined"
                            fields.append("status")
                        connection.save(update_fields=fields)
                        messages.success(
                            request,
                            (
                                _("Recipient consent recorded.")
                                if consented
                                else _("Recipient decline recorded.")
                            ),
                        )

                elif action == "crush_share":
                    if connection.can_share_contacts:
                        connection.status = "shared"
                        connection.shared_at = now
                        connection.log_system_action("crush_shared", actor=actor)
                        connection.save(
                            update_fields=["status", "shared_at", "system_actions"]
                        )
                        # Email and phone stay opt-in: each member chooses
                        # them on the shared connection page (#1146).
                        messages.success(request, _("Introduction made"))
                    else:
                        messages.error(
                            request,
                            _(
                                "Both members must consent and the lead must be "
                                "approved before sharing."
                            ),
                        )

            return redirect(
                "crush_lu:coach_connection_review", connection_id=connection.id
            )

        elif action == "send_message":
            # No chat exists on a crush lead before the introduction (§7):
            # the two members have not been told about each other yet, and
            # `shared` is the moment that changes. Any action not starting
            # with `crush_` falls through to here, so the invariant has to
            # hold server-side rather than by the member surfaces declining
            # to render a thread.
            if (
                connection.flow == EventConnection.FLOW_CRUSH
                and connection.status != "shared"
            ):
                messages.error(
                    request,
                    _("Messages open once the introduction has been made."),
                )
                return redirect(
                    "crush_lu:coach_connection_review", connection_id=connection.id
                )

            # Coach sends a facilitation message
            message_text = request.POST.get("message", "").strip()
            if message_text and len(message_text) <= 500:
                from .models import ConnectionMessage

                ConnectionMessage.objects.create(
                    connection=connection,
                    sender=request.user,
                    message=message_text,
                    is_coach_message=True,
                )
                messages.success(request, _("Coach message sent."))
            else:
                messages.error(
                    request, _("Please enter a valid message (max 500 characters).")
                )

        return redirect("crush_lu:coach_connection_review", connection_id=connection_id)

    # GET: Show review page
    requester_profile = getattr(connection.requester, "crushprofile", None)
    recipient_profile = getattr(connection.recipient, "crushprofile", None)

    # Show facilitation form when reviewing, approved, or accepted with assigned coach
    show_facilitation = connection.status in (
        "coach_reviewing",
        "coach_approved",
    ) or (connection.status == "accepted" and connection.assigned_coach)

    # The crush workspace replaces the legacy accept/approve controls, which
    # can never fire for a lead that starts at `pending` and has no recipient
    # acceptance step.
    is_crush_lead = connection.flow == EventConnection.FLOW_CRUSH
    # Unrouted, or routed to a coach who has since been deactivated: the lead
    # needs an owner before any of the workspace actions will pass the POST
    # ownership guard, and the legacy Claim block never renders for a crush
    # lead (it is gated on `accepted`).
    lead_needs_claim = is_crush_lead and (
        connection.assigned_coach is None or not connection.assigned_coach.is_active
    )

    # Coach intro starter templates from site config (with sensible defaults)
    from .models import CrushSiteConfig

    site_config = CrushSiteConfig.get_config()
    intro_templates = site_config.get_connection_intro_templates()
    category_labels = dict(CrushSiteConfig.INTRO_TEMPLATE_CATEGORIES)
    intro_templates_for_picker = [
        {
            "id": idx,
            "category": tpl.get("category", "other"),
            "category_label": category_labels.get(
                tpl.get("category", "other"), tpl.get("category", "other")
            ),
            "language": tpl.get("language", "en"),
            "body": tpl.get("body", ""),
        }
        for idx, tpl in enumerate(intro_templates)
        if tpl.get("body")
    ]

    context = {
        "coach": coach,
        "connection": connection,
        "reverse_connection": reverse_connection,
        "requester_profile": requester_profile,
        "recipient_profile": recipient_profile,
        "connection_messages": connection_messages,
        "is_mutual": reverse_connection is not None,
        # A reciprocal crush is flagged so both routed coaches can coordinate
        # the introduction. The other lead stays independent — this exposes
        # only that it exists, never its `requester_note`.
        "is_mutual_crush": (
            connection.flow == EventConnection.FLOW_CRUSH
            and reverse_connection is not None
            and reverse_connection.flow == EventConnection.FLOW_CRUSH
            and reverse_connection.status != "declined"
        ),
        "show_facilitation": show_facilitation,
        "is_crush_lead": is_crush_lead,
        "lead_needs_claim": lead_needs_claim,
        "lead_open": connection.status in EventConnection.OPEN_LEAD_STATUSES,
        # With no live co-coach there is no co-coach task, and the recipient
        # has no consent form of their own — so this coach records both
        # answers or the lead can never reach `shared`.
        "records_recipient_answer": (
            is_crush_lead and not connection.has_active_recipient_coach
        ),
        "recipient_answer": connection.recipient_response,
        # A crush lead has no thread until the introduction is made (§7).
        "show_conversation": (not is_crush_lead or connection.status == "shared"),
        "call_outcome_choices": EventConnection.CALL_OUTCOME_CHOICES,
        "can_share_now": connection.can_share_contacts,
        "intro_templates": intro_templates_for_picker,
        # Same gate as the list preview: an unrouted pool lead stays openable
        # so it can be triaged and claimed, but its note opens only once a
        # coach owns it. Routed-to-someone-else already 404'd above, and
        # there is no `shared` exception — see the list view.
        "show_requester_note": (
            connection.flow != EventConnection.FLOW_CRUSH
            or connection.assigned_coach_id == coach.id
        ),
    }
    return TemplateResponse(request, "crush_lu/coach_connection_review.html", context)


# ============================================================================
# Coach Team Stats
# ============================================================================


def _compute_reassignment_suggestions(coach_data, unassigned_submissions):
    """
    Compute suggested reassignments for unassigned and overloaded submissions.

    Scores available coaches by language match (+10) and load headroom (+capacity remaining).
    Returns a list of suggestion dicts for the Alpine component.
    """
    from django.utils.translation import gettext as _gt

    suggestions = []

    # Build list of coaches with capacity
    available_coaches = [
        cd for cd in coach_data if not cd["is_overloaded"] and cd["coach"].is_active
    ]

    if not available_coaches:
        return suggestions

    def _score_coach(cd, profile_languages):
        """Score a coach for a given profile based on language match and headroom."""
        score = 0
        reason_parts = []
        coach_langs = cd["coach"].spoken_languages or []

        # Language match: +10 per matching language
        if profile_languages:
            matching = set(profile_languages) & set(coach_langs)
            if matching:
                score += 10 * len(matching)
                reason_parts.append(
                    _gt("Language match: %(langs)s") % {"langs": ", ".join(matching)}
                )

        # Load headroom: prefer emptier coaches
        headroom = cd["max_active_reviews"] - cd["pending_count"]
        score += headroom
        if not reason_parts:
            reason_parts.append(_gt("Load balancing"))

        return score, "; ".join(reason_parts)

    # Suggest coaches for unassigned submissions
    for submission in unassigned_submissions:
        profile_langs = getattr(submission.profile, "event_languages", None) or []
        best_score = -1
        best_coach = None
        best_reason = ""

        for cd in available_coaches:
            score, reason = _score_coach(cd, profile_langs)
            if score > best_score:
                best_score = score
                best_coach = cd
                best_reason = reason

        if best_coach:
            suggestions.append(
                {
                    "submission_id": submission.id,
                    "profile_display_name": submission.profile.display_name,
                    "current_coach_name": _gt("Unassigned"),
                    "suggested_coach_id": best_coach["coach"].id,
                    "suggested_coach_name": best_coach["coach"].user.get_full_name()
                    or best_coach["coach"].user.username,
                    "reason": best_reason,
                }
            )

    # Suggest redistribution for overloaded coaches
    overloaded_ids = [cd["coach"].id for cd in coach_data if cd["is_overloaded"]]
    if overloaded_ids:
        overloaded_submissions = ProfileSubmission.objects.filter(
            status="pending", coach_id__in=overloaded_ids
        ).select_related("profile", "profile__user", "coach", "coach__user")

        # Group by coach, take excess submissions
        from collections import defaultdict

        by_coach = defaultdict(list)
        for sub in overloaded_submissions:
            by_coach[sub.coach_id].append(sub)

        coach_max_map = {cd["coach"].id: cd["max_active_reviews"] for cd in coach_data}

        for coach_id, subs in by_coach.items():
            max_reviews = coach_max_map.get(coach_id, 10)
            target = int(max_reviews * 0.75)
            excess = len(subs) - target
            if excess <= 0:
                continue

            # Take the most recent excess submissions as candidates
            candidates = sorted(subs, key=lambda s: s.submitted_at, reverse=True)[
                :excess
            ]
            for submission in candidates:
                profile_langs = (
                    getattr(submission.profile, "event_languages", None) or []
                )
                best_score = -1
                best_coach = None
                best_reason = ""

                for cd in available_coaches:
                    if cd["coach"].id == coach_id:
                        continue
                    score, reason = _score_coach(cd, profile_langs)
                    if score > best_score:
                        best_score = score
                        best_coach = cd
                        best_reason = reason

                if best_coach:
                    current_coach = submission.coach
                    suggestions.append(
                        {
                            "submission_id": submission.id,
                            "profile_display_name": submission.profile.display_name,
                            "current_coach_name": current_coach.user.get_full_name()
                            or current_coach.user.username,
                            "suggested_coach_id": best_coach["coach"].id,
                            "suggested_coach_name": best_coach[
                                "coach"
                            ].user.get_full_name()
                            or best_coach["coach"].user.username,
                            "reason": best_reason,
                        }
                    )

    return suggestions


@coach_required
def coach_team_stats(request):
    """Coach team stats - cross-coach performance and workload view."""
    coach = request.coach

    # Query 1: All active coaches with review count annotations
    coaches = (
        CrushCoach.objects.filter(is_active=True)
        .annotate(
            pending_count=Count(
                "profilesubmission",
                filter=Q(profilesubmission__status="pending"),
            ),
            total_approved=Count(
                "profilesubmission",
                filter=Q(profilesubmission__status="approved"),
            ),
            total_rejected=Count(
                "profilesubmission",
                filter=Q(profilesubmission__status="rejected"),
            ),
            total_revision=Count(
                "profilesubmission",
                filter=Q(profilesubmission__status="revision"),
            ),
            total_recontact=Count(
                "profilesubmission",
                filter=Q(profilesubmission__status="recontact_coach"),
            ),
        )
        .select_related("user")
        .order_by("user__first_name")
    )

    # Query 2: Avg time-to-review per coach
    review_times = (
        ProfileSubmission.objects.filter(
            coach__is_active=True,
            reviewed_at__isnull=False,
        )
        .values("coach_id")
        .annotate(
            avg_review_time=Avg(
                ExpressionWrapper(
                    F("reviewed_at") - F("submitted_at"),
                    output_field=DurationField(),
                )
            )
        )
    )
    review_time_map = {rt["coach_id"]: rt["avg_review_time"] for rt in review_times}

    # Query 3: Unassigned pending submissions
    unassigned = ProfileSubmission.objects.filter(
        status="pending", coach__isnull=True
    ).select_related("profile", "profile__user")

    # Build coach data for template
    coach_data = []
    for c in coaches:
        total_completed = (
            c.total_approved + c.total_rejected + c.total_revision + c.total_recontact
        )
        approval_rate = (
            round(c.total_approved * 100 / total_completed) if total_completed else 0
        )
        rejection_rate = (
            round(c.total_rejected * 100 / total_completed) if total_completed else 0
        )
        avg_time = review_time_map.get(c.id)
        is_overloaded = c.pending_count >= c.max_active_reviews
        capacity_pct = (
            round(c.pending_count * 100 / c.max_active_reviews)
            if c.max_active_reviews
            else 100
        )

        coach_data.append(
            {
                "coach": c,
                "pending_count": c.pending_count,
                "max_active_reviews": c.max_active_reviews,
                "capacity_pct": min(capacity_pct, 100),
                "total_completed": total_completed,
                "total_approved": c.total_approved,
                "total_rejected": c.total_rejected,
                "total_revision": c.total_revision,
                "total_recontact": c.total_recontact,
                "approval_rate": approval_rate,
                "rejection_rate": rejection_rate,
                "avg_review_time": _format_duration(avg_time),
                "languages": c.get_spoken_languages_display,
                "specializations": c.specializations,
                "is_overloaded": is_overloaded,
                "is_current": c.id == coach.id,
            }
        )

    # Compute suggestions and mark which ones the current coach can claim
    suggestions = _compute_reassignment_suggestions(coach_data, unassigned)
    for s in suggestions:
        s["is_claimable"] = s["suggested_coach_id"] == coach.id or s[
            "current_coach_name"
        ] == str(_("Unassigned"))

    context = {
        "coach": coach,
        "coach_data": coach_data,
        "unassigned_submissions": unassigned,
        "unassigned_count": unassigned.count(),
        "suggestions": suggestions,
        "can_claim": coach.can_accept_reviews(),
    }
    return TemplateResponse(request, "crush_lu/coach_team_stats.html", context)


SORT_CHOICES = ("urgency", "name", "match")


def _build_outreach_context(coach, profile):
    """SMS-template + WhatsApp URL context for the screening tab partial.

    Returns ``sms_template_encoded`` and ``whatsapp_url`` together so callers
    don't drift apart. Both are empty strings when the candidate's phone
    isn't verified — the gate matches the existing SMS path.
    """
    if not (profile.phone_number and profile.phone_verified):
        return {"sms_template_encoded": "", "whatsapp_url": ""}

    from .models.site_config import CrushSiteConfig

    config = CrushSiteConfig.get_config()
    lang = getattr(profile, "preferred_language", "en") or "en"
    template_field = f"sms_template_{lang}"
    template = (
        getattr(config, template_field, config.sms_template_en)
        or config.sms_template_en
    )
    coach_name = coach.user.first_name or "Your coach"
    first_name = profile.user.first_name or ""
    sms_body = template.format(first_name=first_name, coach_name=coach_name)
    return _outreach_links(profile.phone_number, sms_body)


def _outreach_links(phone_number, body):
    """Percent-encode ``body`` and build the ``wa.me`` URL for ``phone_number``.

    The formatting half of ``_build_outreach_context``, shared with the
    Connect real-person check (``views_coach_real_person``), which writes its
    own gettext body. ``whatsapp_url`` is empty when the number has no digits.
    """
    from urllib.parse import quote
    import re

    sms_template_encoded = quote(body, safe="")
    digits = re.sub(r"[^\d]", "", phone_number or "")
    whatsapp_url = (
        f"https://wa.me/{digits}?text={sms_template_encoded}" if digits else ""
    )
    return {
        "sms_template_encoded": sms_template_encoded,
        "whatsapp_url": whatsapp_url,
    }


def _score_submission_for_coach(coach, submission, hours_waiting):
    """Phase-1 coach matching score (0-100) plus human reason chips.

    Pure function so it's easy to test and to relocate later if we promote
    this into a CoachMatchSuggestion model.
    """
    score = 0
    reasons = []

    coach_langs = set(coach.spoken_languages or [])
    profile_langs = set(submission.profile.event_languages or [])
    if coach_langs & profile_langs:
        score += 50
        reasons.append("language")

    waiting_score = min(hours_waiting, 72.0) / 72.0 * 30.0
    score += waiting_score
    if hours_waiting > 48:
        reasons.append("waiting")

    profile = submission.profile
    completeness = 0
    if profile.photo_1:
        completeness += 10
    if profile.bio:
        completeness += 5
    if profile.location:
        completeness += 5
    score += completeness
    if completeness >= 15:
        reasons.append("complete")

    return round(score), reasons


@coach_required
def coach_verify_hub(request):
    """One "Verify" page: the coach picks which kind of verification to do.

    Every card opens a page that already exists (call queue, member requests,
    event door, photo review, LuxID members not met yet, optional badges, the
    unverified list), so this view only counts. A channel whose switch is off
    gets no card, so coaches never land on an empty tab.
    """
    from crush_lu.services.luxid_unmet import (
        SHOW_NEW,
        luxid_unmet_profiles,
        narrow,
    )
    from crush_lu.services.photo_review import _reviewable_profiles
    from crush_lu.services.real_person_check import (
        real_person_badge_visible,
        real_person_check_enabled,
        real_person_check_queue,
    )
    from crush_lu.services.verification_channel import assigned_channel_items
    from crush_lu.services.verification_funnel import video_channel_requests

    coach = request.coach
    now = timezone.now()
    unverified = coach_visible_unverified_profiles()

    # Call queue: the same rows as ?signal=not_called on the unverified page.
    not_called = _apply_unverified_signal_filter(
        unverified.annotate(
            sig_called=_unverified_signal_annotations(now, [])["sig_called"]
        ),
        "not_called",
    )
    call_count = not_called.count()
    # New signups: call within 72 h of signing up. Same rows as
    # ?signal=new_signups, split into still-in-time and overdue.
    new_signups = new_signups_to_call(not_called, now)
    new_signup_count = new_signups.count()
    new_signup_overdue = new_signups.filter(
        user__date_joined__lte=now - NEW_SIGNUP_CALL_WINDOW
    ).count()
    next_deadline_joined = (
        new_signups.filter(user__date_joined__gt=now - NEW_SIGNUP_CALL_WINDOW)
        .order_by("user__date_joined")
        .values_list("user__date_joined", flat=True)
        .first()
    )
    oldest_call = (
        not_called.order_by("updated_at").values_list("updated_at", flat=True).first()
    )

    # Member requests: what the Member requests tab lists before its filters.
    submissions = ProfileSubmission.objects.filter(status="pending", coach__isnull=True)
    request_times = list(submissions.values_list("submitted_at", flat=True))
    request_times += [
        check.requested_at or check.claimed_at
        for check in video_channel_requests(coach)
    ]
    request_times = [t for t in request_times if t]
    requests_overdue = sum(
        1 for t in request_times if (now - t).total_seconds() > 48 * 3600
    )

    # Event door: the next event that has not ended, and its unverified seats.
    next_event = None
    door_count = 0
    event_ids = _live_or_future_event_ids(now)
    if event_ids:
        next_event = (
            MeetupEvent.objects.filter(pk__in=event_ids).order_by("date_time").first()
        )
    if next_event is not None:
        door_count = (
            EventRegistration.objects.filter(
                event=next_event,
                status__in=DOOR_VISIBLE_REGISTRATION_STATUSES,
                user__crushprofile__in=unverified,
            )
            .values("user_id")
            .distinct()
            .count()
        )

    badges_enabled = real_person_check_enabled()
    badge_count = real_person_check_queue(coach).count() if badges_enabled else 0

    # Verified with LuxID, so in none of the lists above, but nobody on the
    # team has met them or spoken to them.
    luxid_unmet = luxid_unmet_profiles(coach, now)

    context = {
        "coach": coach,
        "assigned": assigned_channel_items(coach),
        "call_count": call_count,
        "oldest_call": oldest_call,
        "new_signup_count": new_signup_count,
        "new_signup_overdue": new_signup_overdue,
        "new_signup_in_time": new_signup_count - new_signup_overdue,
        "next_new_signup_deadline": (
            next_deadline_joined + NEW_SIGNUP_CALL_WINDOW
            if next_deadline_joined
            else None
        ),
        "request_count": len(request_times),
        "requests_overdue": requests_overdue,
        "next_event": next_event,
        "door_count": door_count,
        "photo_count": _reviewable_profiles(coach, "all").count(),
        "badges_enabled": badges_enabled,
        "badge_visible": real_person_badge_visible(),
        "badge_count": badge_count,
        "luxid_unmet_count": luxid_unmet.count(),
        "luxid_unmet_new": narrow(luxid_unmet, SHOW_NEW, now).count(),
        "unverified_count": unverified.count(),
    }
    return TemplateResponse(request, "crush_lu/coach_verify_hub.html", context)


@coach_required
def coach_verification_channel(request):
    """Shared workspace for profile reviews, video requests and optional badges."""
    coach = request.coach
    now = timezone.now()

    sort_mode = request.GET.get("sort", "urgency")
    if sort_mode not in SORT_CHOICES:
        sort_mode = "urgency"
    filter_lang = (request.GET.get("lang") or "").strip().lower()
    filter_region = (request.GET.get("region") or "").strip()

    def _parse_age(raw):
        # Clamp to [18, 120] so crafted query params can't push date.replace()
        # past the year-range limits and 500 the page.
        try:
            value = int(raw or 0)
        except (TypeError, ValueError):
            return None
        if value <= 0:
            return None
        return max(18, min(value, 120))

    filter_age_min = _parse_age(request.GET.get("age_min"))
    filter_age_max = _parse_age(request.GET.get("age_max"))
    if filter_age_min and filter_age_max and filter_age_min > filter_age_max:
        filter_age_min, filter_age_max = filter_age_max, filter_age_min

    qs = (
        ProfileSubmission.objects.filter(status="pending", coach__isnull=True)
        .select_related("profile__user")
        .prefetch_related("profile__interests_new")
    )

    if filter_region:
        qs = qs.filter(profile__location__icontains=filter_region)
    if filter_age_min or filter_age_max:
        today = now.date()

        def _shift_year(d, years_back):
            try:
                return d.replace(year=d.year - years_back)
            except ValueError:
                return d.replace(year=d.year - years_back, day=28)

        if filter_age_max:
            earliest_dob = _shift_year(today, filter_age_max + 1)
            qs = qs.filter(profile__date_of_birth__gt=earliest_dob)
        if filter_age_min:
            latest_dob = _shift_year(today, filter_age_min)
            qs = qs.filter(profile__date_of_birth__lte=latest_dob)

    channel = list(qs)

    if filter_lang:
        channel = [
            s for s in channel if filter_lang in (s.profile.event_languages or [])
        ]

    coach_langs = set(coach.spoken_languages or [])
    from crush_lu.services.real_person_check import real_person_check_enabled
    from crush_lu.services.verification_channel import (
        assigned_channel_items,
        badge_channel_context,
        channel_video_context,
    )

    badges_enabled = real_person_check_enabled()
    work_tab = (
        "badges"
        if badges_enabled and request.GET.get("work") == "badges"
        else "requests"
    )

    for submission in channel:
        submission.kind = "submission"
        submission.at_capacity = not coach.can_accept_reviews()
    video_items = channel_video_context(
        coach,
        lang=filter_lang,
        region=filter_region,
        age_min=filter_age_min,
        age_max=filter_age_max,
    )
    channel.extend(video_items)
    for s in channel:
        hours = (now - s.submitted_at).total_seconds() / 3600
        s.is_urgent = hours > 48
        s.is_warning = 24 < hours <= 48
        s.hours_waiting = hours
        profile_langs = set(s.profile.event_languages or [])
        s.matched_languages = sorted(coach_langs & profile_langs)
        s.language_match = bool(s.matched_languages)
        s.match_score, s.match_reasons = _score_submission_for_coach(coach, s, hours)
        s.is_recommended = False

    if sort_mode == "name":
        channel.sort(key=lambda s: (s.profile.display_name or "").casefold())
    elif sort_mode == "match":
        channel.sort(key=lambda s: (-s.match_score, s.submitted_at))
        for s in channel[:3]:
            s.is_recommended = True
    else:
        channel.sort(key=lambda s: s.submitted_at)

    # Coach playground (staging only): label practice members, hide other
    # coaches' unless asked. Spec: ai-memory-hub/specs/2026-11-13-crush-coach-playground.md
    from crush_lu.services.staging_playground import playground_enabled

    playground_channel = playground_enabled()
    show_all_practice = False
    if playground_channel:
        from crush_lu.services.playground_practice import annotate_practice_items

        show_all_practice = request.GET.get("practice") == "all"
        channel = annotate_practice_items(
            channel, coach.user, show_all=show_all_practice
        )

    assigned = assigned_channel_items(coach)

    context = {
        "coach": coach,
        "playground_channel": playground_channel,
        "playground_show_all_practice": show_all_practice,
        "channel": channel,
        "channel_count": len(channel),
        "my_pending": len(assigned),
        "assigned": assigned,
        "work_tab": work_tab,
        "badges_enabled": badges_enabled,
        "at_capacity": bool(channel) and all(item.at_capacity for item in channel),
        "sort_mode": sort_mode,
        "sort_choices": SORT_CHOICES,
        "filter_lang": filter_lang,
        "filter_region": filter_region,
        "filter_age_min": filter_age_min,
        "filter_age_max": filter_age_max,
        "has_filters": bool(
            filter_lang or filter_region or filter_age_min or filter_age_max
        ),
        "language_options": list(CrushCoach.LANGUAGE_DISPLAY.items()),
    }
    if work_tab == "badges":
        context.update(badge_channel_context(coach, request.GET.get("page")))
    return TemplateResponse(
        request, "crush_lu/coach_verification_channel.html", context
    )


@coach_required
@require_http_methods(["POST"])
def api_coach_claim_submission(request):
    """API: Coach claims a pending submission for themselves."""
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    submission_id = data.get("submission_id")
    if not submission_id:
        return JsonResponse(
            {"success": False, "error": "Missing submission_id"}, status=400
        )

    coach = request.coach

    # Pre-check capacity (fast path)
    if not coach.can_accept_reviews():
        return JsonResponse(
            {"success": False, "error": str(_("You are at capacity"))}, status=409
        )

    from .services.verification_claim import ClaimError, take_review

    # Not locked here: `take_review` locks the profile first and the
    # submission second, the order every verification path uses.
    submission = (
        ProfileSubmission.objects.select_related("profile", "coach")
        .filter(id=submission_id, status="pending")
        .first()
    )

    if not submission:
        return JsonResponse(
            {
                "success": False,
                "error": str(_("Submission not found or no longer pending")),
            },
            status=404,
        )

    if has_active_call_invite(submission):
        return JsonResponse(
            {
                "success": False,
                "error": str(
                    _("Cancel the current call invitation before changing coaches.")
                ),
            },
            status=409,
        )

    old_coach = submission.coach
    try:
        # Same rules as the call queue: not a member another coach is on, not
        # a Premium member who chose someone else, not the coach's own
        # profile, and capacity re-checked under the lock.
        submission = take_review(coach, submission)
    except ClaimError as exc:
        return JsonResponse(
            {"success": False, "error": str(exc.message)},
            status=403 if exc.code == "self" else 409,
        )

    logger.info(
        "Coach %s claimed submission #%d (was: %s)", coach, submission.id, old_coach
    )

    # Follow-up broadcast: replace the "new in channel" banner on other coaches.
    try:
        from .coach_notifications import broadcast_submission_claimed

        broadcast_submission_claimed(submission, claimed_by=coach)
    except Exception as e:
        logger.warning(f"Failed to broadcast submission claim: {e}")

    return JsonResponse(
        {
            "success": True,
            "message": str(_("Profile claimed successfully")),
            "submission_id": submission.id,
            "profile_id": submission.profile_id,
            "redirect_url": reverse(
                "crush_lu:coach_verify_workspace",
                kwargs={"profile_id": submission.profile_id},
            ),
        }
    )


# =========================================================================
# "My Crush!" recipient-side co-coach task (spec §5)
# =========================================================================


@coach_required
@require_http_methods(["GET", "POST"])
def coach_crush_outreach_task(request, connection_id):
    """
    The recipient's own coach works their half of a crush lead here.

    This exists because the flow would otherwise deadlock: the §7 consent
    actions live on `coach_connection_review`, which the privacy model
    forbids the co-coach from opening, so they would have no auditable way
    to record the recipient's answer.

    What this surface deliberately never shows:
      * the crusher's identity — the recipient's coach reaches out about
        "someone from <event>", and learns who only once the coaches agree
        the introduction is happening (i.e. after consent, when the routed
        coach runs the introduction);
      * the crusher's `requester_note` — that stays with the routed coach.

    Exactly three writes, each a narrow audited update to the lead:
    record outreach made, record recipient consent, record recipient
    decline. Recording consent notifies the routed coach, whose `share`
    action completes the introduction.
    """
    coach = request.coach

    # Object-level authorization: only the co-coach routed to the recipient
    # half. Same 404 as a non-existent id — the response must not confirm a
    # lead exists for a coach with no business here.
    connection = get_object_or_404(
        EventConnection.objects.select_related("recipient", "event", "assigned_coach"),
        id=connection_id,
        flow=EventConnection.FLOW_CRUSH,
        recipient_coach=coach,
    )

    if request.method == "POST":
        action = request.POST.get("action")
        now = timezone.now()
        actor = f"cocoach:{coach.user.username}"

        # A lead that already left the open statuses is dead — the member
        # blocked the pair, or the routed coach declined it. The queue drops
        # it, but a bookmarked page or a stale tab can still POST here, and
        # recording consent on a cancelled pair would corrupt the consent and
        # audit state and tell the routed coach to go ahead and introduce.
        if connection.status not in EventConnection.OPEN_LEAD_STATUSES:
            messages.info(request, _("This lead is closed."))
            return redirect(
                "crush_lu:coach_crush_outreach_task", connection_id=connection.id
            )

        if action == "record_outreach":
            # Same lock-and-re-read as the response branch below: this appends
            # to `system_actions`, and writing the whole JSON field from an
            # instance loaded before the transaction can clobber an audit
            # entry the response branch committed in between — leaving the
            # business fields correct but the append-only trail missing a row.
            closed_under_lock = False
            with transaction.atomic():
                connection = (
                    EventConnection.objects.select_for_update(of=("self",))
                    .select_related("recipient", "event", "assigned_coach")
                    .get(pk=connection.pk)
                )
                # Re-check the status against the freshly locked row, not the
                # instance read at request entry: the routed coach could have
                # declined the lead in between, and outreach must not be
                # timestamped onto an already-closed lead.
                if connection.status not in EventConnection.OPEN_LEAD_STATUSES:
                    closed_under_lock = True
                elif connection.recipient_outreach_at is None:
                    connection.recipient_outreach_at = now
                    connection.log_system_action(
                        "recipient_outreach",
                        actor=actor,
                        event_id=connection.event_id,
                    )
                    connection.save(
                        update_fields=["recipient_outreach_at", "system_actions"]
                    )
            if closed_under_lock:
                # The write was skipped because the lead closed while this
                # request waited on the row lock — reporting "recorded" would
                # tell the co-coach an outreach the SLA has no record of did
                # land. Re-recording an outreach on a *live* lead is still a
                # true no-op, so that case keeps the success message: it is
                # accurate about the resulting state.
                messages.info(request, _("This lead is closed."))
            else:
                messages.success(request, _("Outreach recorded."))

        elif action in ("record_consent", "record_decline"):
            consented = action == "record_consent"
            recorded = False
            closed_under_lock = False
            with transaction.atomic():
                # Lock and re-read: two concurrent submissions could both
                # observe recipient_response=None and both pass the guard,
                # leaving contradictory state (a 'consented' response on a
                # row another request just set to 'declined') and clobbering
                # each other's append to the audit list.
                connection = (
                    EventConnection.objects.select_for_update(of=("self",))
                    .select_related("recipient", "event", "assigned_coach")
                    .get(pk=connection.pk)
                )
                if connection.status not in EventConnection.OPEN_LEAD_STATUSES:
                    closed_under_lock = True
                elif connection.recipient_response is None:
                    recorded = True
                    connection.recipient_response = (
                        EventConnection.RECIPIENT_RESPONSE_CONSENTED
                        if consented
                        else EventConnection.RECIPIENT_RESPONSE_DECLINED
                    )
                    connection.recipient_response_at = now
                    # The §7 consent flag is what the routed coach's `share`
                    # action reads, so the co-coach's recorded answer has to
                    # land there too — the recipient never sees a consent
                    # form of their own.
                    connection.recipient_consents_to_share = consented
                    connection.log_system_action(
                        "recipient_consent" if consented else "recipient_decline",
                        actor=actor,
                        event_id=connection.event_id,
                    )
                    update_fields = [
                        "recipient_response",
                        "recipient_response_at",
                        "recipient_consents_to_share",
                        "system_actions",
                    ]
                    if connection.recipient_outreach_at is None:
                        # An answer implies the outreach happened — the
                        # co-coach can only have one by speaking to them. The
                        # buttons allow answering without pressing "Mark
                        # done" first, and the task then leaves the inbox, so
                        # without this the SLA and audit trail would record
                        # an answer with no outreach ever made.
                        connection.recipient_outreach_at = now
                        connection.log_system_action(
                            "recipient_outreach", actor=actor, inferred=True
                        )
                        update_fields.append("recipient_outreach_at")
                    if not consented:
                        # A decline ends the lead: no introduction happens,
                        # and the crusher is never told it was refused.
                        connection.status = "declined"
                        update_fields.append("status")
                    connection.save(update_fields=update_fields)

            if recorded:
                if consented and connection.assigned_coach:
                    try:
                        from django.urls import reverse

                        from .coach_notifications import notify_coach_system_alert
                        from .push_notifications import user_language_context

                        routed_coach = connection.assigned_coach
                        # `_` here is `gettext_lazy`, and the push payload goes
                        # through `json.dumps` — a lazy proxy raises
                        # `TypeError: not JSON serializable` *inside* the
                        # per-device loop, where it is caught and counted as a
                        # delivery failure. The send then returns normally, so
                        # the handler below never fires and the notification is
                        # lost without a trace. Resolve the strings eagerly,
                        # under the routed coach's language rather than the
                        # co-coach's active one — this push is for them.
                        # `reverse()` belongs inside the context too: these URLs
                        # carry an i18n language prefix, so building it outside
                        # sends the routed coach a notification written in their
                        # language pointing at a page in the co-coach's.
                        with user_language_context(routed_coach.user):
                            alert_title = str(_("Recipient consented"))
                            alert_message = str(
                                _("Their coach recorded consent — you can introduce.")
                            )
                            alert_url = reverse(
                                "crush_lu:coach_connection_review",
                                args=[connection.id],
                            )

                        notify_coach_system_alert(
                            routed_coach,
                            alert_title,
                            alert_message,
                            url=alert_url,
                        )
                    except Exception:  # noqa: BLE001
                        # The recorded consent is the source of truth; a push
                        # failure must not roll it back or 500 the coach.
                        logger.exception(
                            "[crush_outreach] consent notify failed for lead %s",
                            connection.pk,
                        )
                messages.success(
                    request,
                    _("Consent recorded.") if consented else _("Decline recorded."),
                )
            elif closed_under_lock:
                # No answer was recorded here — the lead closed while this
                # request waited on the row lock. Saying the answer "was
                # already recorded" would send the co-coach looking for a
                # decision nobody made.
                messages.info(request, _("This lead is closed."))
            else:
                # The answer is final by design, so a stale page, a
                # double-click, or the losing side of a concurrent submission
                # must not report a correction that never happened — the
                # routed coach acts on this either way.
                messages.info(
                    request,
                    _("This answer was already recorded and cannot be changed."),
                )

        return redirect(
            "crush_lu:coach_crush_outreach_task", connection_id=connection.id
        )

    return TemplateResponse(
        request,
        "crush_lu/coach_crush_outreach_task.html",
        {
            "coach": coach,
            "connection": connection,
            "recipient": connection.recipient,
            "event": connection.event,
            "lead_open": connection.status in EventConnection.OPEN_LEAD_STATUSES,
            "outreach_done": connection.recipient_outreach_at is not None,
            "response": connection.recipient_response,
        },
    )
