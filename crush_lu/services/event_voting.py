"""The activity vote of an event and the presentation round it leads to.

Shared by the website's pages (``views_voting``), its polling API
(``api_views``) and the member app (``api_member_app_voting``).
"""

from django.db import transaction
from django.db.models import F

from crush_lu.models import EventActivityVote, EventRegistration, EventVotingSession


def record_votes(registration, options):
    """Vote for ``options``, at most one per category; a later vote replaces the
    earlier one. Returns whether any of them is the first in its category.
    """
    event, user = registration.event, registration.user
    with transaction.atomic():
        # Lock the registration row (unique per event+user) to serialize
        # concurrent submissions from the same user. Locking EventActivityVote
        # itself is insufficient: on the first vote no row exists, so nothing
        # is locked and two concurrent creates can both succeed with different
        # selected_options (unique_together includes selected_option).
        EventRegistration.objects.select_for_update().get(pk=registration.pk)
        votes = EventActivityVote.objects.filter(event=event, user=user)
        if not votes.exists():
            # total_votes counts unique voters (the percentage denominator of
            # the results), so voting in both categories must not count twice.
            EventVotingSession.objects.filter(event=event).update(
                total_votes=F("total_votes") + 1
            )
        is_first = False
        for option in options:
            vote = votes.filter(
                selected_option__activity_type=option.activity_type
            ).first()
            if vote is None:
                is_first = True
                vote = EventActivityVote(event=event, user=user)
            vote.selected_option = option
            vote.save()
    return is_first


def conclude_voting(session):
    """Name the winners and draw the order of the presentations once the voting
    window has closed by itself. Whoever looks first does it; the lock keeps the
    others, who all look in the same second, from drawing another order.

    A coach who ends the vote early has done it already (``end_voting``).
    """
    if session.winning_presentation_style_id or not session.has_ended:
        return
    with transaction.atomic():
        locked = EventVotingSession.objects.select_for_update().get(pk=session.pk)
        if not locked.winning_presentation_style_id:
            locked.calculate_winner()
            locked.initialize_presentation_queue()
            locked.save()
    session.refresh_from_db()


def presenter_name(user):
    profile = getattr(user, "crushprofile", None)
    return (profile.display_name if profile else "") or user.first_name or "Anonymous"
