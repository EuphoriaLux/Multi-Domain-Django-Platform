"""The evening itself in the member app: what a checked-in member can join.

The website shows these as buttons on the event page, the ticket and the
dashboard. The app gets them as a label and a path, and opens the path as its
own screen where it has one, else as a page.

The live quiz (``/api/app/v1/events/<id>/quiz/``) runs over the website's
WebSocket ``ws/quiz/<id>/`` (``consumers.QuizConsumer``): the app sends the same
session cookie. This endpoint adds what the page (``quiz_live_view``) has in its
HTML, and the member's seat, which both ask for again whenever it may have
changed.
"""

from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from .api_member_app import _event_json, member_get


def evening_actions(request, event, registration):
    """The buttons for a checked-in member on ``event_detail.html``."""
    from .services.cache_access import show_entry
    from .services.event_lobby import (
        CTA_ENTER_LIVE,
        CTA_ENTER_RECAP,
        CTA_FINISH_CONNECT,
        lobby_cta,
    )

    if registration is None or registration.status != "attended":
        return []
    actions = []

    def add(label, name, query=""):
        actions.append(
            {
                "label": label,
                "path": reverse(f"crush_lu:{name}", args=[event.pk]) + query,
            }
        )

    lobby = lobby_cta(request.user, event, registration=registration)
    if lobby == CTA_ENTER_LIVE:
        add(_("Event Lobby is live"), "event_lobby")
    elif lobby == CTA_ENTER_RECAP:
        add(_("Confirm who you met"), "event_lobby")
    elif lobby == CTA_FINISH_CONNECT:
        actions.append(
            {
                "label": _("Finish Crush Connect to join the Event Lobby"),
                "path": reverse("crush_lu:crush_connect_onboarding")
                + f"?event_id={event.pk}",
            }
        )
    if event.quiz_join_available:
        add(
            _("Join Quiz") if event.uses_quiz_scoring else _("Join the evening"),
            "quiz_live",
        )
    if event.cache_join_available and show_entry(request, event, registration):
        add(_("Join the Hunt"), "cache_lobby")
    if event.enable_activity_voting and event.end_time >= timezone.now():
        add(_("Access Voting Lobby"), "event_voting_lobby")
    if event.connections_open:
        add(_("View Attendees & Connections"), "event_attendees")
    return actions


def evenings_json(request, registrations):
    """The dashboard's strip: attended events that still offer something."""
    evenings = []
    for registration in registrations:
        event = registration.event
        actions = evening_actions(request, event, registration)
        if actions:
            evenings.append(
                {
                    "event": _event_json(request, event, registration),
                    "isLive": event.is_live,
                    "actions": actions,
                }
            )
    return evenings


@member_get
def quiz(request, event_id):
    from .api_quiz import seat_of
    from .views_quiz import quiz_for_guest

    live = quiz_for_guest(request.user, event_id)
    return JsonResponse(
        {
            "title": live.event.title,
            "status": live.status,
            # Teams at tables, who move after each round.
            "tables": live.event.uses_table_rotation,
            "scoring": live.event.uses_quiz_scoring,
            "socketPath": f"/ws/quiz/{live.pk}/",
            "seat": seat_of(live, request.user),
        }
    )
