"""The activity vote and the presentation round in the member app:
``/api/app/v1/events/<id>/voting/`` and ``…/presentations/``.

The rules are the website's (``views_voting``, ``services.event_voting``). The
app asks every few seconds, like the website's pages.
"""

from functools import wraps

from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from .api_member_app import _error, _refused, member_get, member_post
from .decorators import ratelimit
from .models import (
    EventActivityVote,
    EventRegistration,
    EventVotingSession,
    GlobalActivityOption,
    PresentationQueue,
    PresentationRating,
)
from .services.event_voting import conclude_voting, presenter_name, record_votes

PRESENTATION_SECONDS = 90
CATEGORIES = [kind for kind, _label in GlobalActivityOption.ACTIVITY_TYPE_CHOICES]


def _registration(request, event_id):
    return get_object_or_404(
        EventRegistration.objects.select_related("event"),
        event_id=event_id,
        event__enable_activity_voting=True,
        user=request.user,
        status__in=("confirmed", "attended"),
    )


# --------------------------------------------------------------------------
# The vote
# --------------------------------------------------------------------------


def _voting_json(registration):
    event = registration.event
    checked_in = registration.status == "attended"
    session, _created = EventVotingSession.objects.get_or_create(event=event)
    conclude_voting(session)
    has_queue = PresentationQueue.objects.filter(event=event).exists()
    if session.is_voting_open:
        kind = "open"
        seconds = session.time_remaining
    elif session.has_concluded or has_queue:
        kind = "closed"
        seconds = 0
    else:
        # 0 when it is late: a coach has yet to open the vote.
        kind = "waiting"
        seconds = max(0, session.time_until_start)

    winners = (
        {session.winning_presentation_style_id, session.winning_speed_dating_twist_id}
        if kind == "closed"
        else set()
    )
    choices = {}
    for option_id, category in EventActivityVote.objects.filter(
        event=event, user=registration.user
    ).values_list("selected_option_id", "selected_option__activity_type"):
        # Newest first.
        choices.setdefault(category, option_id)
    options = {category: [] for category in CATEGORIES}
    for option in (
        GlobalActivityOption.objects.filter(is_active=True)
        .annotate(
            votes=Count("eventactivityvote", filter=Q(eventactivityvote__event=event))
        )
        .order_by("sort_order")
    ):
        options[option.activity_type].append(
            {
                "id": option.pk,
                "name": option.get_display_name(),
                "text": option.get_description(),
                "isSkip": option.activity_variant == "skip_presentations",
                "isWinner": option.pk in winners,
                # How the room votes is for those who are in it.
                "votes": option.votes if checked_in else None,
            }
        )
    return {
        "title": event.title,
        "kind": kind,
        "secondsLeft": int(seconds),
        "minutes": int(
            (session.voting_end_time - session.voting_start_time).total_seconds() // 60
        ),
        "checkedIn": checked_in,
        "voters": session.total_votes,
        "categories": [
            {
                "kind": category,
                "choice": choices.get(category),
                "options": options[category],
            }
            for category in CATEGORIES
        ],
        "skipsPresentations": kind == "closed" and session.presentations_skipped,
        "presentationsPath": (
            reverse("crush_lu:event_presentations", args=[event.pk])
            if kind == "closed" and has_queue and checked_in
            else None
        ),
    }


@member_get
@ratelimit(key="user", rate="60/m", method="GET")
def voting(request, event_id):
    return JsonResponse(_voting_json(_registration(request, event_id)))


