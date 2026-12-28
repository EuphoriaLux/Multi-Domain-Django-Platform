"""Run the Christmas walk through authenticated coach and player endpoints."""

from collections import Counter
from datetime import timedelta
from itertools import combinations

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import CacheTeamProgress
from crush_lu.services import cache_rotations
from crush_lu.services.cache_beta import prepare_beta
from crush_lu.tests.test_cache_gender_waitlists import _member
from crush_lu.tests.test_cache_rotations import position, url
from crush_lu.tests.test_crush_cache import _grant_consent

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def beta(settings, monkeypatch, coach_user, client):
    # A whole evening passes in seconds here. Without this, the requests of the
    # tests before it count towards the same players' limit per minute.
    cache.clear()
    monkeypatch.setenv("DJANGO_ENV", "production")
    settings.CRUSH_CACHE_ENABLED = False
    settings.RATELIMIT_ENABLE = False
    settings.CHANNEL_LAYERS = {}
    coach, _ = coach_user
    coach.is_superuser = True
    _grant_consent(coach)
    hunt, _ = prepare_beta(coach, timezone.now() + timedelta(days=7))
    MeetupEvent.objects.filter(pk=hunt.event_id).update(
        is_published=True,
        max_participants_f=4,
        max_participants_m=4,
        max_participants_nb=0,
    )
    hunt.refresh_from_db()
    for i, gender in enumerate("FFFFMMMM"):
        player = _member(f"walker-{i}", gender)
        player.first_name = f"Walker {i}"
        player.save(update_fields=["first_name"])
        EventRegistration.objects.create(
            user=player, event=hunt.event, status="confirmed"
        )
    assert cache_rotations.reconcile_balanced_teams(hunt.event_id)
    client.force_login(coach)
    return hunt


def _check_in(hunt, count):
    # Leave the absences on one original team, so six requires a new 3+3 split.
    ids = list(
        hunt.memberships.order_by(
            "team_id", "registration__user__crushprofile__gender", "pk"
        ).values_list("registration_id", flat=True)
    )
    EventRegistration.objects.filter(pk__in=ids[:count]).update(status="attended")
    return ids


def _preview(coach, hunt):
    response = coach.get(url(hunt, "coach_dashboard"))
    assert response.status_code == 200
    return response.context["checked_in_plan"]


def _phone(user):
    phone = Client()
    phone.force_login(user)
    return phone


def _check_round(coach, hunt, phones, names, number, total):
    dashboard = coach.get(url(hunt, "coach_state_api")).json()["rotation"]
    assert dashboard["phase"] == "round"
    assert dashboard["round"] == number
    assert dashboard["total_rounds"] == total
    assert dashboard["remaining_ms"] == 300_000
    pairs, solo = dashboard["pairs"], dashboard["solo"]
    assert len(pairs) == len(phones) // 2
    assert (solo is not None) == (len(phones) == 7)
    assert sorted("".join(pairs) + (solo or "")) == sorted(phones)

    for seat, phone in phones.items():
        state = phone.post(url(hunt, "rotation_sync")).json()
        assert state["seat"] == seat and state["phase"] == "round"
        assert state["round"] == number and state["total_rounds"] == total
        assert state["ends_ms"] - state["server_ms"] == dashboard["remaining_ms"]
        assert state["solo"] is (seat == solo)
        card = state["challenge"]
        assert (
            card["title"] and card["instructions"] and isinstance(card["cards"], list)
        )
        if seat == solo:
            assert state["partner"] is None
            assert card["title"] != dashboard["title"]
        else:
            other = next(pair.replace(seat, "") for pair in pairs if seat in pair)
            assert state["partner"] == {"seat": other, "name": names[other]}
            assert card["title"] == dashboard["title"]
    return pairs, solo, dashboard["title"]


