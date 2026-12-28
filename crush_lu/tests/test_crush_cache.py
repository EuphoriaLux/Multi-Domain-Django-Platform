"""Tests for the Crush Cache scavenger hunt (geo, models, views, flows)."""

import json
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from crush_lu.geo import bearing_deg, haversine_m
from crush_lu.management.commands.seed_crush_cache import PRESETS as SEED_PRESETS
from crush_lu.models import CrushCoach, EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import (
    CacheChallenge,
    CacheChallengeAttempt,
    CacheHunt,
    CacheStation,
    CacheStationAttempt,
    CacheTeam,
    CacheTeamMember,
    CacheTeamProgress,
)

# Gëlle Fra and Pont Adolphe, Luxembourg City — ~280 m apart
GELLE_FRA = (49.60972, 6.12917)
PONT_ADOLPHE = (49.60750, 6.12722)


def _grant_consent(user):
    """Grant GDPR consent + verified email (mirrors test_quiz.py)."""
    from allauth.account.models import EmailAddress
    from crush_lu.models.profiles import UserDataConsent

    consent, _ = UserDataConsent.objects.get_or_create(user=user)
    consent.crushlu_consent_given = True
    consent.save()
    if user.email:
        EmailAddress.objects.update_or_create(
            user=user,
            email=user.email,
            defaults={"verified": True, "primary": True},
        )


# ============================================================================
# FIXTURES
# ============================================================================


@pytest.fixture(autouse=True)
def cache_enabled(settings):
    settings.CRUSH_CACHE_ENABLED = True
    # Match the urlconf the domain middleware picks for the test host, so
    # reverse() and the routed request agree (same pattern as test_events.py)
    settings.ROOT_URLCONF = "azureproject.urls_crush"


@pytest.fixture(autouse=True)
def _isolate_ratelimit_counters():
    """LocMem cache outlives the per-test DB rollback while SQLite reuses
    primary keys across tests — without this, @ratelimit counters keyed on
    user_<pk> leak between tests in the same worker."""
    from django.core.cache import cache

    cache.clear()
    yield


@pytest.fixture
def player(db):
    user = User.objects.create_user(
        username="cacheplayer@test.com",
        email="cacheplayer@test.com",
        password="testpass123",
    )
    _grant_consent(user)
    return user


@pytest.fixture
def teammate(db):
    user = User.objects.create_user(
        username="cachemate@test.com",
        email="cachemate@test.com",
        password="testpass123",
    )
    _grant_consent(user)
    return user


@pytest.fixture
def coach_user(db):
    user = User.objects.create_user(
        username="cachecoach@test.com",
        email="cachecoach@test.com",
        password="testpass123",
        is_staff=True,
    )
    _grant_consent(user)
    CrushCoach.objects.create(
        user=user,
        bio="Hunt master",
        specializations="Scavenger hunts",
        is_active=True,
    )
    return user


@pytest.fixture
def hunt(db, coach_user):
    event = MeetupEvent.objects.create(
        title="City Hunt Night",
        description="Crush Cache through the city",
        event_type="crush_cache",
        date_time=timezone.now() + timedelta(hours=1),
        location="Luxembourg City",
        address="1 Place d'Armes",
        max_participants=30,
        registration_deadline=timezone.now() + timedelta(minutes=30),
        is_published=True,
    )
    return CacheHunt.objects.create(
        event=event,
        title="Old Town Hunt",
        status="draft",
        created_by=coach_user,
        team_size_max=2,
    )


@pytest.fixture
def stations(hunt):
    s1 = CacheStation.objects.create(
        hunt=hunt,
        order=1,
        name="Gëlle Fra",
        unlock_mode="gps",
        latitude=GELLE_FRA[0],
        longitude=GELLE_FRA[1],
        radius_meters=25,
    )
    s2 = CacheStation.objects.create(
        hunt=hunt,
        order=2,
        name="Pont Adolphe",
        unlock_mode="none",
    )
    CacheChallenge.objects.create(
        station=s1,
        challenge_order=1,
        challenge_type="riddle",
        question="What is golden and watches over the city?",
        correct_answer="Gelle Fra",
        alternative_answers=["golden lady"],
        points_awarded=100,
        hint_1="She stands on an obelisk.",
        hint_1_cost=20,
    )
    CacheChallenge.objects.create(
        station=s2,
        challenge_order=1,
        challenge_type="open_text",
        question="Which river does the bridge cross?",
        correct_answer="Petrusse",
        points_awarded=50,
    )
    return [s1, s2]


@pytest.fixture
def registration(hunt, player):
    return EventRegistration.objects.create(
        event=hunt.event, user=player, status="attended"
    )


@pytest.fixture
def team(hunt, registration):
    team = CacheTeam.objects.create(hunt=hunt, name="Team Test", join_code="ABC234")
    CacheTeamMember.objects.create(hunt=hunt, team=team, registration=registration)
    return team


def _start_hunt(hunt):
    hunt.status = "live"
    hunt.started_at = timezone.now()
    hunt.save()
    for t in hunt.teams.all():
        CacheTeamProgress.objects.get_or_create(
            team=t,
            defaults={
                "current_station": hunt.stations.order_by("order").first(),
                "started_at": timezone.now(),
            },
        )


# ============================================================================
# GEO MATH
# ============================================================================


class TestGeo:
    def test_haversine_known_distance(self):
        d = haversine_m(*GELLE_FRA, *PONT_ADOLPHE)
        assert 230 <= d <= 330  # ~280 m as the crow flies

    def test_haversine_zero(self):
        assert haversine_m(*GELLE_FRA, *GELLE_FRA) == pytest.approx(0)

    def test_haversine_accepts_decimals(self):
        from decimal import Decimal

        d = haversine_m(Decimal("49.60972"), Decimal("6.12917"), *PONT_ADOLPHE)
        assert 230 <= d <= 330

    def test_bearing_range(self):
        b = bearing_deg(*GELLE_FRA, *PONT_ADOLPHE)
        assert 0 <= b < 360
        # Pont Adolphe is southwest of the Gëlle Fra
        assert 180 <= b <= 270


# ============================================================================
# MODELS
# ============================================================================


class TestCheckAnswer:
    def _challenge(self, **kwargs):
        return CacheChallenge(
            question="q", correct_answer=kwargs.pop("correct", "Answer"), **kwargs
        )

    def test_exact_and_normalized(self):
        c = self._challenge()
        assert c.check_answer("Answer")
        assert c.check_answer("  answer  ")
        assert not c.check_answer("wrong")

    def test_alternatives(self):
        c = self._challenge(alternative_answers=["Alt One", "alt two"])
        assert c.check_answer("ALT ONE")
        assert c.check_answer("alt two")

    def test_blank_accepts_everything(self):
        c = self._challenge(correct="")
        assert c.check_answer("anything at all")

    def test_accent_folding(self):
        """Players shouldn't lose points over accents they can't type
        outdoors: Pétrusse == petrusse, Gëlle == gelle."""
        c = self._challenge(correct="Pétrusse")
        assert c.check_answer("petrusse")
        assert c.check_answer("PÉTRUSSE")
        c = self._challenge(correct="Gelle Fra")
        assert c.check_answer("Gëlle Fra")

    def test_accents_fold_in_alternatives(self):
        c = self._challenge(correct="x", alternative_answers=["Vallée de la Pétrusse"])
        assert c.check_answer("vallee de la petrusse")

    def test_inner_whitespace_collapsed(self):
        c = self._challenge(correct="Gelle  Fra")
        assert c.check_answer("gelle fra")
        assert c.check_answer("  gelle   fra ")


@pytest.mark.django_db
class TestModels:
    def test_unlock_state_derivation(self, hunt, stations, team):
        attempt = CacheStationAttempt.objects.create(team=team, station=stations[0])
        assert not attempt.is_unlocked  # gps mode, not arrived
        attempt.arrived_at = timezone.now()
        assert attempt.is_unlocked

        stations[0].unlock_mode = "gps_qr"
        attempt.station = stations[0]
        assert not attempt.is_unlocked  # arrived but not scanned
        attempt.scanned_at = timezone.now()
        assert attempt.is_unlocked

    def test_one_team_per_hunt_constraint(self, hunt, registration, team):
        other = CacheTeam.objects.create(hunt=hunt, name="Other", join_code="XYZ789")
        from django.db import IntegrityError

        with pytest.raises(IntegrityError):
            CacheTeamMember.objects.create(
                hunt=hunt, team=other, registration=registration
            )

    def test_leaderboard_ordering(self, hunt, stations, team, teammate):
        reg2 = EventRegistration.objects.create(
            event=hunt.event, user=teammate, status="attended"
        )
        team2 = CacheTeam.objects.create(hunt=hunt, name="Speedy", join_code="QQQ222")
        CacheTeamMember.objects.create(hunt=hunt, team=team2, registration=reg2)

        now = timezone.now()
        CacheTeamProgress.objects.create(team=team, total_points=100)
        CacheTeamProgress.objects.create(
            team=team2, total_points=100, is_finished=True, finished_at=now
        )

        board = hunt.get_leaderboard()
        # Equal points: the finished team ranks first
        assert board[0]["team_id"] == team2.id
        assert board[0]["rank"] == 1
        assert board[1]["team_id"] == team.id

    def test_readiness_check_flags_missing_coords(self, hunt, stations):
        stations[0].latitude = None
        stations[0].longitude = None
        stations[0].save()
        checks = {c["label"]: c["ok"] for c in hunt.readiness_check()}
        assert not checks["GPS coordinates"]


# ============================================================================
# FEATURE FLAG + ACCESS
# ============================================================================