@member_post
@ratelimit(key="user", rate="30/m", method="POST")
def vote(request, data, event_id):
    """``{"options": [1, 5]}``: one of each category."""
    registration = _registration(request, event_id)
    if registration.status != "attended":
        return _refused(
            "not_checked_in",
            _(
                "You need to check in at the event before you can vote. Please find your coach to get checked in!"
            ),
        )
    session = get_object_or_404(EventVotingSession, event=registration.event)
    if not session.is_voting_open:
        return _refused(
            "voting_closed", _("Voting is not currently open for this event.")
        )
    ids = data.get("options")
    if not isinstance(ids, list) or not all(type(pk) is int for pk in ids):
        return _error("invalid_request", 400)
    options = GlobalActivityOption.objects.filter(is_active=True, pk__in=ids)
    if sorted(option.activity_type for option in options) != sorted(CATEGORIES):
        return _error("invalid_choice", 400)
    record_votes(registration, options)
    return JsonResponse(_voting_json(registration))


# --------------------------------------------------------------------------
# The presentation round
# --------------------------------------------------------------------------


def _presenter_json(queued, rater):
    user = queued.user
    profile = getattr(user, "crushprofile", None)
    seconds = PRESENTATION_SECONDS
    if queued.started_at:
        elapsed = (timezone.now() - queued.started_at).total_seconds()
        seconds = max(0, int(PRESENTATION_SECONDS - elapsed))
    return {
        "id": user.pk,
        "name": presenter_name(user),
        "isMe": user == rater,
        "secondsLeft": seconds,
        # The member's own first impression; nobody else ever sees it.
        "liked": PresentationRating.objects.filter(
            event=queued.event, presenter=user, rater=rater
        )
        .values_list("is_positive", flat=True)
        .first(),
        "vibe": (profile.get_event_vibe_display() if profile else "") or None,
        "askMeAbout": (
            [str(interest.label) for interest in profile.ask_me_about_interests]
            if profile
            else []
        ),
        "qualities": (
            [str(trait.label) for trait in profile.qualities.all()[:5]]
            if profile
            else []
        ),
    }


def _presentations_json(registration):
    event = registration.event
    session = get_object_or_404(EventVotingSession, event=event)
    queue = PresentationQueue.objects.filter(event=event).select_related(
        "user__crushprofile"
    )
    statuses = list(queue.values_list("status", flat=True))
    done = statuses.count("completed")
    # In the order of the queue; an event has one at a time.
    presenting = queue.filter(status="presenting").first()
    following = queue.filter(status="waiting").first()
    if presenting:
        kind = "presenting"
    elif statuses and done == len(statuses):
        kind = "finished"
    elif session.presentations_skipped:
        kind = "skipped"
    else:
        kind = "waiting"
    style = session.winning_presentation_style
    return {
        "title": event.title,
        "kind": kind,
        "done": done,
        "total": len(statuses),
        "style": (
            {"name": style.get_display_name(), "text": style.get_description()}
            if style
            else None
        ),
        "presenter": (
            _presenter_json(presenting, registration.user) if presenting else None
        ),
        "next": presenter_name(following.user) if presenting and following else None,
    }


def _for_checked_in(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        registration = _registration(request, kwargs.pop("event_id"))
        if registration.status != "attended":
            return _refused(
                "not_checked_in",
                _(
                    "You need to check in at the event before you can view presentations. Please find your coach to get checked in!"
                ),
            )
        return view(registration, *args, **kwargs)

    return wrapper


@member_get
@ratelimit(key="user", rate="60/m", method="GET")
@_for_checked_in
def presentations(registration):
    return JsonResponse(_presentations_json(registration))


@member_post
@ratelimit(key="user", rate="60/m", method="POST")
@_for_checked_in
def impression(registration, data):
    """``{"presenter": 7, "liked": true}``, also just after they have finished."""
    presenter, liked = data.get("presenter"), data.get("liked")
    if type(presenter) is not int or type(liked) is not bool:
        return _error("invalid_request", 400)
    if (
        presenter == registration.user_id
        or not PresentationQueue.objects.filter(
            event=registration.event,
            user_id=presenter,
            status__in=("presenting", "completed"),
        ).exists()
    ):
        raise Http404
    PresentationRating.objects.update_or_create(
        event=registration.event,
        presenter_id=presenter,
        rater=registration.user,
        defaults={"is_positive": liked},
    )
    return JsonResponse(_presentations_json(registration))
