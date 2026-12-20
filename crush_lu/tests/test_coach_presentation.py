"""Verification call page and live coach presentation (Tom, 2026-11-30).

On a verification call the coach prepares up to three of the ten best
Connect fits and presents them live in the member's app. The safety lives in
who may appear (the Connect Showcase catalogue, narrowed to the member) and
in the photo: a presented member's photo loads for the viewer only while
that card is on screen.

Literal paths on the crush.lu host (AGENTS.md).
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.models import CoachPresentation, CrushProfile, UserBlock
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services import coach_presentation as svc
from crush_lu.tests.photo_storage_helpers import stub_photo_deletes
from crush_lu.tests.test_coach_photo_review import _make_coach
from crush_lu.tests.test_connect_showcase import _member, _years_old

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    cache.clear()
    stub_photo_deletes(monkeypatch, lambda name: None)


@pytest.fixture
def coach():
    return _make_coach("presenting_coach")


@pytest.fixture
def caller():
    """A member waiting for the verification call: man, 30, wants women."""
    user = User.objects.create_user(
        username="caller", email="caller@example.com", first_name="Marc"
    )
    UserDataConsent.objects.filter(user=user).update(crushlu_consent_given=True)
    CrushProfile.objects.create(
        user=user,
        gender="M",
        date_of_birth=_years_old(30),
        location="Esch",
        verification_status="pending",
        phone_number="+352621000111",
        phone_verified=True,
        preferred_genders=["F"],
        preferred_age_min=25,
        preferred_age_max=35,
    )
    return user


def _client(user):
    client = Client(HTTP_HOST="crush.lu")
    client.force_login(user)
    return client


def _pool(caller, coach, **filters):
    return {u.username for u in svc.presentation_pool(caller, coach.user, **filters)}


class TestPool:
    def test_mutual_fit(self, caller, coach):
        _member("anna", born=_years_old(29))
        _member("too_old", born=_years_old(45))
        _member("wants_women", born=_years_old(29), preferred_genders=["F"])
        _member("wants_younger", born=_years_old(29), preferred_age=(18, 25))
        _member("other_man", gender="M", born=_years_old(29))

        assert _pool(caller, coach, genders=["F"], age_min=25, age_max=35) == {"anna"}

    def test_her_age_range_has_a_few_years_of_slack(self, caller, coach):
        # Caller is 30: 28 max is within AGE_TOLERANCE, 25 max is not.
        _member("in_range", born=_years_old(29))
        _member("nearly", born=_years_old(29), preferred_age=(18, 28))
        _member("wants_younger", born=_years_old(29), preferred_age=(18, 25))

        pool = svc.presentation_pool(caller, coach.user, genders=["F"])
        ranked = [u.username for u, _ in svc.rank_pool(caller, pool)]

        assert ranked == ["in_range", "nearly"]

    def test_blocked_pair_never_appears(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        UserBlock.objects.create(blocker=anna, blocked=caller)

        assert _pool(caller, coach, genders=["F"]) == set()

    def test_member_without_photo_consent_never_appears(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        anna.crush_connect_membership.photo_share_consent = False
        anna.crush_connect_membership.save()

        assert _pool(caller, coach, genders=["F"]) == set()

    def test_ranking_prefers_shared_language_and_close_age(self, caller, coach):
        caller.crushprofile.event_languages = ["fr"]
        caller.crushprofile.save(update_fields=["event_languages"])
        _member("close_fr", born=_years_old(30), languages=["fr"])
        _member("far_de", born=_years_old(40), languages=["de"])

        pool = svc.presentation_pool(caller, coach.user, genders=["F"])
        ranked = [u.username for u, _ in svc.rank_pool(caller, pool)]

        assert ranked == ["close_fr", "far_de"]


class TestCoachFlow:
    def test_workspace_followup_returns_to_schedule_after_refusal_and_success(
        self, caller, coach
    ):
        client = _client(coach.user)
        path = f"/en/coach/call/{caller.crushprofile.pk}/"
        schedule = f"/en/coach/verify/{caller.crushprofile.pk}/#schedule"
        guided = {"guided_verification": "1"}
        with patch("crush_lu.services.coach_whatsapp.send_followup") as send:
            assert client.post(path + "whatsapp/").url == path
            assert client.post(path + "whatsapp/", guided).url == schedule
            send.assert_not_called()
            client.post(path + "claim/")
            send.return_value.status = "sent"
            assert client.post(path + "whatsapp/", guided).url == schedule
            send.assert_called_once()

    def test_workspace_keeps_presentation_controls_with_the_member(self, caller, coach):
        client = _client(coach.user)
        candidate = _member("anna", born=_years_old(29))
        prepare = f"/en/coach/call/{caller.crushprofile.pk}/prepare/"
        workspace = f"/en/coach/verify/{caller.crushprofile.pk}/"
        target = workspace + "#presentation"
        guided = {"guided_verification": "1"}
        assert client.post(prepare, guided).url == target
        response = client.post(prepare, {**guided, "candidates": [candidate.pk]})
        assert response.url == target
        presentation = CoachPresentation.objects.get(member=caller)
        action_url = f"/en/coach/presentations/{presentation.pk}/"
        assert b'href="?change=1#presentation"' in client.get(workspace).content
        for action in ("live", "next", "prev", "end"):
            panel = client.get(workspace).content.decode().split(action_url, 1)[1]
            assert (
                'name="guided_verification" value="1"' in panel.split("</form>", 1)[0]
            )
            assert client.post(action_url, {**guided, "action": action}).url == target
        presentation.refresh_from_db()
        assert presentation.status == "ended"

    def test_call_page_lists_shortlist(self, caller, coach):
        anna = _member("anna", born=_years_old(29))

        resp = _client(coach.user).get(f"/en/coach/call/{caller.crushprofile.pk}/")

        assert resp.status_code == 200
        body = resp.content.decode()
        assert f'data-coach-presentation-candidate="{anna.pk}"' in body
        assert "data-coach-call-guide" in body

    def test_prepare_keeps_only_pool_members_and_max_three(self, caller, coach):
        members = [_member(f"m{i}", born=_years_old(29)) for i in range(4)]
        outsider = _member("outsider", gender="M", born=_years_old(29))

        _client(coach.user).post(
            f"/en/coach/call/{caller.crushprofile.pk}/prepare/",
            {
                "candidates": [outsider.pk] + [m.pk for m in members],
                "genders": ["F"],
                "age_min": 25,
                "age_max": 35,
            },
        )

        presentation = CoachPresentation.objects.get(member=caller)
        assert outsider.pk not in presentation.candidate_ids
        assert len(presentation.candidate_ids) == 3

    def test_go_live_next_and_end(self, caller, coach):
        a = _member("a", born=_years_old(29))
        b = _member("b", born=_years_old(29))
        presentation = svc.prepare(coach, caller, [a.pk, b.pk])
        client = _client(coach.user)
        url = f"/en/coach/presentations/{presentation.pk}/"

        response = client.post(url, {"action": "live"})
        assert response.url == f"/en/coach/call/{caller.crushprofile.pk}/"
        presentation.refresh_from_db()
        assert presentation.status == "live" and len(presentation.code) == 4

        client.post(url, {"action": "next"})
        client.post(url, {"action": "next"})
        presentation.refresh_from_db()
        assert presentation.current_candidate_id == b.pk

        client.post(url, {"action": "end"})
        presentation.refresh_from_db()
        assert presentation.status == "ended"

    def test_other_coach_cannot_drive_it(self, caller, coach):
        a = _member("a", born=_years_old(29))
        presentation = svc.prepare(coach, caller, [a.pk])
        other = _make_coach("other_coach")

        resp = _client(other.user).post(
            f"/en/coach/presentations/{presentation.pk}/", {"action": "live"}
        )

        assert resp.status_code == 404

    def test_verified_member_has_no_call_page(self, caller, coach):
        caller.crushprofile.verification_status = "verified"
        caller.crushprofile.save(update_fields=["verification_status"])

        resp = _client(coach.user).get(f"/en/coach/call/{caller.crushprofile.pk}/")

        assert resp.status_code == 404

    def test_rejected_member_has_no_call_page(self, caller, coach):
        """A call cannot verify them (only the door or an administrator lifts
        a rejection), and the call queue never listed them."""
        CrushProfile.objects.filter(user=caller).update(verification_status="rejected")
        client = _client(coach.user)
        base = f"/en/coach/call/{caller.crushprofile.pk}/"

        assert client.get(base).status_code == 404
        assert client.post(f"{base}claim/").status_code == 404
        assert client.post(f"{base}prepare/", {"candidates": []}).status_code == 404

    def _prepare(self, coach, caller, *candidates):
        return _client(coach.user).post(
            f"/en/coach/call/{caller.crushprofile.pk}/prepare/",
            {
                "candidates": [c.pk for c in candidates],
                "genders": ["F"],
                "age_min": 25,
                "age_max": 35,
            },
            follow=True,
        )

    def test_prepare_is_refused_while_a_colleague_holds_the_member(self, caller, coach):
        """Preparing ends whatever is open, so any coach could end the
        presentation of the coach who had taken the member."""
        from crush_lu.services.verification_claim import claim_member

        anna = _member("anna", born=_years_old(29))
        other = _make_coach("other_coach")
        claim_member(other, caller.crushprofile)
        theirs = svc.prepare(other, caller, [anna.pk])

        resp = self._prepare(coach, caller, anna)

        assert "is already on this member" in resp.content.decode()
        theirs.refresh_from_db()
        assert theirs.status == "prepared"
        assert CoachPresentation.objects.filter(member=caller).count() == 1

    def test_prepare_is_refused_while_a_colleague_is_presenting(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        other = _make_coach("other_coach")
        theirs = svc.prepare(other, caller, [anna.pk])
        svc.go_live(theirs)

        resp = self._prepare(coach, caller, anna)

        assert "is presenting to this member right now" in resp.content.decode()
        theirs.refresh_from_db()
        assert theirs.status == "live"

    def test_prepare_still_replaces_a_draft_nobody_holds(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        other = _make_coach("other_coach")
        stale = svc.prepare(other, caller, [anna.pk])

        self._prepare(coach, caller, anna)

        stale.refresh_from_db()
        assert stale.status == "ended"
        assert CoachPresentation.objects.get(
            member=caller, status="prepared"
        ).coach == (coach)

    def test_a_second_go_live_does_not_start_over(self, caller, coach):
        """It used to restart the 60 minutes with a new code and put the
        member back outside."""
        anna = _member("anna", born=_years_old(29))
        presentation = svc.prepare(coach, caller, [anna.pk])
        client = _client(coach.user)
        url = f"/en/coach/presentations/{presentation.pk}/"
        client.post(url, {"action": "live"})
        started = timezone.now() - timedelta(minutes=50)
        joined = timezone.now() - timedelta(minutes=49)
        CoachPresentation.objects.filter(pk=presentation.pk).update(
            started_at=started, joined_at=joined, code="4242"
        )

        resp = client.post(url, {"action": "live"})

        assert resp.status_code == 302
        presentation.refresh_from_db()
        assert presentation.status == "live"
        assert presentation.code == "4242"
        assert presentation.started_at == started
        assert presentation.joined_at == joined


class TestMemberLive:
    def _live(self, coach, caller, *candidates):
        presentation = svc.prepare(coach, caller, [c.pk for c in candidates])
        svc.go_live(presentation)
        return presentation

    def test_join_with_code_then_see_current_card(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        presentation = self._live(coach, caller, anna)
        client = _client(caller)

        wrong = client.post("/en/id/live/", {"code": "xxxx"})
        assert "data-member-live-error" in wrong.content.decode()

        client.post("/en/id/live/", {"code": presentation.code})
        card = client.get("/en/id/live/card/").content.decode()

        assert f'data-member-live-card="{anna.pk}"' in card

    def test_photo_only_while_on_screen(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        bea = _member("bea", born=_years_old(29))
        presentation = self._live(coach, caller, anna, bea)

        assert not svc.is_presented_to(caller, anna.pk)  # not joined yet
        presentation.joined_at = timezone.now()
        presentation.save(update_fields=["joined_at"])
        assert svc.is_presented_to(caller, anna.pk)
        assert not svc.is_presented_to(caller, bea.pk)

        presentation.status = "ended"
        presentation.save(update_fields=["status"])
        assert not svc.is_presented_to(caller, anna.pk)

    def test_candidate_who_withdraws_consent_is_no_longer_shown(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        presentation = self._live(coach, caller, anna)
        presentation.joined_at = timezone.now()
        presentation.save(update_fields=["joined_at"])
        assert svc.is_presented_to(caller, anna.pk)

        anna.crush_connect_membership.photo_share_consent = False
        anna.crush_connect_membership.save()

        assert not svc.is_presented_to(caller, anna.pk)
        body = _client(caller).get("/en/id/live/card/").content.decode()
        assert "data-member-live-unavailable" in body
        assert f'data-member-live-card="{anna.pk}"' not in body

    def test_candidate_who_blocks_the_member_is_no_longer_shown(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        presentation = self._live(coach, caller, anna)
        presentation.joined_at = timezone.now()
        presentation.save(update_fields=["joined_at"])

        UserBlock.objects.create(blocker=anna, blocked=caller)

        assert not svc.is_presented_to(caller, anna.pk)

    def test_presentation_expires_on_its_own(self, caller, coach):
        anna = _member("anna", born=_years_old(29))
        presentation = self._live(coach, caller, anna)
        presentation.joined_at = timezone.now()
        presentation.started_at = timezone.now() - timedelta(
            minutes=CoachPresentation.LIVE_MINUTES + 1
        )
        presentation.save(update_fields=["joined_at", "started_at"])

        assert svc.live_presentation_for(caller) is None
        body = _client(caller).get("/en/id/live/card/").content.decode()
        assert "data-member-live-ended" in body

    def test_nothing_live_shows_premium_offer(self, caller):
        body = _client(caller).get("/en/id/live/").content.decode()

        assert "data-member-live-ended" in body
        assert "Crush Premium" in body

    def test_photo_endpoint_follows_the_presentation(self, caller, coach):
        from crush_lu.views_media import can_view_profile_photo

        anna = _member("anna", born=_years_old(29))
        assert not can_view_profile_photo(caller, anna.crushprofile)
        presentation = self._live(coach, caller, anna)
        presentation.joined_at = timezone.now()
        presentation.save(update_fields=["joined_at"])

        assert can_view_profile_photo(caller, anna.crushprofile)
        assert not can_view_profile_photo(caller, anna.crushprofile, "photo_2")

    def test_a_presented_photo_gets_a_short_lived_link(self, caller, coach, settings):
        """The access ends when the card leaves the screen; a 30 minute
        storage link outlived it."""
        from unittest.mock import MagicMock, patch

        from crush_lu.views_media import PRESENTED_PHOTO_LINK_SECONDS

        anna = _member("anna", born=_years_old(29))
        presentation = self._live(coach, caller, anna)
        presentation.joined_at = timezone.now()
        presentation.save(update_fields=["joined_at"])
        settings.AZURE_ACCOUNT_NAME = "teststore"
        storage = MagicMock()
        storage.url.return_value = "https://teststore.example/photo.jpg?sig=x"
        url = f"/en/media/profile/{anna.pk}/photo_1/"

        with patch("crush_lu.storage.CrushProfilePhotoStorage", return_value=storage):
            shown = _client(caller).get(url)
            reviewed = _client(coach.user).get(url)

        assert shown.status_code == 302 and reviewed.status_code == 302
        expiries = [call.kwargs["expire"] for call in storage.url.call_args_list]
        assert expiries == [PRESENTED_PHOTO_LINK_SECONDS, 1800]
        assert PRESENTED_PHOTO_LINK_SECONDS <= 300


def test_call_queue_links_to_call_page(caller, coach):
    body = (
        _client(coach.user)
        .get("/en/coach/unverified/?signal=callable&sort=call")
        .content.decode()
    )
    assert f"/en/coach/verify/{caller.crushprofile.pk}/" in body