@pytest.mark.django_db
class TestAccess:
    def test_flag_off_404s(self, client, hunt, player, settings):
        settings.CRUSH_CACHE_ENABLED = False
        client.force_login(player)
        url = reverse("crush_lu:cache_lobby", args=[hunt.event_id])
        assert client.get(url).status_code == 404

    def test_lobby_requires_login(self, client, hunt):
        url = reverse("crush_lu:cache_lobby", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 302

    def test_lobby_renders_for_registered_user(
        self, client, hunt, registration, player
    ):
        client.force_login(player)
        url = reverse("crush_lu:cache_lobby", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 200
        assert b"Old Town Hunt" in response.content

    def test_position_api_rejects_non_member(self, client, hunt, registration, player):
        client.force_login(player)
        url = reverse("crush_lu:cache_position_api", args=[hunt.event_id])
        response = client.post(
            url,
            json.dumps({"lat": 49.6, "lng": 6.1, "accuracy": 10}),
            content_type="application/json",
        )
        assert response.status_code == 403

    def test_coach_dashboard_blocks_non_coach(self, client, hunt, registration, player):
        client.force_login(player)
        url = reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 302  # redirected to dashboard


# ============================================================================
# TEAM JOINING
# ============================================================================


@pytest.mark.django_db
class TestTeams:
    def test_create_team(self, client, hunt, registration, player):
        client.force_login(player)
        url = reverse("crush_lu:cache_join_team", args=[hunt.event_id])
        response = client.post(url, {"team_name": "The Finders"})
        assert response.status_code == 302
        team = hunt.teams.get(name="The Finders")
        assert team.members.filter(registration=registration).exists()

    def test_join_by_code(self, client, hunt, team, teammate):
        EventRegistration.objects.create(
            event=hunt.event, user=teammate, status="confirmed"
        )
        client.force_login(teammate)
        url = reverse("crush_lu:cache_join_team", args=[hunt.event_id])
        response = client.post(url, {"join_code": "abc234"})  # case-insensitive
        assert response.status_code == 302
        assert team.members.count() == 2

    def test_join_full_team(self, client, hunt, team, teammate):
        # team_size_max is 2; fill the second slot first
        filler = User.objects.create_user(
            username="filler@test.com", email="filler@test.com", password="x"
        )
        _grant_consent(filler)
        reg_f = EventRegistration.objects.create(
            event=hunt.event, user=filler, status="confirmed"
        )
        CacheTeamMember.objects.create(hunt=hunt, team=team, registration=reg_f)

        EventRegistration.objects.create(
            event=hunt.event, user=teammate, status="confirmed"
        )
        client.force_login(teammate)
        url = reverse("crush_lu:cache_join_team", args=[hunt.event_id])
        client.post(url, {"join_code": "ABC234"})
        assert team.members.count() == 2  # unchanged

    def test_unregistered_cannot_join(self, client, hunt, teammate):
        client.force_login(teammate)
        url = reverse("crush_lu:cache_join_team", args=[hunt.event_id])
        client.post(url, {"team_name": "Ghosts"})
        assert not hunt.teams.filter(name="Ghosts").exists()

    def test_leave_locked_once_live(self, client, hunt, stations, team, player):
        _start_hunt(hunt)
        client.force_login(player)
        url = reverse("crush_lu:cache_leave_team", args=[hunt.event_id])
        client.post(url)
        assert team.members.count() == 1  # still in


# ============================================================================
# GPS POSITION / ARRIVAL
# ============================================================================


@pytest.mark.django_db
class TestPosition:
    def _post(self, client, hunt, lat, lng, accuracy=10):
        url = reverse("crush_lu:cache_position_api", args=[hunt.event_id])
        return client.post(
            url,
            json.dumps({"lat": lat, "lng": lng, "accuracy": accuracy}),
            content_type="application/json",
        )

    def test_far_away_not_arrived(self, client, hunt, stations, team, player):
        _start_hunt(hunt)
        client.force_login(player)
        response = self._post(client, hunt, *PONT_ADOLPHE)  # ~280 m away
        data = response.json()
        assert data["ok"] and not data["arrived"]
        attempt = CacheStationAttempt.objects.get(team=team, station=stations[0])
        assert attempt.arrived_at is None

    def test_nearby_sets_arrival_once(self, client, hunt, stations, team, player):
        _start_hunt(hunt)
        client.force_login(player)
        response = self._post(client, hunt, *GELLE_FRA)
        data = response.json()
        assert data["arrived"] and data["unlocked"]
        attempt = CacheStationAttempt.objects.get(team=team, station=stations[0])
        first_arrival = attempt.arrived_at
        assert first_arrival is not None

        # Idempotent: a second fix doesn't move the timestamp
        self._post(client, hunt, *GELLE_FRA)
        attempt.refresh_from_db()
        assert attempt.arrived_at == first_arrival

    def test_junk_accuracy_rejected(self, client, hunt, stations, team, player):
        _start_hunt(hunt)
        client.force_login(player)
        response = self._post(client, hunt, *GELLE_FRA, accuracy=5000)
        data = response.json()
        assert data["ok"] and not data["accepted"]
        attempt = CacheStationAttempt.objects.filter(
            team=team, station=stations[0]
        ).first()
        assert attempt is None or attempt.arrived_at is None

    def test_accuracy_cannot_fake_proximity(self, client, hunt, stations, team, player):
        _start_hunt(hunt)
        client.force_login(player)
        # ~280 m away with claimed 150 m accuracy: tolerance caps at 25+50=75 m
        response = self._post(client, hunt, *PONT_ADOLPHE, accuracy=150)
        assert not response.json()["arrived"]

    def test_updates_progress_position(self, client, hunt, stations, team, player):
        _start_hunt(hunt)
        client.force_login(player)
        self._post(client, hunt, *PONT_ADOLPHE)
        progress = CacheTeamProgress.objects.get(team=team)
        assert progress.last_lat is not None
        assert progress.last_position_at is not None

    def test_rate_limited_returns_json_429(self, client, hunt, stations, team, player):
        """The 61st fix within a minute gets the API's own JSON 429, never
        django-ratelimit's HTML 403. cache-play.js keys its behavior on the
        error code — a body it can't parse used to permanently stop the GPS
        watch mid-hunt (distance frozen under a live compass)."""
        _start_hunt(hunt)
        client.force_login(player)

        for _ in range(60):
            response = self._post(client, hunt, *PONT_ADOLPHE)
            assert response.status_code == 200
        response = self._post(client, hunt, *PONT_ADOLPHE)
        assert response.status_code == 429
        assert response.json() == {"ok": False, "error": "rate_limited"}


# ============================================================================
# QR SCANNING
# ============================================================================


@pytest.mark.django_db
class TestQRScan:
    def test_scan_current_station(self, client, hunt, stations, team, player):
        stations[0].unlock_mode = "qr"
        stations[0].save()
        _start_hunt(hunt)
        client.force_login(player)
        url = reverse("crush_lu:cache_qr_scan", args=[stations[0].qr_token])
        response = client.get(url)
        assert response.status_code == 302
        attempt = CacheStationAttempt.objects.get(team=team, station=stations[0])
        assert attempt.scanned_at is not None

    def test_scan_wrong_station_rejected(self, client, hunt, stations, team, player):
        _start_hunt(hunt)  # current station is stations[0]
        client.force_login(player)
        url = reverse("crush_lu:cache_qr_scan", args=[stations[1].qr_token])
        response = client.get(url)
        assert response.status_code == 302
        assert not CacheStationAttempt.objects.filter(
            team=team, station=stations[1], scanned_at__isnull=False
        ).exists()

    def test_scan_before_start_rejected(self, client, hunt, stations, team, player):
        client.force_login(player)
        url = reverse("crush_lu:cache_qr_scan", args=[stations[0].qr_token])
        client.get(url)
        assert not CacheStationAttempt.objects.filter(
            team=team, station=stations[0], scanned_at__isnull=False
        ).exists()

    def test_rescan_shows_info_message(self, client, hunt, stations, team, player):
        """A second scan of the current station is acknowledged, not silent."""
        stations[0].unlock_mode = "qr"
        stations[0].save()
        _start_hunt(hunt)
        client.force_login(player)
        url = reverse("crush_lu:cache_qr_scan", args=[stations[0].qr_token])
        client.get(url)
        response = client.get(url, follow=True)

        from django.contrib.messages import constants as msg_constants

        levels = [m.level for m in response.context["messages"]]
        assert msg_constants.INFO in levels

    def test_gps_qr_requires_both(self, client, hunt, stations, team, player):
        stations[0].unlock_mode = "gps_qr"
        stations[0].save()
        _start_hunt(hunt)
        client.force_login(player)
        client.get(reverse("crush_lu:cache_qr_scan", args=[stations[0].qr_token]))
        attempt = CacheStationAttempt.objects.get(team=team, station=stations[0])
        assert attempt.scanned_at is not None
        assert not attempt.is_unlocked  # still needs GPS arrival


# ============================================================================
# MANUAL CODE ENTRY (scanner fallback)
# ============================================================================


@pytest.mark.django_db
class TestManualCode:
    def _post_code(self, client, hunt, code, **kwargs):
        url = reverse("crush_lu:cache_manual_code", args=[hunt.event_id])
        return client.post(url, {"code": code}, **kwargs)

    def test_codes_generated_from_join_alphabet(self, hunt, stations):
        from crush_lu.models.crush_cache import JOIN_CODE_ALPHABET

        for station in stations:
            assert len(station.manual_code) == 6
            assert all(ch in JOIN_CODE_ALPHABET for ch in station.manual_code)
        assert stations[0].manual_code != stations[1].manual_code

    def test_manual_code_records_scan(self, client, hunt, stations, team, player):
        stations[0].unlock_mode = "qr"
        stations[0].save()
        _start_hunt(hunt)
        client.force_login(player)
        # Lowercase input must work — players type in a hurry
        response = self._post_code(client, hunt, stations[0].manual_code.lower())
        assert response.status_code == 302
        assert reverse("crush_lu:cache_play", args=[hunt.event_id]) in response.url
        attempt = CacheStationAttempt.objects.get(team=team, station=stations[0])
        assert attempt.scanned_at is not None

    def test_unknown_code_returns_to_scanner_with_error(
        self, client, hunt, stations, team, player
    ):
        _start_hunt(hunt)
        client.force_login(player)
        response = self._post_code(client, hunt, "XXXXXX", follow=True)

        from django.contrib.messages import constants as msg_constants

        assert (
            reverse("crush_lu:cache_scanner", args=[hunt.event_id])
            in [r[0] for r in response.redirect_chain][0]
        )
        levels = [m.level for m in response.context["messages"]]
        assert msg_constants.ERROR in levels

    def test_other_hunts_code_rejected(self, client, hunt, stations, team, player):
        other_event = MeetupEvent.objects.create(
            title="Other Hunt Night",
            event_type="crush_cache",
            date_time=timezone.now() + timedelta(hours=1),
            registration_deadline=timezone.now() + timedelta(minutes=30),
            location="Esch",
            is_published=True,
        )
        other_hunt = CacheHunt.objects.create(
            event=other_event, title="Other", created_by=hunt.created_by
        )
        other_station = CacheStation.objects.create(
            hunt=other_hunt, order=1, name="Elsewhere", unlock_mode="qr"
        )
        _start_hunt(hunt)
        client.force_login(player)
        self._post_code(client, hunt, other_station.manual_code)
        assert not CacheStationAttempt.objects.filter(
            team=team, station=other_station
        ).exists()

    def test_pasted_uuid_and_url_still_work(self, client, hunt, stations, team, player):
        stations[0].unlock_mode = "qr"
        stations[0].save()
        _start_hunt(hunt)
        client.force_login(player)
        response = self._post_code(
            client, hunt, f"https://crush.lu/cache/qr/{stations[0].qr_token}/"
        )
        assert response.status_code == 302
        attempt = CacheStationAttempt.objects.get(team=team, station=stations[0])
        assert attempt.scanned_at is not None

    def test_wrong_station_code_redirects_to_play(
        self, client, hunt, stations, team, player
    ):
        _start_hunt(hunt)  # current station is stations[0]
        client.force_login(player)
        response = self._post_code(client, hunt, stations[1].manual_code)
        assert reverse("crush_lu:cache_play", args=[hunt.event_id]) in response.url
        assert not CacheStationAttempt.objects.filter(
            team=team, station=stations[1], scanned_at__isnull=False
        ).exists()

    def test_requires_membership(self, client, hunt, stations, registration, player):
        # Registered but not in a team
        _start_hunt(hunt)
        client.force_login(player)
        response = self._post_code(client, hunt, stations[0].manual_code)
        assert reverse("crush_lu:cache_lobby", args=[hunt.event_id]) in response.url

    def test_qr_sheet_generates_with_codes(self, hunt, stations):
        pytest.importorskip("reportlab")
        pytest.importorskip("qrcode")
        from crush_lu.qr_utils import generate_cache_station_sheet

        stations[0].unlock_mode = "qr"
        stations[0].save()
        pdf = generate_cache_station_sheet([stations[0]])
        assert pdf[:4] == b"%PDF"

    def test_regenerate_tokens_also_rotates_manual_codes(self, hunt, stations):
        # The admin action's promise is "printed sheets are now invalid" —
        # sheets carry the typeable fallback too, so it must rotate as well.
        from crush_lu.admin.crush_cache import regenerate_cache_qr_tokens

        old = {s.pk: (s.qr_token, s.manual_code) for s in stations}
        request = RequestFactory().post("/")
        request.session = {}
        request._messages = FallbackStorage(request)
        regenerate_cache_qr_tokens(None, request, CacheHunt.objects.filter(pk=hunt.pk))
        for station in CacheStation.objects.filter(hunt=hunt):
            old_token, old_code = old[station.pk]
            assert station.qr_token != old_token
            assert station.manual_code != old_code
            assert station.manual_code  # regenerated, not left blank


# ============================================================================
# ANSWERING & PROGRESSION
# ============================================================================


@pytest.mark.django_db
class TestAnswering:
    def _unlock_station_one(self, hunt, stations, team):
        _start_hunt(hunt)
        attempt, _ = CacheStationAttempt.objects.get_or_create(
            team=team, station=stations[0]
        )
        attempt.arrived_at = timezone.now()
        attempt.save()
        return attempt

    def _answer(self, client, hunt, challenge, answer):
        url = reverse("crush_lu:cache_answer_api", args=[hunt.event_id, challenge.id])
        return client.post(url, {"answer": answer})

    def test_wrong_answer_no_points(self, client, hunt, stations, team, player):
        attempt = self._unlock_station_one(hunt, stations, team)
        challenge = stations[0].challenges.first()
        client.force_login(player)
        self._answer(client, hunt, challenge, "wrong guess")

        ca = CacheChallengeAttempt.objects.get(
            station_attempt=attempt, challenge=challenge
        )
        assert not ca.is_correct
        assert ca.attempts_count == 1
        assert CacheTeamProgress.objects.get(team=team).total_points == 0

    def test_correct_answer_awards_and_advances(
        self, client, hunt, stations, team, player
    ):
        attempt = self._unlock_station_one(hunt, stations, team)
        challenge = stations[0].challenges.first()
        client.force_login(player)
        response = self._answer(client, hunt, challenge, "golden lady")
        assert response.status_code == 200

        ca = CacheChallengeAttempt.objects.get(
            station_attempt=attempt, challenge=challenge
        )
        assert ca.is_correct and ca.points_earned == 100
        attempt.refresh_from_db()
        assert attempt.completed_at is not None
        progress = CacheTeamProgress.objects.get(team=team)
        assert progress.total_points == 100
        assert progress.current_station_id == stations[1].id

    def test_double_submit_scores_once(self, client, hunt, stations, team, player):
        self._unlock_station_one(hunt, stations, team)
        challenge = stations[0].challenges.first()
        client.force_login(player)
        self._answer(client, hunt, challenge, "Gelle Fra")
        self._answer(client, hunt, challenge, "Gelle Fra")

        assert (
            CacheChallengeAttempt.objects.filter(
                station_attempt__team=team, challenge=challenge
            ).count()
            == 1
        )
        assert CacheTeamProgress.objects.get(team=team).total_points == 100

    def test_hint_costs_deducted(self, client, hunt, stations, team, player):
        self._unlock_station_one(hunt, stations, team)
        challenge = stations[0].challenges.first()
        client.force_login(player)

        hint_url = reverse(
            "crush_lu:cache_hint_api", args=[hunt.event_id, challenge.id, 1]
        )
        client.post(hint_url)
        self._answer(client, hunt, challenge, "Gelle Fra")

        ca = CacheChallengeAttempt.objects.get(challenge=challenge)
        assert ca.hints_used == [1]
        assert ca.points_earned == 80  # 100 - 20 hint cost
        assert CacheTeamProgress.objects.get(team=team).total_points == 80

    def test_locked_station_rejects_answers(self, client, hunt, stations, team, player):
        _start_hunt(hunt)  # station 1 is GPS-locked, no arrival yet
        challenge = stations[0].challenges.first()
        client.force_login(player)
        self._answer(client, hunt, challenge, "Gelle Fra")
        assert not CacheChallengeAttempt.objects.filter(
            challenge=challenge, is_correct=True
        ).exists()

    def test_finishing_last_station(self, client, hunt, stations, team, player):
        self._unlock_station_one(hunt, stations, team)
        client.force_login(player)
        self._answer(client, hunt, stations[0].challenges.first(), "Gelle Fra")
        # Station 2 has unlock_mode="none" — answer directly
        self._answer(client, hunt, stations[1].challenges.first(), "petrusse")

        progress = CacheTeamProgress.objects.get(team=team)
        assert progress.is_finished
        assert progress.finished_at is not None
        assert progress.current_station is None
        assert progress.total_points == 150

        board = hunt.get_leaderboard()
        assert board[0]["team_id"] == team.id and board[0]["is_finished"]

    def test_station_complete_renders_celebration(
        self, client, hunt, stations, team, player
    ):
        """Completing a station returns an in-flow celebration (with the
        completion message and a Continue link) instead of HX-Refresh."""
        stations[0].completion_message = "The golden lady salutes you!"
        stations[0].save()
        self._unlock_station_one(hunt, stations, team)
        challenge = stations[0].challenges.first()
        client.force_login(player)

        response = self._answer(client, hunt, challenge, "Gelle Fra")
        assert response.status_code == 200
        assert "HX-Refresh" not in response.headers
        content = response.content.decode()
        assert "The golden lady salutes you!" in content
        assert "+100" in content  # points earned at the station
        # The marker cache-play.js uses to suspend GPS navigation while
        # the celebration is on screen — without it the next position
        # POST reloads right over the card.
        assert 'id="cache-celebration"' in content

    def test_hunt_complete_renders_results_link(
        self, client, hunt, stations, team, player
    ):
        self._unlock_station_one(hunt, stations, team)
        client.force_login(player)
        self._answer(client, hunt, stations[0].challenges.first(), "Gelle Fra")
        response = self._answer(
            client, hunt, stations[1].challenges.first(), "petrusse"
        )
        content = response.content.decode()
        assert "Hunt complete!" in content
        assert reverse("crush_lu:cache_play", args=[hunt.event_id]) in content

    def test_correct_midstation_answer_flashes_success(
        self, client, hunt, stations, team, player
    ):
        """A correct answer that doesn't finish the station shows the
        success flash and the next challenge."""
        CacheChallenge.objects.create(
            station=stations[0],
            challenge_order=2,
            challenge_type="open_text",
            question="Second question here?",
            correct_answer="second",
            points_awarded=50,
        )
        self._unlock_station_one(hunt, stations, team)
        client.force_login(player)
        response = self._answer(
            client, hunt, stations[0].challenges.first(), "Gelle Fra"
        )
        content = response.content.decode()
        assert "Correct!" in content
        assert "Second question here?" in content

    def test_wrong_answer_preserves_typed_text(
        self, client, hunt, stations, team, player
    ):
        self._unlock_station_one(hunt, stations, team)
        challenge = stations[0].challenges.first()
        client.force_login(player)
        response = self._answer(client, hunt, challenge, "golden woman")
        content = response.content.decode()
        assert "Not quite" in content
        assert 'value="golden woman"' in content

    def test_answer_api_rate_limited(self, client, hunt, stations, team, player):
        """Multiple-choice must not be brute-forceable: the 21st POST within a
        minute is refused before scoring. The form swaps #play-content and HTMX
        ignores a bare 429, so the refusal re-renders the panel with a visible
        notice instead of the button silently going dead."""
        attempt = self._unlock_station_one(hunt, stations, team)
        challenge = stations[0].challenges.first()
        client.force_login(player)

        for _ in range(20):
            response = self._answer(client, hunt, challenge, "wrong guess")
            assert response.status_code == 200
        response = self._answer(client, hunt, challenge, "wrong guess")
        assert response.status_code == 200
        # The swappable panel, carrying the throttle notice — not a bare 429.
        assert b'id="play-content"' in response.content
        assert b"Too many attempts" in response.content

        ca = CacheChallengeAttempt.objects.get(
            station_attempt=attempt, challenge=challenge
        )
        assert ca.attempts_count == 20  # the throttled POST didn't count

    def test_stale_form_after_advance(self, client, hunt, stations, team, player):
        """Answering a challenge from a station the team already left is a no-op."""
        self._unlock_station_one(hunt, stations, team)
        challenge = stations[0].challenges.first()
        client.force_login(player)
        self._answer(client, hunt, challenge, "Gelle Fra")  # advances to station 2

        # Re-post the same (now stale) challenge with a wrong answer
        self._answer(client, hunt, challenge, "whatever")
        ca = CacheChallengeAttempt.objects.get(challenge=challenge)
        assert ca.is_correct and ca.attempts_count == 1  # untouched


# ============================================================================
# PLAY VIEW STATES
# ============================================================================


@pytest.mark.django_db
class TestPlayView:
    def test_redirects_to_lobby_without_team(self, client, hunt, registration, player):
        client.force_login(player)
        url = reverse("crush_lu:cache_play", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 302
        assert reverse("crush_lu:cache_lobby", args=[hunt.event_id]) in response.url

    def test_play_renders_navigate_state(self, client, hunt, stations, team, player):
        _start_hunt(hunt)
        client.force_login(player)
        response = client.get(reverse("crush_lu:cache_play", args=[hunt.event_id]))
        assert response.status_code == 200
        assert "Gëlle Fra".encode() in response.content

    def test_gps_navigation_requires_sound_gesture_before_tracking(
        self, client, hunt, stations, team, player
    ):
        _start_hunt(hunt)
        client.force_login(player)
        response = client.get(reverse("crush_lu:cache_play", args=[hunt.event_id]))
        content = response.content.decode()

        assert 'x-show="showSoundPrompt"' in content
        assert 'x-on:click="enableSoundAndTracking"' in content
        assert "Enable sound & start tracking" in content
        assert 'x-show="showGpsReadout"' in content

    def test_map_mode_exposes_coords_compass_does_not(
        self, client, hunt, stations, team, player
    ):
        _start_hunt(hunt)
        client.force_login(player)
        url = reverse("crush_lu:cache_play", args=[hunt.event_id])

        response = client.get(url)  # navigation_mode defaults to "map"
        assert b"data-target-lat" in response.content

        hunt.navigation_mode = "compass"
        hunt.save()
        response = client.get(url)
        assert b"data-target-lat" not in response.content

    def test_finish_screen_when_done(self, client, hunt, stations, team, player):
        _start_hunt(hunt)
        progress = CacheTeamProgress.objects.get(team=team)
        progress.is_finished = True
        progress.finished_at = timezone.now()
        progress.current_station = None
        progress.total_points = 150
        progress.save()
        client.force_login(player)
        response = client.get(reverse("crush_lu:cache_play", args=[hunt.event_id]))
        assert response.status_code == 200
        assert b"150" in response.content
        # The leaderboard only feeds the finish screen (dropped from the
        # play/HTMX context) — make sure it still arrives here.
        assert b"Rank #" in response.content
        # Hunt still live: the standings poll must seed its baseline from
        # the rendered state, or a change in the first 30s is swallowed.
        assert b'id="cache-state-snapshot"' in response.content

    def test_finish_screen_after_hunt_finished_has_no_poll(
        self, client, hunt, stations, team, player
    ):
        _start_hunt(hunt)
        progress = CacheTeamProgress.objects.get(team=team)
        progress.is_finished = True
        progress.finished_at = timezone.now()
        progress.current_station = None
        progress.save()
        hunt.status = "finished"
        hunt.save(update_fields=["status"])
        client.force_login(player)
        response = client.get(reverse("crush_lu:cache_play", args=[hunt.event_id]))
        assert response.status_code == 200
        # Standings are final — no snapshot, no poll.
        assert b'id="cache-state-snapshot"' not in response.content


# ============================================================================
# COACH FLOWS
# ============================================================================


@pytest.mark.django_db
class TestCoach:
    def test_dashboard_renders(self, client, hunt, stations, team, coach_user):
        client.force_login(coach_user)
        url = reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 200
        assert b"Old Town Hunt" in response.content

    def test_live_dashboard_actions_use_the_confirm_sheet(
        self, client, hunt, stations, team, coach_user
    ):
        # #1058: no inline onsubmit confirm(); the forms carry data-confirm.
        _start_hunt(hunt)
        client.force_login(coach_user)
        url = reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])
        html = client.get(url).content.decode()
        assert "return confirm(" not in html
        assert 'data-confirm="Finish the hunt for all teams?"' in html
        assert 'data-confirm-label="Finish Hunt"' in html
        assert 'data-confirm="Place all unassigned attendees into new teams?"' in html
        assert 'data-confirm-label="Auto-form teams"' in html

    def test_start_initializes_progress(self, client, hunt, stations, team, coach_user):
        client.force_login(coach_user)
        url = reverse("crush_lu:cache_coach_start", args=[hunt.event_id])
        client.post(url)
        hunt.refresh_from_db()
        assert hunt.status == "live" and hunt.started_at is not None
        progress = CacheTeamProgress.objects.get(team=team)
        assert progress.current_station_id == stations[0].id

    def test_cannot_start_twice(self, client, hunt, stations, team, coach_user):
        _start_hunt(hunt)
        started_at = hunt.started_at
        client.force_login(coach_user)
        client.post(reverse("crush_lu:cache_coach_start", args=[hunt.event_id]))
        hunt.refresh_from_db()
        assert hunt.status == "live" and hunt.started_at == started_at

    def test_finish(self, client, hunt, stations, team, coach_user):
        _start_hunt(hunt)
        client.force_login(coach_user)
        client.post(reverse("crush_lu:cache_coach_finish", args=[hunt.event_id]))
        hunt.refresh_from_db()
        assert hunt.status == "finished" and hunt.finished_at is not None

    def test_auto_teams(self, client, hunt, stations, coach_user):
        for i in range(5):
            user = User.objects.create_user(
                username=f"attendee{i}@test.com",
                email=f"attendee{i}@test.com",
                password="x",
            )
            _grant_consent(user)
            EventRegistration.objects.create(
                event=hunt.event, user=user, status="attended"
            )
        client.force_login(coach_user)
        client.post(reverse("crush_lu:cache_coach_auto_teams", args=[hunt.event_id]))

        # 5 attendees, team_size_max=2 → 3 teams
        assert hunt.teams.count() == 3
        assert CacheTeamMember.objects.filter(hunt=hunt).count() == 5
        for t in hunt.teams.all():
            assert t.members.count() <= hunt.team_size_max

    def test_coach_event_detail_links_to_cache_control(
        self, client, hunt, coach_user, settings
    ):
        """The coach event page must surface the Crush Cache dashboard —
        it was previously reachable only by typing the URL."""
        client.force_login(coach_user)
        url = reverse("crush_lu:coach_event_detail", args=[hunt.event_id])
        cache_url = reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])

        response = client.get(url)
        assert response.status_code == 200
        assert cache_url.encode() in response.content

        settings.CRUSH_CACHE_ENABLED = False
        response = client.get(url)
        assert cache_url.encode() not in response.content

    def test_coach_event_detail_hides_cache_control_from_unassigned_coach(
        self, client, hunt
    ):
        """An active coach who neither created the hunt nor is assigned to
        the event gets bounced by cache_coach_dashboard — don't render a
        dead link for them."""
        other = User.objects.create_user(
            username="othercoach@test.com",
            email="othercoach@test.com",
            password="testpass123",
            is_staff=True,
        )
        _grant_consent(other)
        CrushCoach.objects.create(
            user=other,
            bio="Other coach",
            specializations="Events",
            is_active=True,
        )
        client.force_login(other)
        response = client.get(
            reverse("crush_lu:coach_event_detail", args=[hunt.event_id])
        )
        assert response.status_code == 200
        cache_url = reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])
        assert cache_url.encode() not in response.content

    def test_qr_sheet_requires_coach(self, client, hunt, stations, team, player):
        client.force_login(player)
        url = reverse("crush_lu:cache_coach_qr_sheet", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 302
        assert reverse("crush_lu:dashboard") in response.url

    def test_qr_sheet_without_qr_stations_redirects(
        self, client, hunt, stations, coach_user
    ):
        # Fixture stations are gps + none — nothing to print
        client.force_login(coach_user)
        url = reverse("crush_lu:cache_coach_qr_sheet", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 302
        assert (
            reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])
            in response.url
        )

    def test_qr_sheet_downloads_pdf(self, client, hunt, stations, coach_user):
        pytest.importorskip("reportlab")
        pytest.importorskip("qrcode")
        stations[0].unlock_mode = "qr"
        stations[0].save()
        client.force_login(coach_user)
        url = reverse("crush_lu:cache_coach_qr_sheet", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"

    def test_qr_sheet_uses_request_host(
        self, client, hunt, stations, coach_user, monkeypatch
    ):
        """A sheet printed from a test slot or localhost must encode that
        host in its QR URLs, not production crush.lu."""
        pytest.importorskip("reportlab")
        pytest.importorskip("qrcode")
        import crush_lu.qr_utils as qr_utils

        stations[0].unlock_mode = "qr"
        stations[0].save()
        seen = []
        real = qr_utils.generate_cache_qr_url

        def spy(token, domain="crush.lu"):
            seen.append(domain)
            return real(token, domain=domain)

        monkeypatch.setattr(qr_utils, "generate_cache_qr_url", spy)
        client.force_login(coach_user)
        url = reverse("crush_lu:cache_coach_qr_sheet", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 200
        assert seen and all(d == "testserver" for d in seen)

    def test_coach_state_api(self, client, hunt, stations, team, coach_user):
        _start_hunt(hunt)
        client.force_login(coach_user)
        response = client.get(
            reverse("crush_lu:cache_coach_state_api", args=[hunt.event_id])
        )
        data = response.json()
        assert data["ok"] and data["status"] == "live"
        assert len(data["leaderboard"]) == 1
        assert len(data["positions"]) == 1


# ============================================================================
# CODEX REVIEW REGRESSIONS (PR #610)
# ============================================================================


@pytest.mark.django_db
class TestReviewFixes:
    def test_self_join_disabled_blocks_code_join(self, client, hunt, team, teammate):
        """allow_self_join=False must gate join-by-code, not just creation."""
        hunt.allow_self_join = False
        hunt.save()
        EventRegistration.objects.create(
            event=hunt.event, user=teammate, status="confirmed"
        )
        client.force_login(teammate)
        url = reverse("crush_lu:cache_join_team", args=[hunt.event_id])
        client.post(url, {"join_code": "ABC234"})
        assert team.members.count() == 1  # roster unchanged
        client.post(url, {"team_name": "Rogues"})
        assert not hunt.teams.filter(name="Rogues").exists()

    def test_cancelled_registration_loses_access(
        self, client, hunt, stations, team, registration, player
    ):
        """Cancelling the event registration revokes gameplay access."""
        _start_hunt(hunt)
        registration.status = "cancelled"
        registration.save()
        client.force_login(player)

        response = client.get(reverse("crush_lu:cache_play", args=[hunt.event_id]))
        assert response.status_code == 302
        assert reverse("crush_lu:cache_lobby", args=[hunt.event_id]) in response.url

        response = client.post(
            reverse("crush_lu:cache_position_api", args=[hunt.event_id]),
            json.dumps({"lat": GELLE_FRA[0], "lng": GELLE_FRA[1], "accuracy": 10}),
            content_type="application/json",
        )
        assert response.status_code == 403

    def test_unrelated_coach_denied(self, client, hunt, stations, team):
        """An active coach who neither created the hunt nor is assigned to
        the event cannot view the dashboard or start the hunt."""
        other = User.objects.create_user(
            username="othercoach@test.com",
            email="othercoach@test.com",
            password="x",
            is_staff=True,
        )
        _grant_consent(other)
        CrushCoach.objects.create(
            user=other, bio="b", specializations="s", is_active=True
        )
        client.force_login(other)

        response = client.get(
            reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])
        )
        assert response.status_code == 302

        client.post(reverse("crush_lu:cache_coach_start", args=[hunt.event_id]))
        hunt.refresh_from_db()
        assert hunt.status == "draft"

        response = client.get(
            reverse("crush_lu:cache_coach_state_api", args=[hunt.event_id])
        )
        assert response.status_code == 403

    def test_start_blocked_by_blocking_readiness(
        self, client, hunt, stations, team, coach_user
    ):
        """Starting is refused while a GPS station has no coordinates."""
        stations[0].latitude = None
        stations[0].longitude = None
        stations[0].save()
        client.force_login(coach_user)
        client.post(reverse("crush_lu:cache_coach_start", args=[hunt.event_id]))
        hunt.refresh_from_db()
        assert hunt.status == "draft"

        stations[0].latitude = GELLE_FRA[0]
        stations[0].longitude = GELLE_FRA[1]
        stations[0].save()
        client.post(reverse("crush_lu:cache_coach_start", args=[hunt.event_id]))
        hunt.refresh_from_db()
        assert hunt.status == "live"

    def test_start_allowed_with_zero_teams(self, client, hunt, stations, coach_user):
        """Teams/registrations checks are non-blocking — they may form after
        start (progress rows are created lazily)."""
        client.force_login(coach_user)
        client.post(reverse("crush_lu:cache_coach_start", args=[hunt.event_id]))
        hunt.refresh_from_db()
        assert hunt.status == "live"

    def test_serialized_leaderboard_is_json_safe(self, hunt, stations, team):
        """Regression: raw datetimes crashed the channel-layer broadcast the
        moment the first team finished."""
        CacheTeamProgress.objects.create(
            team=team,
            total_points=150,
            is_finished=True,
            finished_at=timezone.now(),
        )
        payload = hunt.get_serialized_leaderboard()
        json.dumps(payload)  # must not raise
        assert payload[0]["finished_at"] is not None


