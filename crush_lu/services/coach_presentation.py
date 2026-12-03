"""Coach presentation: a coach shows a member a few Connect members on a call.

Tom, 2026-11-30. On a verification call (phone or video) the coach prepares
up to three of the ten best fits for the member, then presents them live in
the member's Crush.lu app. It is a taste of what a coach does for Premium
members; nothing is stored on the member's side.

Who may appear is the Connect Showcase pool (``filter_catalogue_eligible``:
identity verified, onboarded, not paused or excluded, photo-sharing consent,
active within 30 days, primary photo approved; Tom chose the existing
photo-share consent), narrowed to the member:

- the gender and age range the member is looking for, and each candidate's
  own Connect preferences towards the member (the mutual filter). Her age
  range is read with ``AGE_TOLERANCE`` years of slack (Tom, 2026-12-03: for a
  26-year-old only 6 of 44 active women had him inside their range); someone
  outside her exact range ranks lower;
- never a blocked pair, an encounter removal or an existing connection;
- never the coach, nor the member themselves.

Order: the stored match score when both have one (members who filled in
Connect), otherwise language overlap and age fit, since someone on a
verification call has usually not filled in Connect yet.
"""

from __future__ import annotations

import random
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from crush_lu.models import CoachPresentation, EventConnection, MatchScore
from crush_lu.services.blocking import block_exists_subquery
from crush_lu.services.crush_connect import _years_ago, filter_catalogue_eligible
from crush_lu.services.event_lobby import hidden_encounter_user_ids

User = get_user_model()

SHORTLIST_SIZE = 10
# Years a member may sit outside a candidate's own Connect age range.
AGE_TOLERANCE = 3
# Fit multiplier for a candidate whose exact age range leaves the member out.
OUTSIDE_RANGE_FACTOR = 0.8


def presentation_pool(member, coach_user, *, genders=(), age_min=18, age_max=99):
    """Connect members who may be presented to ``member``, as a list of users."""
    profile = member.crushprofile
    qs = (
        filter_catalogue_eligible(User.objects.all())
        .exclude(pk__in=[member.pk, coach_user.pk])
        .exclude(pk__in=hidden_encounter_user_ids(member))
        .annotate(_blocked=block_exists_subquery(member))
        .filter(_blocked=False)
        .exclude(
            pk__in=EventConnection.objects.filter(recipient=member).values(
                "requester_id"
            )
        )
        .exclude(
            pk__in=EventConnection.objects.filter(requester=member).values(
                "recipient_id"
            )
        )
    )
    if genders:
        qs = qs.filter(crushprofile__gender__in=list(genders))
    qs = qs.filter(
        crushprofile__date_of_birth__lte=_years_ago(age_min),
        crushprofile__date_of_birth__gte=_years_ago(age_max + 1) + timedelta(days=1),
    )
    member_age = profile.age
    if member_age is not None:
        qs = qs.filter(
            crush_connect_membership__preferred_age_min__lte=member_age
            + AGE_TOLERANCE,
            crush_connect_membership__preferred_age_max__gte=member_age
            - AGE_TOLERANCE,
        )

    pool = []
    # JSON containment is unreliable on SQLite: the candidate's gender
    # preference is checked in Python (same as ``get_eligible_pool``).
    for user in qs.select_related("crushprofile", "crush_connect_membership"):
        wanted = user.crush_connect_membership.preferred_genders
        if profile.gender and wanted and profile.gender not in wanted:
            continue
        pool.append(user)
    return pool


def _languages(user):
    membership = getattr(user, "crush_connect_membership", None)
    langs = (membership.languages if membership else None) or (
        user.crushprofile.event_languages or []
    )
    return set(langs)