@pytest.mark.parametrize(
    "count,sizes,markets",
    [
        (6, [3, 3], (2, 1, 1, 1)),
        (7, [4, 3], (2, 2, 2, 1)),
        (8, [4, 4], (2, 2, 2, 1)),
    ],
)
def test_four_markets_every_pair_once(beta, client, monkeypatch, count, sizes, markets):
    ids = _check_in(beta, count)
    plan = _preview(client, beta)
    assert plan["count"] == count and plan["can_start"]
    assert plan["team_sizes"] == sizes
    assert plan["rounds"] == sum(markets)
    assert plan["token"]
    assert set(plan["assignments"]) == set(ids[:count])
    assert client.get(url(beta, "coach_state_api")).json()["checked_in_count"] == count
    response = client.post(
        url(beta, "coach_start"), {"attendance_token": plan["token"]}
    )
    assert response.status_code == 302
    beta.refresh_from_db()
    assert beta.is_live
    roster = beta.rotation_roster
    assert {row[2] for row in roster} == set(ids[:count])
    assert {row[2]: row[0] for row in roster} == plan["assignments"]
    assert sorted(Counter(row[0] for row in roster).values(), reverse=True) == sizes
    for team in beta.teams.all():
        genders = Counter(
            team.members.values_list(
                "registration__user__crushprofile__gender", flat=True
            )
        )
        assert 1 <= genders["F"] <= 2 and 1 <= genders["M"] <= 2

    phones, names, leaders = {}, {}, {}
    for seat, (team, _, reg_id, user_id) in zip(
        "ABCDEFGH"[:count], roster, strict=True
    ):
        user = EventRegistration.objects.get(pk=reg_id, user_id=user_id).user
        phones[seat] = _phone(user)
        names[seat] = user.first_name
        leaders.setdefault(team, phones[seat])
    first, second = leaders.values()
    sync = url(beta, "rotation_sync")
    if count < 8:
        absent = EventRegistration.objects.get(pk=ids[count])
        assert absent.status == "confirmed"
        late_phone = _phone(absent.user)
        assert late_phone.post(sync).status_code == 404
        EventRegistration.objects.filter(pk=absent.pk).update(status="attended")
        assert late_phone.post(sync).status_code == 404
        assert position(late_phone, beta, beta.stations.first()).status_code == 404

    # Only the clock is simulated. Both teams send a GPS fix at every market.
    clock = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: clock)
    monkeypatch.setattr(cache_rotations, "now", lambda: clock)
    meetings, solos, titles = [], [], set()
    number = 0
    for station, rounds in zip(beta.ordered_stations(), markets, strict=True):
        assert position(first, beta, station).json()["arrived"]
        assert first.post(sync).json()["phase"] == "waiting"
        clock += timedelta(seconds=10)
        assert position(second, beta, station).json()["arrived"]
        for _ in range(rounds):
            number += 1
            change = first.post(sync).json()
            assert change["phase"] == "change" and change["round"] == number
            assert change["ends_ms"] is None
            clock += timedelta(seconds=60)
            second.post(sync, {"start_round": number})
            pairs, solo, title = _check_round(
                client, beta, phones, names, number, sum(markets)
            )
            titles.add(title)
            meetings.extend(tuple(sorted(pair)) for pair in pairs)
            if solo:
                solos.append(solo)
            clock += timedelta(seconds=299)
            assert second.post(sync).json()["phase"] == "round"
            clock += timedelta(seconds=1)

        expected = "leave" if station.order < 4 else "finale"
        dashboard = client.get(url(beta, "coach_state_api")).json()["rotation"]
        assert dashboard["phase"] == expected
        assert CacheTeamProgress.objects.filter(current_station=station).count() == 2
        if expected == "leave":
            assert second.post(sync).json()["phase"] == "leave"
            expected = "navigate"
        for phone in (first, second):
            state = phone.post(sync, {"leave_station": station.pk}).json()
            assert state["phase"] == expected
            if expected == "navigate":
                assert (
                    state["station"] == station.order + 1 and not state["arrived_teams"]
                )

    assert sorted(meetings) == list(combinations(phones, 2))
    assert len(titles) == sum(markets)
    assert sorted(solos) == (list(phones) if count == 7 else [])
    assert first.post(sync, {"answer": "smile"}).json()["solved"]
    assert second.post(sync).json()["phase"] == "finished"
    assert (
        CacheTeamProgress.objects.filter(team__hunt=beta, is_finished=True).count() == 2
    )


@pytest.mark.parametrize("count", [0, 5])
def test_too_few_checked_in_cannot_start(beta, client, count):
    _check_in(beta, count)
    plan = _preview(client, beta)
    assert plan["count"] == count and not plan["can_start"]
    client.post(url(beta, "coach_start"), {"attendance_token": plan.get("token") or ""})
    beta.refresh_from_db()
    assert beta.status == "draft" and beta.rotation_roster is None
    assert not CacheTeamProgress.objects.filter(team__hunt=beta).exists()


@pytest.mark.parametrize(
    "reason", ["missing", "extra_check_in", "swap", "unpublished", "mode_changed"]
)
def test_start_requires_the_current_attendance_preview(beta, client, reason):
    ids = _check_in(beta, 7)
    plan = _preview(client, beta)
    assert plan["can_start"]
    before = list(
        beta.memberships.order_by("pk").values_list("registration_id", "team_id")
    )
    data = {"attendance_token": plan["token"]}
    if reason == "missing":
        data.clear()
    elif reason == "unpublished":
        MeetupEvent.objects.filter(pk=beta.event_id).update(is_published=False)
    elif reason == "mode_changed":
        MeetupEvent.objects.filter(pk=beta.event_id).update(
            max_participants_f=None, max_participants_m=None, max_participants_nb=None
        )
    else:
        EventRegistration.objects.filter(pk=ids[7]).update(status="attended")
        if reason == "swap":
            EventRegistration.objects.filter(pk=ids[6]).update(status="confirmed")
    result = client.post(url(beta, "coach_start"), data)
    assert result.status_code == (404 if reason == "unpublished" else 302)
    beta.refresh_from_db()
    assert beta.status == "draft" and beta.rotation_roster is None
    assert not CacheTeamProgress.objects.filter(team__hunt=beta).exists()
    assert (
        list(beta.memberships.order_by("pk").values_list("registration_id", "team_id"))
        == before
    )