@pytest.mark.django_db
class TestGeminiReviewFixes:
    def test_admin_readiness_display_on_add(self):
        from crush_lu.admin.crush_cache import CacheHuntAdmin
        from django.contrib.admin.sites import AdminSite

        admin_site = AdminSite()
        model_admin = CacheHuntAdmin(CacheHunt, admin_site)
        res = model_admin.readiness_check_display(None)
        assert "saving" in str(res)

    def test_capacity_check_ignores_cancelled(self, client, hunt, team, teammate):
        # Hunt max size is 2. Currently, team has 1 member (player).
        # Add teammate as a second member:
        EventRegistration.objects.create(
            event=hunt.event, user=teammate, status="confirmed"
        )
        client.force_login(teammate)
        url = reverse("crush_lu:cache_join_team", args=[hunt.event_id])
        client.post(url, {"join_code": team.join_code})
        assert team.member_count() == 2

        # A third user tries to join, should fail because team is full:
        third_user = User.objects.create_user(
            username="third@test.com", email="third@test.com", password="x"
        )
        _grant_consent(third_user)
        EventRegistration.objects.create(
            event=hunt.event, user=third_user, status="confirmed"
        )
        client.force_login(third_user)
        response = client.post(url, {"join_code": team.join_code})
        assert team.member_count() == 2

        # Cancel the second member's registration:
        reg_teammate = EventRegistration.objects.get(event=hunt.event, user=teammate)
        reg_teammate.status = "cancelled"
        reg_teammate.save()
        assert team.member_count() == 1

        # Now the third user tries to join again, should succeed!
        client.force_login(third_user)
        response = client.post(url, {"join_code": team.join_code})
        assert response.status_code == 302
        assert team.member_count() == 2

    def test_leave_team_blocked_on_allow_self_join_false(
        self, client, hunt, team, player
    ):
        hunt.allow_self_join = False
        hunt.save()
        client.force_login(player)
        url = reverse("crush_lu:cache_leave_team", args=[hunt.event_id])
        response = client.post(url)
        assert response.status_code == 302
        assert team.member_count() == 1  # Still in the team

    def test_position_api_not_live_or_finished(self, client, hunt, team, player):
        client.force_login(player)
        url = reverse("crush_lu:cache_position_api", args=[hunt.event_id])

        # 1. Hunt is draft (not live) -> should fail
        response = client.post(
            url,
            json.dumps({"lat": GELLE_FRA[0], "lng": GELLE_FRA[1], "accuracy": 10}),
            content_type="application/json",
        )
        assert response.status_code == 403

        # Start hunt, make team finished
        _start_hunt(hunt)
        progress = CacheTeamProgress.objects.get(team=team)
        progress.is_finished = True
        progress.save()

        # 2. Team is finished -> should fail
        response = client.post(
            url,
            json.dumps({"lat": GELLE_FRA[0], "lng": GELLE_FRA[1], "accuracy": 10}),
            content_type="application/json",
        )
        assert response.status_code == 403

    def test_lobby_redirects_finished(self, client, hunt, team, player):
        hunt.status = "finished"
        hunt.save()
        client.force_login(player)
        url = reverse("crush_lu:cache_lobby", args=[hunt.event_id])
        response = client.get(url)
        assert response.status_code == 302
        assert reverse("crush_lu:cache_play", args=[hunt.event_id]) in response.url

    def test_non_coach_creator_can_manage(self, client, hunt, stations, team):
        # Creator is coach_user by default. Let's create a staff user who is NOT a coach.
        creator = User.objects.create_user(
            username="creator@test.com",
            email="creator@test.com",
            password="x",
            is_staff=True,
        )
        _grant_consent(creator)
        hunt.created_by = creator
        hunt.save()

        client.force_login(creator)
        response = client.get(
            reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])
        )
        assert response.status_code == 200

        response = client.post(
            reverse("crush_lu:cache_coach_start", args=[hunt.event_id])
        )
        assert response.status_code == 302
        hunt.refresh_from_db()
        assert hunt.status == "live"

    def test_cache_join_available_requires_hunt(self, db):
        event = MeetupEvent.objects.create(
            title="Temp Hunt",
            event_type="crush_cache",
            date_time=timezone.now() + timedelta(hours=1),
            registration_deadline=timezone.now() + timedelta(minutes=30),
            location="Luxembourg City",
            is_published=True,
        )
        assert event.cache_join_available is False

        # Create hunt
        creator = User.objects.create_user(
            username="temp_creator@test.com",
            email="temp_creator@test.com",
            password="x",
            is_staff=True,
        )
        CacheHunt.objects.create(event=event, title="Temp Hunt", created_by=creator)
        assert event.cache_join_available is True


