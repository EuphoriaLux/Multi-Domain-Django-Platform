"""The booking page asks for the gender where the event needs it.

An event with places per gender refuses a booking without one. The page did not
show the question, so a member with no gender on the profile could not book and
saw no reason.
"""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.models import CrushProfile, EventRegistration, MeetupEvent
from crush_lu.models.profiles import UserDataConsent

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

QUESTION = 'name="gender"'
MISSING = "Please select your gender to register for this event."


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    cache.clear()


@pytest.fixture
def member():
    user = get_user_model().objects.create_user(
        username="lea@example.com", email="lea@example.com", password="x"
    )
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    return user


@pytest.fixture
def client(member):
    client = Client()
    client.force_login(member)
    return client


def _event(**extra):
    start = timezone.now() + timedelta(days=7)
    return MeetupEvent.objects.create(
        title="Quiz Night",
        description="Bring friends.",
        event_type="quiz_night",
        date_time=start,
        registration_deadline=start - timedelta(days=1),
        location="Luxembourg",
        max_participants=12,
        is_published=True,
        profile_requirement="none",
        **extra,
    )


def _balanced():
    return _event(max_participants_m=4, max_participants_f=4, max_participants_nb=4)


def _profile(user, gender=""):
    return CrushProfile.objects.create(
        user=user,
        gender=gender,
        date_of_birth="1990-01-01",
        verification_status="verified",
    )


@pytest.mark.parametrize("has_profile", [True, False])
def test_a_member_without_a_gender_is_asked_and_can_book(member, client, has_profile):
    if has_profile:
        _profile(member)
    url = f"/en/events/{_balanced().pk}/register/"
    answers = {} if has_profile else {"age_confirmation": "on"}

    assert QUESTION in client.get(url).content.decode()

    # Not answered: the page says so.
    refused = client.post(url, answers).content.decode()
    assert QUESTION in refused
    assert MISSING in refused
    assert not EventRegistration.objects.exists()

    client.post(url, {**answers, "gender": "F"})
    assert EventRegistration.objects.get(user=member).status == "confirmed"
    assert CrushProfile.objects.get(user=member).gender == "F"


def test_nobody_else_is_asked(member, client):
    _profile(member, gender="F")
    assert (
        QUESTION
        not in client.get(f"/en/events/{_balanced().pk}/register/").content.decode()
    )

    CrushProfile.objects.filter(user=member).update(gender="")
    assert (
        QUESTION
        not in client.get(f"/en/events/{_event().pk}/register/").content.decode()
    )