def rank_pool(member, pool, limit=SHORTLIST_SIZE):
    """The ``limit`` best fits, each as ``(user, fit)`` with fit in 0..1."""
    if not pool:
        return []
    ids = [u.pk for u in pool]
    scores = {}
    for row in MatchScore.objects.filter(
        Q(user_a=member, user_b_id__in=ids) | Q(user_b=member, user_a_id__in=ids)
    ).values("user_a_id", "user_b_id", "score_final"):
        other = row["user_b_id"] if row["user_a_id"] == member.pk else row["user_a_id"]
        scores[other] = row["score_final"]

    member_langs = _languages(member)
    member_age = member.crushprofile.age

    def heuristic(user):
        langs = _languages(user)
        lang = 1.0 if (member_langs & langs or not member_langs) else 0.3
        age = user.crushprofile.age
        if member_age is None or age is None:
            age_fit = 0.5
        else:
            age_fit = max(0.0, 1 - abs(member_age - age) / 15)
        return round(0.5 * lang + 0.5 * age_fit, 4)

    def outside_her_range(user):
        membership = getattr(user, "crush_connect_membership", None)
        if member_age is None or membership is None:
            return False
        return not (
            membership.preferred_age_min <= member_age <= membership.preferred_age_max
        )

    def fit(user):
        value = scores.get(user.pk, heuristic(user))
        if outside_her_range(user):
            value = round(value * OUTSIDE_RANGE_FACTOR, 4)
        return value

    ranked = [(u, fit(u)) for u in pool]
    random.shuffle(ranked)  # equal fits come in a fresh order each time
    ranked.sort(key=lambda pair: pair[1], reverse=True)
    return ranked[:limit]


def prepare(coach, member, candidate_ids):
    """Save the coach's picks, replacing an earlier prepared or live one."""
    candidate_ids = [int(pk) for pk in candidate_ids][
        : CoachPresentation.MAX_CANDIDATES
    ]
    end_open_presentations(member)
    return CoachPresentation.objects.create(
        coach=coach, member=member, candidate_ids=candidate_ids
    )


def end_open_presentations(member):
    CoachPresentation.objects.filter(
        member=member, status__in=["prepared", "live"]
    ).update(status="ended", ended_at=timezone.now())


def go_live(presentation):
    presentation.status = CoachPresentation.Status.LIVE
    presentation.code = f"{secrets.randbelow(10000):04d}"
    presentation.started_at = timezone.now()
    presentation.current_index = 0
    presentation.joined_at = None
    presentation.save(
        update_fields=["status", "code", "started_at", "current_index", "joined_at"]
    )


def live_presentation_for(member):
    """The member's live presentation, or None (time limit included)."""
    presentation = (
        CoachPresentation.objects.filter(member=member, status="live")
        .order_by("-started_at")
        .first()
    )
    if presentation is None or not presentation.is_live:
        return None
    return presentation


def presentable_candidate(member, candidate_id):
    """The candidate as a user if they may still be shown to ``member``, else
    None. Checked again on every card and photo request: someone who withdrew
    photo-sharing consent, paused Connect, or blocked the member after the
    coach prepared the presentation is no longer shown."""
    if candidate_id is None:
        return None
    return (
        filter_catalogue_eligible(User.objects.filter(pk=candidate_id))
        .exclude(pk__in=hidden_encounter_user_ids(member))
        .annotate(_blocked=block_exists_subquery(member))
        .filter(_blocked=False)
        .select_related("crushprofile", "crush_connect_membership")
        .first()
    )


def is_presented_to(viewer, owner_user_id):
    """True while ``owner_user_id`` is on screen in a live presentation the
    viewer joined, and may still be shown to them. The photo endpoint asks
    this, so a card's photo can only be loaded during the call, for the
    person currently shown."""
    presentation = live_presentation_for(viewer)
    if not (
        presentation
        and presentation.joined_at
        and presentation.current_candidate_id == owner_user_id
    ):
        return False
    return presentable_candidate(viewer, owner_user_id) is not None


def candidate_cards(presentation):
    """The presented members with what the card shows, in order."""
    by_id = {
        u.pk: u
        for u in User.objects.filter(pk__in=presentation.candidate_ids).select_related(
            "crushprofile", "crush_connect_membership"
        )
    }
    return [by_id[pk] for pk in presentation.candidate_ids if pk in by_id]