@pytest.mark.django_db
class TestCodexReviewFixes:
    """Regression coverage for Codex review findings on PR #616."""

    def test_reregistration_after_cancel_does_not_exceed_capacity(
        self, client, hunt, team, teammate
    ):
        """A cancelled member who re-registers must not silently reactivate
        their old team membership and push the team over ``team_size_max``.

        Repro: full team (cap 2) -> a member cancels, so the active-only
        ``member_count()`` frees the slot -> a replacement takes it -> the
        original re-registers, reusing their cancelled EventRegistration row.
        Their stale CacheTeamMember must be cleared so the team stays at
        capacity instead of ballooning to 3.
        """
        from datetime import date

        from crush_lu.models import CrushProfile

        # The `team` fixture already holds `player` (attended). Cap is 2.
        # event.profile_requirement defaults to "completed", so give the
        # teammate a verified profile so event_register accepts the re-signup.
        CrushProfile.objects.create(
            user=teammate,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            verification_status="verified",
            is_approved=True,
            is_active=True,
        )

        # Teammate had joined, then cancelled — the membership row lingers.
        cancelled = EventRegistration.objects.create(
            event=hunt.event, user=teammate, status="cancelled"
        )
        CacheTeamMember.objects.create(hunt=hunt, team=team, registration=cancelled)

        # A replacement claimed the freed slot; the team is full again.
        replacement = User.objects.create_user(
            username="replace@test.com", email="replace@test.com", password="x"
        )
        _grant_consent(replacement)
        reg_replacement = EventRegistration.objects.create(
            event=hunt.event, user=replacement, status="confirmed"
        )
        CacheTeamMember.objects.create(
            hunt=hunt, team=team, registration=reg_replacement
        )
        assert team.member_count() == 2  # player + replacement

        # The original teammate re-registers: reuses the cancelled row.
        client.force_login(teammate)
        response = client.post(
            reverse("crush_lu:event_register", args=[hunt.event_id]), {}
        )
        assert response.status_code == 302
        cancelled.refresh_from_db()
        assert cancelled.status == "confirmed"  # re-registration itself succeeded

        # ...but the stale hunt membership was cleared: the team holds at
        # capacity and the re-registered user is no longer on it (they re-join
        # afresh, subject to the capacity check).
        assert team.member_count() == 2
        assert not CacheTeamMember.objects.filter(
            hunt=hunt, registration__user=teammate
        ).exists()


