"""Exercise the Christmas beta's independent queues through member sign-up."""

from datetime import date, timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone
from django.utils.html import strip_tags

from crush_lu.models import (
    CrushProfile,
    EventRegistration,
    MeetupEvent,
    UserDataConsent,
)
from crush_lu.services.cache_beta import prepare_beta
from crush_lu.tests.test_cache_rehearsal import _make_user

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def walk(coach_user, settings, monkeypatch, mocker):
    monkeypatch.setenv("DJANGO_ENV", "production")
    settings.CRUSH_CACHE_ENABLED = False
    settings.RATELIMIT_ENABLE = False
    admin, _ = coach_user
    admin.is_superuser = True
    hunt, _ = prepare_beta(admin, timezone.now() + timedelta(days=7))
    # Only the test database simulates opening registration.
    MeetupEvent.objects.filter(pk=hunt.event_id).update(
        is_published=True,
        max_participants_m=4,
        max_participants_f=4,
        max_participants_nb=0,
    )
    hunt.refresh_from_db()
    mocker.patch("crush_lu.views_events.send_event_registration_confirmation")
    mocker.patch("crush_lu.views_events.send_event_cancellation_confirmation")
    mocker.patch("crush_lu.views_events.announce_waitlist_promotions")
    mocker.patch("crush_lu.notification_service.announce_waitlist_promotions")
    return hunt


def _member(name, gender):
    user = _make_user(name)
    CrushProfile.objects.create(
        user=user,
        gender=gender,
        date_of_birth=date(1995, 1, 1),
        verification_status="verified",
        is_approved=True,
        location="Luxembourg",
    )
    return user


def _assert_balanced(walk, confirmed):
    walk.refresh_from_db()
    assert walk.status == "draft"
    assert walk.teams.count() == 2
    assert set(walk.memberships.values_list("registration_id", flat=True)) == {
        r.pk for r in confirmed
    }
    for team in walk.teams.all():
        genders = team.members.values_list(
            "registration__user__crushprofile__gender", flat=True
        )
        assert sorted(genders) == ["F", "F", "M", "M"]


def test_independent_queues_and_automatic_teams(
    walk, client, django_capture_on_commit_callbacks, mocker
):
    send_mail = mocker.patch("crush_lu.email_helpers.send_domain_email", return_value=1)

    def register(gender, number, position=None):
        user = _member(f"walker{gender}{number}", gender)
        client.force_login(user)
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(
                f"/en/events/{walk.event_id}/register/", HTTP_HX_REQUEST="true"
            )
        assert response.status_code == 200
        reg = EventRegistration.objects.get(event=walk.event, user=user)
        assert reg.status == ("confirmed" if position is None else "waitlist")
        assert reg.get_waitlist_position() == position
        if position is not None:
            assert f"#{position}</p>" in response.content.decode()
            email = send_mail.call_args.kwargs
            assert email["recipient_list"] == [user.email]
            assert f"Your Waitlist Position: {position}" in strip_tags(
                email["html_message"]
            )
        return reg

    men = [register("M", n) for n in range(1, 5)]
    # The fifth man queues even while every women's place is still open.
    first_man = register("M", 5, position=1)
    women = [register("F", n) for n in range(1, 5)]
    _assert_balanced(walk, men + women)

    first_woman = register("F", 5, position=1)
    second_man = register("M", 6, position=2)
    second_woman = register("F", 6, position=2)
    _assert_balanced(walk, men + women)
    detail = client.get(f"/en/events/{walk.event_id}/")
    assert detail.status_code == 200
    assert "Women and men have separate waitlists." in detail.content.decode()
    assert "#2 · Places are offered in order" in detail.content.decode()

    # A member cancels. The man who joined the queue earlier keeps his rank.
    client.force_login(women[0].user)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(f"/en/events/{walk.event_id}/cancel/")
    assert response.status_code == 302
    for reg in (first_man, first_woman, second_man, second_woman):
        reg.refresh_from_db()
    assert first_woman.status == "confirmed"
    assert second_woman.get_waitlist_position() == 1
    assert first_man.get_waitlist_position() == 1
    assert second_man.get_waitlist_position() == 2
    _assert_balanced(walk, men + women[1:] + [first_woman])

    # The admin cancellation signal must use the same queues and rebuild teams.
    with django_capture_on_commit_callbacks(execute=True):
        men[0].status = "cancelled"
        men[0].save(update_fields=["status"])
    first_man.refresh_from_db()
    second_man.refresh_from_db()
    assert first_man.status == "confirmed"
    assert second_man.get_waitlist_position() == 1
    _assert_balanced(walk, men[1:] + women[1:] + [first_woman, first_man])


def test_no_cross_queue_promotion_even_with_an_unrelated_vacancy(
    walk, client, django_capture_on_commit_callbacks
):
    # Simulate another open seat, e.g. after a manual roster edit.
    man = _member("cancelling", "M")
    EventRegistration.objects.create(event=walk.event, user=man, status="confirmed")
    woman = EventRegistration.objects.create(
        event=walk.event, user=_member("waiting", "F"), status="waitlist"
    )
    client.force_login(man)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(f"/en/events/{walk.event_id}/cancel/")
    assert response.status_code == 302
    assert (
        EventRegistration.objects.get(event=walk.event, user=man).status == "cancelled"
    )
    woman.refresh_from_db()
    assert woman.status == "waitlist"


@pytest.mark.parametrize("reason", ["inactive", "banned", "banned_group", "unverified"])
def test_cache_promotion_rechecks_eligibility_before_offering_the_seat(
    walk, client, django_capture_on_commit_callbacks, reason
):
    leaving = _member("leaving", "F")
    EventRegistration.objects.create(event=walk.event, user=leaving, status="confirmed")
    first, other_pool, next_in_line = [
        EventRegistration.objects.create(
            event=walk.event, user=_member(name, gender), status="waitlist"
        )
        for name, gender in [("first", "F"), ("other", "M"), ("next", "F")]
    ]
    if reason == "inactive":
        first.user.is_active = False
        first.user.save(update_fields=["is_active"])
    elif reason == "banned":
        UserDataConsent.objects.filter(user=first.user).update(crushlu_banned=True)
    elif reason == "banned_group":
        first.user.groups.add(Group.objects.get_or_create(name="crushlu_banned")[0])
    else:
        CrushProfile.objects.filter(user=first.user).update(
            verification_status="pending"
        )

    client.force_login(leaving)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(f"/en/events/{walk.event_id}/cancel/")
    assert response.status_code == 302
    for row in (first, other_pool, next_in_line):
        row.refresh_from_db()
    assert first.status == other_pool.status == "waitlist"
    assert first.waitlist_promoted_at is None
    assert next_in_line.status == "confirmed"


@pytest.mark.parametrize("gender", ["", "NB", "O", "P"])
def test_profile_without_a_queue_cannot_join_by_posting_a_gender(walk, client, gender):
    user = _member("outside", gender)
    client.force_login(user)
    response = client.post(f"/en/events/{walk.event_id}/register/", {"gender": "F"})
    assert response.status_code == 302
    assert response.url == f"/en/events/{walk.event_id}/"
    assert not EventRegistration.objects.filter(event=walk.event, user=user).exists()
    assert CrushProfile.objects.get(user=user).gender == gender