@pytest.mark.django_db
class TestQrUnlockMessaging:
    def test_scan_before_arrival_does_not_claim_unlocked(
        self, client, hunt, team, player
    ):
        """Scanning a gps_qr station before arriving records the scan but must
        NOT claim the station is unlocked — GPS arrival is still required."""
        station = CacheStation.objects.create(
            hunt=hunt,
            order=1,
            name="Grand Ducal Palace",
            unlock_mode="gps_qr",
            latitude="49.610600",
            longitude="6.131900",
            radius_meters=40,
        )
        _start_hunt(hunt)  # hunt live + progress parked at this first station
        client.force_login(player)

        url = reverse("crush_lu:cache_qr_scan", args=[station.qr_token])
        response = client.get(url, follow=True)

        attempt = CacheStationAttempt.objects.get(team=team, station=station)
        assert attempt.scanned_at is not None  # the scan is recorded
        assert attempt.is_unlocked is False  # ...but still locked (not arrived)

        from django.contrib.messages import constants as msg_constants

        levels = [m.level for m in response.context["messages"]]
        assert msg_constants.SUCCESS not in levels  # must not say "unlocked!"
        assert msg_constants.INFO in levels  # nudge to reach the location


# ============================================================================
# COACH EVENT DETAIL — Crush Cache Control card gating
# ============================================================================


@pytest.mark.django_db
class TestCoachEventDetailCacheCard:
    """The Event Control grid's Crush Cache card must only render when the
    coach can actually open the dashboard: a CacheHunt row exists (the view
    404s without one) and _can_manage_hunt allows this coach."""

    def _detail(self, client, event):
        return client.get(reverse("crush_lu:coach_event_detail", args=[event.id]))

    def _dashboard_url(self, event):
        return reverse("crush_lu:cache_coach_dashboard", args=[event.id])

    def test_card_shown_to_hunt_creator(self, client, hunt, coach_user):
        client.force_login(coach_user)
        response = self._detail(client, hunt.event)
        assert response.status_code == 200
        assert self._dashboard_url(hunt.event).encode() in response.content

    def test_card_hidden_when_hunt_missing(self, client, coach_user):
        # Event type already switched to crush_cache, but no CacheHunt yet —
        # the dashboard would 404.
        event = MeetupEvent.objects.create(
            title="Huntless Cache Night",
            event_type="crush_cache",
            date_time=timezone.now() + timedelta(hours=1),
            registration_deadline=timezone.now() + timedelta(minutes=30),
            location="Luxembourg City",
            is_published=True,
        )
        client.force_login(coach_user)
        response = self._detail(client, event)
        assert response.status_code == 200
        assert self._dashboard_url(event).encode() not in response.content

    def test_card_hidden_from_unassigned_coach(self, client, hunt):
        # Active coach, but neither the hunt's creator nor assigned to the
        # event — cache_coach_dashboard would bounce them, so no card.
        other = User.objects.create_user(
            username="othercoach@test.com",
            email="othercoach@test.com",
            password="testpass123",
            is_staff=True,
        )
        _grant_consent(other)
        CrushCoach.objects.create(
            user=other,
            bio="Other coach",
            specializations="Events",
            is_active=True,
        )
        client.force_login(other)
        response = self._detail(client, hunt.event)
        assert response.status_code == 200
        assert self._dashboard_url(hunt.event).encode() not in response.content


@pytest.mark.django_db
class TestDashboardAttendeesLink:
    """The cache dashboard's "View attendees" link targets coach_event_detail
    (@coach_required) — render it only for active coaches, since a non-coach
    hunt creator can manage the dashboard but would just get bounced."""

    def _dashboard(self, client, hunt):
        return client.get(
            reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id])
        )

    def test_link_shown_to_active_coach(self, client, hunt, coach_user):
        client.force_login(coach_user)
        response = self._dashboard(client, hunt)
        assert response.status_code == 200
        roster_url = reverse("crush_lu:coach_event_detail", args=[hunt.event_id])
        assert roster_url.encode() in response.content

    def test_link_hidden_from_non_coach_creator(self, client, hunt):
        creator = User.objects.create_user(
            username="creator@test.com",
            email="creator@test.com",
            password="x",
            is_staff=True,
        )
        _grant_consent(creator)
        hunt.created_by = creator
        hunt.save()

        client.force_login(creator)
        response = self._dashboard(client, hunt)
        assert response.status_code == 200  # they can still run the hunt
        roster_url = reverse("crush_lu:coach_event_detail", args=[hunt.event_id])
        assert roster_url.encode() not in response.content


# ============================================================================
# MANAGEMENT COMMAND SEEDING PRESETS
# ============================================================================


@pytest.mark.django_db
class TestSeedCrushCacheCommand:
    def test_seed_minette_preset(self):
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        call_command(
            "seed_crush_cache", preset="minette", reset=True, live=True, force=True
        )

        hunt = CacheHunt.objects.get(event__title__contains="Minette")
        assert hunt.status == "live"
        assert hunt.event.location == "Fond-de-Gras"

        stations = list(hunt.ordered_stations())
        assert len(stations) == 6
        assert stations[0].name == "Gare de Fond-de-Gras (Train 1900)"
        assert str(stations[0].latitude) == "49.532894"
        assert str(stations[0].longitude) == "5.858759"

        # Check Schluss station
        schluss = stations[5]
        assert schluss.name == "Hall Paul Wurth & Épicerie Ancienne (Schluss)"
        assert str(schluss.latitude) == "49.533819"
        assert str(schluss.longitude) == "5.863352"
        assert schluss.unlock_mode == "gps_qr"

    def test_seed_hesperange_parc_preset(self):
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        call_command(
            "seed_crush_cache",
            preset="hesperange_parc",
            reset=True,
            live=True,
            force=True,
        )

        hunt = CacheHunt.objects.get(event__title__contains="Hesperange")
        assert hunt.status == "live"
        assert hunt.event.location == "Hesperange"
        assert hunt.navigation_mode == "map"

        stations = list(hunt.ordered_stations())
        assert len(stations) == 6
        assert all(s.unlock_mode == "gps" for s in stations)
        assert all(s.radius_meters == 50 for s in stations)

        # Every coordinate lies inside Hesperpark / Castle Viewpoint bounds
        for station in stations:
            lat, lng = float(station.latitude), float(station.longitude)
            assert 49.568 <= lat <= 49.574, station.name
            assert 6.153 <= lng <= 6.161, station.name

        # No two stops sit closer than 75 m (a 50 m zone never
        # reaches back to the stop before)
        coords = [(float(s.latitude), float(s.longitude)) for s in stations]
        min_sep = min(
            haversine_m(coords[i][0], coords[i][1], coords[j][0], coords[j][1])
            for i in range(len(coords))
            for j in range(i + 1, len(coords))
        )
        assert min_sep >= 75

        final_challenge = stations[5].challenges.get()
        assert final_challenge.check_answer("Alzette") is True
        assert final_challenge.check_answer("Uelzecht") is True

    def test_seed_volmerange_stade_preset(self):
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        call_command(
            "seed_crush_cache",
            preset="volmerange_stade",
            reset=True,
            live=True,
            force=True,
        )

        hunt = CacheHunt.objects.get(event__title__contains="Volmerange")
        assert hunt.status == "live"
        assert hunt.event.location == "Volmerange-les-Mines"

        stations = list(hunt.ordered_stations())
        assert len(stations) == 4
        assert all(s.unlock_mode == "gps" for s in stations)
        assert stations[0].radius_meters == 75
        assert all(s.radius_meters == 50 for s in stations[1:])
        assert str(stations[0].latitude) == "49.438573"
        assert str(stations[3].longitude) == "6.081136"
        # Stops stay inside the village, between the stadium and the church.
        for station in stations:
            assert 49.438 <= float(station.latitude) <= 49.443, station.name
            assert 6.080 <= float(station.longitude) <= 6.083, station.name

        first = stations[0].challenges.get()
        assert first.check_answer("mauger") is True
        assert first.check_answer("Gerard Mauger") is True
        assert first.check_answer("Hesperange") is False
        assert stations[1].challenges.get().accepts_any_answer
        assert stations[2].challenges.get().check_answer("39/45") is True
        assert stations[3].challenges.get().check_answer("st denis") is True

    def test_seed_lux_city_default_preset(self):
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        call_command("seed_crush_cache", reset=True, force=True)

        hunt = CacheHunt.objects.get(event__title__contains="Luxembourg City")
        assert hunt.stations.count() == 5

    def test_seed_echternach_requires_existing_player_email(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match="--player-email is required"):
            call_command(
                "seed_crush_cache",
                preset="echternach_lake",
                reset=True,
                live=True,
                force=True,
            )

    def test_seed_echternach_creates_private_solo_live_hunt(self, django_user_model):
        from django.core.management import call_command
        from crush_lu.models import EventRegistration
        from crush_lu.models.crush_cache import (
            CacheHunt,
            CacheTeamMember,
            CacheTeamProgress,
        )

        player = django_user_model.objects.create_user(
            username="lake-player@example.com",
            email="lake-player@example.com",
            password="keep-this-password",
        )

        call_command(
            "seed_crush_cache",
            preset="echternach_lake",
            player_email=player.email,
            reset=True,
            live=True,
            force=True,
        )

        player.refresh_from_db()
        assert player.check_password("keep-this-password")

        hunt = CacheHunt.objects.get(event__title__contains="Echternach Lake")
        assert hunt.status == "live"
        assert hunt.navigation_mode == "map"
        assert hunt.team_size_max == 1
        assert hunt.allow_self_join is False
        assert hunt.created_by == player
        assert hunt.event.is_published is False
        assert hunt.event.location == "Echternach Lake"

        stations = list(hunt.ordered_stations())
        assert len(stations) == 6
        assert all(station.unlock_mode == "gps" for station in stations)
        assert str(stations[0].latitude) == "49.801690"
        assert str(stations[0].longitude) == "6.415928"
        assert stations[-1].latitude == stations[0].latitude
        assert stations[-1].longitude == stations[0].longitude

        registration = EventRegistration.objects.get(event=hunt.event, user=player)
        assert registration.status == "attended"
        membership = CacheTeamMember.objects.get(hunt=hunt, registration=registration)
        progress = CacheTeamProgress.objects.get(team=membership.team)
        assert progress.current_station == stations[0]
        assert progress.started_at is not None

    def test_seed_echternach_refuses_production_azure_even_with_force(
        self, django_user_model, monkeypatch
    ):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        player = django_user_model.objects.create_user(
            username="production-guard@example.com",
            email="production-guard@example.com",
        )
        monkeypatch.setenv("WEBSITE_HOSTNAME", "django-app.azurewebsites.net")
        monkeypatch.delenv("WEBSITE_SLOT_NAME", raising=False)

        with pytest.raises(CommandError, match="refusing to modify production"):
            call_command(
                "seed_crush_cache",
                preset="echternach_lake",
                player_email=player.email,
                reset=True,
                live=True,
                force=True,
            )

    def test_seed_echternach_reset_is_idempotent_on_staging(
        self, django_user_model, monkeypatch
    ):
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        player = django_user_model.objects.create_user(
            username="staging-lake-player@example.com",
            email="staging-lake-player@example.com",
        )
        monkeypatch.setenv("WEBSITE_HOSTNAME", "django-app-staging.azurewebsites.net")
        monkeypatch.setenv("WEBSITE_SLOT_NAME", "staging")

        command_options = {
            "preset": "echternach_lake",
            "player_email": player.email,
            "reset": True,
            "live": True,
            "force": True,
        }
        call_command("seed_crush_cache", **command_options)
        first_event_id = CacheHunt.objects.get(
            event__title__contains="Echternach Lake"
        ).event_id
        call_command("seed_crush_cache", **command_options)

        hunts = CacheHunt.objects.filter(event__title__contains="Echternach Lake")
        assert hunts.count() == 1
        assert hunts.get().event_id != first_event_id

    def test_seed_echternach_um_see_preset(self):
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        call_command(
            "seed_crush_cache",
            preset="echternach_um_see",
            reset=True,
            live=True,
            force=True,
        )

        hunt = CacheHunt.objects.get(event__title__contains="Um See")
        assert hunt.status == "live"
        assert hunt.event.location == "Echternach"
        assert hunt.event.is_published is True
        assert hunt.team_size_max == 4

        stations = list(hunt.ordered_stations())
        assert len(stations) == 6

        # Crush Statue at every stop — the Minette shape, not the prototype's
        # GPS-only run — and the wider radius the open lakeside path needs.
        assert all(s.unlock_mode == "gps_qr" for s in stations)
        assert all(s.radius_meters == 100 for s in stations)

        # Every station carries a typeable fallback, so the hunt is playable
        # before any physical QR sticker exists on the trail.
        assert all(s.manual_code for s in stations)
        assert len({s.manual_code for s in stations}) == 6

        # The hunt is won back at the villa where it started, so the finish
        # line matches what the event copy promises.
        schluss = stations[5]
        assert schluss.name == "Réimervilla (Schluss)"
        assert schluss.latitude == stations[0].latitude
        assert schluss.longitude == stations[0].longitude
        final = schluss.challenges.get()
        assert final.challenge_type == "riddle"
        assert final.points_awarded == 150
        # Phone-typed spellings all land: accents fold, alternates cover the
        # ö→oe transliteration that folding alone does not.
        for typed in ("Römische Villa", "romische villa", "Roemische Villa", "villa"):
            assert final.check_answer(typed), typed
        assert not final.check_answer("Bergbau")

    def test_seed_echternach_um_see_walks_the_prototype_track(self):
        """Both Echternach presets must sit on the same surveyed GPX loop, so
        one trip round the lake can field-test the pair."""
        from crush_lu.management.commands.seed_crush_cache import (
            STATIONS_ECHTERNACH_LAKE,
            STATIONS_ECHTERNACH_UM_SEE,
        )

        track = {(s["lat"], s["lng"]) for s in STATIONS_ECHTERNACH_LAKE}
        off_track = [
            s for s in STATIONS_ECHTERNACH_UM_SEE if (s["lat"], s["lng"]) not in track
        ]
        # No invented coordinates: every station is a surveyed track point.
        assert off_track == []

        # Both loops cover the whole lake rather than doubling up on one shore.
        assert len({(s["lat"], s["lng"]) for s in STATIONS_ECHTERNACH_UM_SEE}) == 5

    def test_seed_echternach_um_see_stations_are_icebreakers_with_choices(self):
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        call_command(
            "seed_crush_cache", preset="echternach_um_see", reset=True, force=True
        )

        hunt = CacheHunt.objects.get(event__title__contains="Um See")
        for station in list(hunt.ordered_stations())[:5]:
            challenge = station.challenges.get()
            assert challenge.challenge_type == "multiple_choice"
            assert len(challenge.options) == 3
            # Blank correct_answer = every choice accepted (opinion prompt).
            assert challenge.accepts_any_answer

    def test_preset_registry_fills_defaults_and_keeps_deltas(self):
        from crush_lu.management.commands.seed_crush_cache import (
            PRESET_DEFAULTS,
            PRESETS,
        )

        # Every preset is fully populated, so the command never needs .get().
        for name, preset in PRESETS.items():
            assert set(PRESET_DEFAULTS) <= set(preset), name

        assert PRESETS["lux_city"]["radius_meters"] == 75
        assert PRESETS["lux_city"]["completion_message"] == (
            "Nice — on to the next station!"
        )
        assert PRESETS["echternach_um_see"]["radius_meters"] == 100
        assert PRESETS["echternach_lake"]["solo_prototype"] is True
        assert PRESETS["echternach_lake"]["is_published"] is False
        assert PRESETS["lux_city"]["solo_prototype"] is False

        # Distinct event titles: the command finds the event to reset by title.
        titles = [p["event_title"] for p in PRESETS.values()]
        assert len(set(titles)) == len(titles)

    def test_preset_registry_rejects_a_malformed_preset(self):
        from django.core.exceptions import ImproperlyConfigured
        from crush_lu.management.commands import seed_crush_cache

        original = seed_crush_cache.PRESETS
        try:
            seed_crush_cache.PRESETS = {"broken": {"event_title": "only this"}}
            with pytest.raises(ImproperlyConfigured, match="missing keys"):
                seed_crush_cache._build_presets()

            seed_crush_cache.PRESETS = {
                "typo": {**original["lux_city"], "radius_meter": 40}
            }
            with pytest.raises(ImproperlyConfigured, match="unknown keys"):
                seed_crush_cache._build_presets()
        finally:
            seed_crush_cache.PRESETS = original

    @pytest.mark.parametrize("preset_name", sorted(SEED_PRESETS))
    def test_every_preset_seeds_a_playable_hunt(self, preset_name, django_user_model):
        """The readiness check must pass for each preset in the registry —
        this is what the coach dashboard gates Start on."""
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        preset = SEED_PRESETS[preset_name]
        options = {"preset": preset_name, "reset": True, "force": True}
        if preset["solo_prototype"]:
            player = django_user_model.objects.create_user(
                username=f"{preset_name}-player@example.com",
                email=f"{preset_name}-player@example.com",
            )
            options["player_email"] = player.email

        call_command("seed_crush_cache", **options)

        hunt = CacheHunt.objects.get(event__title=preset["event_title"])
        blocking = [c for c in hunt.readiness_check() if c["blocking"]]
        assert blocking, "expected blocking readiness checks"
        assert all(c["ok"] for c in blocking), [c for c in blocking if not c["ok"]]

    def test_player_email_puts_any_preset_on_the_solo_path(self, django_user_model):
        """--player-email makes a local-QA preset safe to seed on staging: no
        accounts created, nothing published, one seat."""
        from django.core.management import call_command
        from crush_lu.models import EventRegistration
        from crush_lu.models.crush_cache import CacheHunt, CacheTeamMember

        player = django_user_model.objects.create_user(
            username="um-see-staging@example.com",
            email="um-see-staging@example.com",
            password="keep-this-password",
        )
        before = set(django_user_model.objects.values_list("username", flat=True))

        call_command(
            "seed_crush_cache",
            preset="echternach_um_see",
            player_email=player.email,
            reset=True,
            live=True,
            force=True,
        )

        # The debug path would have created a STAFF account on a shared
        # password — the whole reason this path exists.
        assert (
            set(django_user_model.objects.values_list("username", flat=True)) == before
        )
        player.refresh_from_db()
        assert player.check_password("keep-this-password")
        assert not django_user_model.objects.filter(is_staff=True).exists()

        hunt = CacheHunt.objects.get(event__title__contains="Um See")
        assert hunt.event.is_published is False
        assert hunt.team_size_max == 1
        assert hunt.allow_self_join is False
        assert hunt.created_by == player
        assert hunt.status == "live"

        # Still the team hunt's own content: QR stations, not the prototype's
        # GPS-only run.
        stations = list(hunt.ordered_stations())
        assert all(s.unlock_mode == "gps_qr" for s in stations)
        assert all(s.manual_code for s in stations)

        registration = EventRegistration.objects.get(event=hunt.event, user=player)
        assert registration.status == "attended"
        assert CacheTeamMember.objects.filter(
            hunt=hunt, registration=registration
        ).exists()

    def test_player_email_carries_the_production_guard_to_any_preset(
        self, django_user_model, monkeypatch
    ):
        """The staging escape hatch must not become a production one."""
        from django.core.management import call_command
        from django.core.management.base import CommandError

        player = django_user_model.objects.create_user(
            username="um-see-prod-guard@example.com",
            email="um-see-prod-guard@example.com",
        )
        monkeypatch.setenv("WEBSITE_HOSTNAME", "django-app.azurewebsites.net")
        monkeypatch.delenv("WEBSITE_SLOT_NAME", raising=False)

        with pytest.raises(CommandError, match="refusing to modify production"):
            call_command(
                "seed_crush_cache",
                preset="echternach_um_see",
                player_email=player.email,
                reset=True,
                live=True,
                force=True,
            )

    def test_without_player_email_the_team_preset_still_seeds_debug_accounts(self):
        """The local path is unchanged — teams, join code and debug logins."""
        from django.core.management import call_command
        from crush_lu.models.crush_cache import CacheHunt

        call_command(
            "seed_crush_cache", preset="echternach_um_see", reset=True, force=True
        )

        hunt = CacheHunt.objects.get(event__title__contains="Um See")
        assert hunt.event.is_published is True
        assert hunt.team_size_max == 4
        assert hunt.allow_self_join is True
        assert hunt.teams.get().join_code

    def test_debug_path_is_refused_on_azure_even_with_force(self, monkeypatch):
        """--force must not buy shared-password staff accounts onto a slot."""
        from django.core.management import call_command
        from django.core.management.base import CommandError

        monkeypatch.setenv("WEBSITE_HOSTNAME", "django-app-staging.azurewebsites.net")
        monkeypatch.setenv("WEBSITE_SLOT_NAME", "staging")

        for preset_name in (
            "lux_city",
            "minette",
            "echternach_um_see",
            "hesperange_parc",
        ):
            with pytest.raises(CommandError, match="Refusing to do that on Azure"):
                call_command(
                    "seed_crush_cache", preset=preset_name, reset=True, force=True
                )


class TestIOSNativeCacheGate:
    """IOS_NATIVE_CACHE_ENABLED=False keeps Crush Cache hidden inside the iOS shell."""

    IOS_HEADERS = {
        "HTTP_USER_AGENT": "CrushLUApp/1.0 CFNetwork/1568",
        "HTTP_X_CRUSH_CLIENT": "ios-app",
    }

    def test_ios_native_requests_get_404_when_flag_disabled(
        self, client, player, hunt, stations, team, settings
    ):
        settings.IOS_NATIVE_CACHE_ENABLED = False
        _start_hunt(hunt)
        client.force_login(player)

        get_urls = [
            reverse("crush_lu:cache_lobby", args=[hunt.event.id]),
            reverse("crush_lu:cache_play", args=[hunt.event.id]),
            reverse("crush_lu:cache_qr_scan", args=[stations[0].qr_token]),
            reverse("crush_lu:cache_state_api", args=[hunt.event.id]),
        ]
        for url in get_urls:
            resp = client.get(url, **self.IOS_HEADERS)
            assert resp.status_code == 404, f"Expected 404 for {url} inside iOS shell"

        pos_url = reverse("crush_lu:cache_position_api", args=[hunt.event.id])
        pos_resp = client.post(
            pos_url,
            data=json.dumps({"lat": GELLE_FRA[0], "lng": GELLE_FRA[1], "accuracy": 10}),
            content_type="application/json",
            **self.IOS_HEADERS,
        )
        assert pos_resp.status_code == 404

        settings.IOS_NATIVE_CACHE_ENABLED = True
        assert (
            client.get(
                reverse("crush_lu:cache_play", args=[hunt.event.id]),
                **self.IOS_HEADERS,
            ).status_code
            == 200
        )
        assert (
            client.get(
                reverse("crush_lu:cache_state_api", args=[hunt.event.id]),
                **self.IOS_HEADERS,
            ).status_code
            == 200
        )

    def test_event_list_hides_crush_cache_for_ios_native_only(
        self, client, hunt, settings
    ):
        settings.IOS_NATIVE_CACHE_ENABLED = False
        url = reverse("crush_lu:event_list")

        ios_resp = client.get(url, **self.IOS_HEADERS)
        assert ios_resp.status_code == 200
        assert hunt.event.title.encode() not in ios_resp.content

        safari_resp = client.get(url)
        assert safari_resp.status_code == 200
        assert hunt.event.title.encode() in safari_resp.content

        settings.IOS_NATIVE_CACHE_ENABLED = True
        enabled_ios_resp = client.get(url, **self.IOS_HEADERS)
        assert enabled_ios_resp.status_code == 200
        assert hunt.event.title.encode() in enabled_ios_resp.content

    def test_anonymous_home_hides_crush_cache_for_ios_native_only(
        self, client, hunt, settings
    ):
        settings.IOS_NATIVE_CACHE_ENABLED = False
        url = reverse("crush_lu:home")

        ios_resp = client.get(url, **self.IOS_HEADERS)
        assert ios_resp.status_code == 200
        assert hunt.event.title.encode() not in ios_resp.content

        safari_resp = client.get(url)
        assert safari_resp.status_code == 200
        assert hunt.event.title.encode() in safari_resp.content

        settings.IOS_NATIVE_CACHE_ENABLED = True
        enabled_ios_resp = client.get(url, **self.IOS_HEADERS)
        assert enabled_ios_resp.status_code == 200
        assert hunt.event.title.encode() in enabled_ios_resp.content

    def test_event_detail_hides_cache_lobby_button_in_ios_native_only(
        self, client, player, hunt, registration, settings
    ):
        settings.IOS_NATIVE_CACHE_ENABLED = False
        client.force_login(player)
        detail_url = reverse("crush_lu:event_detail", args=[hunt.event.id])
        lobby_url = reverse("crush_lu:cache_lobby", args=[hunt.event.id])

        ios_resp = client.get(detail_url, **self.IOS_HEADERS)
        assert ios_resp.status_code == 200
        assert lobby_url.encode() not in ios_resp.content

        safari_resp = client.get(detail_url)
        assert safari_resp.status_code == 200
        assert lobby_url.encode() in safari_resp.content

    def test_coach_event_detail_hides_cache_card_in_ios_native_only(
        self, client, coach_user, hunt, settings
    ):
        settings.IOS_NATIVE_CACHE_ENABLED = False
        client.force_login(coach_user)
        url = reverse("crush_lu:coach_event_detail", args=[hunt.event.id])

        ios_resp = client.get(url, **self.IOS_HEADERS)
        assert ios_resp.status_code == 200
        assert ios_resp.context["can_manage_cache_hunt"] is False

        safari_resp = client.get(url)
        assert safari_resp.status_code == 200
        assert safari_resp.context["can_manage_cache_hunt"] is True


class TestSafariAndTeamSync:
    """Server state sync, stale-station HX-Refresh, and WebSocket gate."""

    def test_cache_state_api_exposes_current_station_and_is_finished(
        self, client, player, hunt, stations, team
    ):
        _start_hunt(hunt)
        client.force_login(player)
        url = reverse("crush_lu:cache_state_api", args=[hunt.event.id])

        resp = client.get(url)
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["current_station_id"] == stations[0].id
        assert data["is_finished"] is False

        progress = CacheTeamProgress.objects.get(team=team)
        progress.is_finished = True
        progress.current_station = None
        progress.save()

        finished_data = client.get(url).json()
        assert finished_data["current_station_id"] is None
        assert finished_data["is_finished"] is True

    def test_stale_answer_and_hint_return_hx_refresh(
        self, client, player, hunt, stations, team
    ):
        _start_hunt(hunt)
        CacheTeamProgress.objects.update_or_create(
            team=team, defaults={"current_station": stations[1]}
        )
        CacheStationAttempt.objects.create(
            team=team, station=stations[0], arrived_at=timezone.now()
        )
        challenge = stations[0].challenges.first()
        client.force_login(player)

        ans_url = reverse(
            "crush_lu:cache_answer_api", args=[hunt.event.id, challenge.id]
        )
        ans_resp = client.post(
            ans_url,
            data={"answer": "Gelle Fra"},
            HTTP_HX_REQUEST="true",
        )
        assert ans_resp.status_code == 200
        assert ans_resp.headers.get("HX-Refresh") == "true"
        assert (
            CacheTeamProgress.objects.get(team=team).current_station_id
            == stations[1].id
        )

        hint_url = reverse(
            "crush_lu:cache_hint_api", args=[hunt.event.id, challenge.id, 1]
        )
        hint_resp = client.post(hint_url, HTTP_HX_REQUEST="true")
        assert hint_resp.status_code == 200
        assert hint_resp.headers.get("HX-Refresh") == "true"

    def test_consumer_can_join_allows_pending_and_respects_ios_gate(
        self, db, hunt, teammate, team, settings
    ):
        from crush_lu.consumers import CacheHuntConsumer

        pending_reg = EventRegistration.objects.create(
            event=hunt.event, user=teammate, status="pending"
        )
        CacheTeamMember.objects.create(hunt=hunt, team=team, registration=pending_reg)

        consumer = CacheHuntConsumer()
        consumer.hunt_id = hunt.id
        can_join = CacheHuntConsumer.__dict__["_can_join"].func

        settings.IOS_NATIVE_CACHE_ENABLED = False
        consumer.scope = {"headers": [], "query_string": b""}
        assert can_join(consumer, teammate) is True

        consumer.scope = {
            "headers": [(b"user-agent", b"CrushLUApp/1.0 CFNetwork/1568")],
            "query_string": b"",
        }
        assert can_join(consumer, teammate) is False

        consumer.scope = {
            "session": {"crush_ios_app": True},
            "headers": [],
            "query_string": b"",
        }
        assert can_join(consumer, teammate) is False

        settings.IOS_NATIVE_CACHE_ENABLED = True
        assert can_join(consumer, teammate) is True


class TestCachePlayJsBehavior:
    """Exercise cache-play.js Safari navigation, wake-lock, audio, and sync."""

    def test_safari_gps_wake_lock_compass_audio_and_team_sync(self):
        import os
        import shutil
        import subprocess
        from pathlib import Path

        node_bin = shutil.which("node")
        if not node_bin:
            pytest.skip("Node.js runtime not installed")

        js_path = (
            Path(__file__).resolve().parents[1]
            / "static"
            / "crush_lu"
            / "js"
            / "cache-play.js"
        )
        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const code = fs.readFileSync(process.env.CACHE_PLAY_JS, "utf8");

async function main() {
    const docListeners = {};
    const winListeners = {};
    const factories = {};
    const intervalFns = [];
    const mapClasses = new Set(["crush-fullscreen-active"]);
    const syncOrder = [];

    let celebrationPresent = false;
    let watchCalls = 0;
    let watchNextId = 1;
    let clearWatchCalls = 0;
    let wakeLockRequests = 0;
    let reloadCalls = 0;
    let permissionCalls = 0;
    let wsInstance = null;
    let visibilityState = "visible";

    let nextFetchHandler = async () => ({
        ok: true,
        status: 200,
        arrayBuffer: async () => new ArrayBuffer(8),
        json: async () => ({ ok: true }),
    });

    const audioCtx = {
        state: "suspended",
        sampleRate: 44100,
        currentTime: 0,
        destination: {},
        resume() {
            this.state = "running";
            return Promise.resolve();
        },
        createBuffer() { return {}; },
        createBufferSource() { return { buffer: null, connect() {}, start() {} }; },
        createGain() {
            return {
                gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} },
                connect() {},
            };
        },
        createOscillator() {
            return {
                frequency: { setValueAtTime() {} },
                type: "sine",
                connect() {},
                start() {},
                stop() {},
            };
        },
        decodeAudioData() { return Promise.resolve({}); },
    };

    const document = {
        get visibilityState() { return visibilityState; },
        cookie: "csrftoken=testcsrf",
        addEventListener(type, fn) {
            (docListeners[type] = docListeners[type] || []).push(fn);
        },
        removeEventListener(type, fn) {
            docListeners[type] = (docListeners[type] || []).filter((f) => f !== fn);
        },
        getElementById(id) {
            if (id === "cache-celebration") return celebrationPresent ? { id } : null;
            if (id === "cache-map-container") {
                return {
                    id,
                    classList: {
                        add(c) { mapClasses.add(c); },
                        remove(c) { mapClasses.delete(c); },
                        contains(c) { return mapClasses.has(c); },
                    },
                };
            }
            if (id === "csrf-token-input") return { value: "testcsrf" };
            return null;
        },
    };

    const sandbox = {
        console,
        Promise,
        Math,
        JSON,
        Date,
        Number,
        String,
        Array,
        Object,
        AbortController: class {
            constructor() { this.signal = {}; }
            abort() {}
        },
        parseInt,
        parseFloat,
        isNaN,
        setTimeout: () => 1,
        clearTimeout: () => {},
        setInterval: (fn) => { intervalFns.push(fn); return intervalFns.length; },
        clearInterval: () => {},
        document,
        Alpine: {
            data(name, fn) { factories[name] = fn; },
        },
        DeviceOrientationEvent: {
            requestPermission() {
                syncOrder.push("compassPermission");
                permissionCalls += 1;
                return Promise.resolve("granted");
            },
        },
        AudioContext: function () { return audioCtx; },
        WebSocket: class {
            constructor(url) { this.url = url; wsInstance = this; }
            close() {}
        },
        navigator: {
            geolocation: {
                watchPosition() {
                    syncOrder.push("watchPosition");
                    watchCalls += 1;
                    return watchNextId++;
                },
                clearWatch() { clearWatchCalls += 1; },
            },
            wakeLock: {
                request(kind) {
                    syncOrder.push("wakeLock:" + kind);
                    wakeLockRequests += 1;
                    return Promise.resolve({
                        release() { return Promise.resolve(); },
                        addEventListener() {},
                    });
                },
            },
            vibrate() { return true; },
        },
        fetch: (url, opts) => nextFetchHandler(url, opts),
        matchMedia: () => ({ matches: false }),
        addEventListener(type, fn) {
            (winListeners[type] = winListeners[type] || []).push(fn);
        },
        removeEventListener(type, fn) {
            winListeners[type] = (winListeners[type] || []).filter((f) => f !== fn);
        },
        location: {
            protocol: "https:",
            host: "crush.lu",
            reload() { reloadCalls += 1; },
        },
    };
    sandbox.window = sandbox;
    sandbox.self = sandbox;

    const ctx = vm.createContext(sandbox);
    vm.runInContext(code, ctx);
    for (const fn of docListeners["alpine:init"] || []) fn();

    function makeComp() {
        const comp = factories.cachePlay();
        comp.$el = {
            dataset: {
                positionUrl: "/en/events/1/cache/position/",
                stateUrl: "/en/events/1/cache/state/",
                huntId: "42",
                huntStatus: "live",
                teamId: "7",
                stationId: "101",
                navMode: "map",
                needsGps: "true",
                unlocked: "false",
                targetLat: "49.60972",
                targetLng: "6.12917",
                targetRadius: "25",
                audioUrl: "/static/crush_lu/audio/Crush-Love-Sound.mp3",
                msgGpsLowAccuracy: "Too coarse (±{n} m)",
                completedStations: "[]",
            },
            addEventListener() {},
        };
        return comp;
    }

    // 1. map mode with DeviceOrientationEvent.requestPermission defers attach until tap,
    //    and enableSoundAndTracking invokes permission, wakeLock, and watchPosition synchronously.
    const comp = makeComp();
    comp.init();
    assert.strictEqual(comp.compassNeedsPermission, true);
    assert.ok(!comp._compassAttached);
    assert.strictEqual(watchCalls, 0);

    comp.enableSoundAndTracking();
    assert.strictEqual(permissionCalls, 1);
    assert.strictEqual(wakeLockRequests, 1);
    assert.strictEqual(watchCalls, 1);
    assert.deepStrictEqual(syncOrder.slice(0, 3), [
        "compassPermission",
        "watchPosition",
        "wakeLock:screen",
    ]);
    await new Promise((r) => setImmediate(r));

    // 2. Safari background audio interruption leaves GPS running, restarts watch, and resumes on tap.
    audioCtx.state = "interrupted";
    const watchesBeforeVis = watchCalls;
    visibilityState = "visible";
    for (const fn of docListeners["visibilitychange"] || []) fn();
    assert.strictEqual(comp.trackingStarted, true);
    assert.ok(watchCalls > watchesBeforeVis);
    assert.strictEqual(comp.audioPaused, true);
    assert.ok((winListeners["pointerdown"] || []).length === 1);

    await comp.resumeAudioOnly();
    assert.strictEqual(comp.audioPaused, false);

    // 3. postPosition surfaces and clears gpsLowAccuracy.
    nextFetchHandler = async () => ({
        ok: true,
        status: 200,
        json: async () => ({ ok: true, accepted: false, reason: "accuracy" }),
    });
    comp.postPosition(49.609, 6.129, 240.4);
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(comp.gpsLowAccuracy, true);
    assert.strictEqual(comp.gpsLowAccuracyMsg, "Too coarse (±240 m)");

    nextFetchHandler = async () => ({
        ok: true,
        status: 200,
        json: async () => ({ ok: true, accepted: true, distance_m: 42, bearing: 90 }),
    });
    comp.postPosition(49.6097, 6.1291, 8);
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(comp.gpsLowAccuracy, false);
    assert.strictEqual(comp.gpsLowAccuracyMsg, "");
    assert.strictEqual(comp.distanceM, 42);

    // 4. celebrateArrival clears fullscreen map overlay so arrival celebration sits unobstructed.
    comp.isFullscreenMap = true;
    mapClasses.add("crush-fullscreen-active");
    comp.celebrateArrival();
    assert.strictEqual(comp.isFullscreenMap, false);
    assert.strictEqual(mapClasses.has("crush-fullscreen-active"), false);
    assert.strictEqual(comp.arrivalCelebrating, true);

    // 5. WebSocket progress event for own team reloads only when celebration card is absent.
    const syncComp = makeComp();
    syncComp.init();
    const reloadsStart = reloadCalls;
    celebrationPresent = true;
    wsInstance.onmessage({ data: JSON.stringify({ type: "progress", data: { team_id: 7 } }) });
    assert.strictEqual(reloadCalls, reloadsStart);

    celebrationPresent = false;
    wsInstance.onmessage({ data: JSON.stringify({ type: "progress", data: { team_id: 99 } }) });
    assert.strictEqual(reloadCalls, reloadsStart);

    wsInstance.onmessage({ data: JSON.stringify({ type: "progress", data: { team_id: 7 } }) });
    assert.strictEqual(reloadCalls, reloadsStart + 1);

    // 6. State polling reloads when station changes or hunt finishes for the team.
    const pollComp = makeComp();
    pollComp.init();
    const pollFn = intervalFns[intervalFns.length - 1];
    nextFetchHandler = async () => ({
        ok: true,
        status: 200,
        json: async () => ({ ok: true, status: "live", current_station_id: 102, is_finished: false }),
    });
    pollFn();
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(reloadCalls, reloadsStart + 2);

    const pollCompFinished = makeComp();
    pollCompFinished.init();
    const pollFn2 = intervalFns[intervalFns.length - 1];
    nextFetchHandler = async () => ({
        ok: true,
        status: 200,
        json: async () => ({ ok: true, status: "live", current_station_id: null, is_finished: true }),
    });
    pollFn2();
    await new Promise((r) => setImmediate(r));
    assert.strictEqual(reloadCalls, reloadsStart + 3);
}

main().catch((err) => {
    console.error(err);
    process.exit(1);
});
"""
        env = {**os.environ, "CACHE_PLAY_JS": str(js_path)}
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"

    def test_map_uses_keyless_osm_tiles_and_css_dark_mode(self):
        from pathlib import Path

        crush_dir = Path(__file__).resolve().parents[1]
        js_source = (
            crush_dir / "static" / "crush_lu" / "js" / "cache-play.js"
        ).read_text(encoding="utf-8")
        template_source = (
            crush_dir / "templates" / "crush_lu" / "cache" / "play.html"
        ).read_text(encoding="utf-8")

        assert "basemaps.cartocdn.com" not in js_source
        assert "carto.com/attributions" not in js_source
        assert "https://tile.openstreetmap.org/{z}/{x}/{y}.png" in js_source
        assert "detectRetina" not in js_source
        assert ".dark #cache-map .leaflet-tile-pane" in template_source
