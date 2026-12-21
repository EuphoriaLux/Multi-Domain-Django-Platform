"""
Tests for the Connect Cycle experience (Epic 13 / Task 13.2):
daily card generation, day rollover/expiry, the 24h "Deine Connect-Woche"
review + compatibility highlight, the one-or-none weekly request, and the
recipient inbox.

Builds on the models/gating covered by ``test_crush_connect_cycle_models.py``
and reuses the ``CrushConnectMembership`` / gate-question fixtures from
``test_crush_connect.py`` (see that module's docstring for the cross-import
convention already used by the other ``test_crush_connect_*`` suites).
"""

from datetime import datetime, time, timedelta
from datetime import timezone as dt_timezone

import pytest
from django.contrib.messages import get_messages
from django.utils import timezone

from crush_lu.models.crush_connect_cycle import (
    ConnectCycleCard,
    ConnectPairExclusion,
    ConnectTemporaryChat,
    ConnectWeeklyRequest,
    ConnectWeekSession,
)
from crush_lu.services.connect_cycle import (
    CARDS_PER_DAY,
    CYCLE_LENGTH_DAYS,
    can_send_weekly_request,
    get_cycle_eligible_pool,
    get_or_create_active_session,
    get_or_create_todays_cards,
    get_pending_inbox,
    get_review_cards,
    record_card_answer,
    respond_to_weekly_request,
    send_weekly_request,
    sync_request_state,
    sync_session_state,
)
from crush_lu.tests.test_crush_connect import (
    CONNECT_TEASER_URL,
    _login_eligible,
    _make_user,
    _mark_attended,
    _set_gate_questions,
)

WEEK_HOME_URL = "/en/crush-connect/week/"
WEEK_REVIEW_URL = "/en/crush-connect/week/review/"
WEEK_INBOX_URL = "/en/crush-connect/week/inbox/"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_cycle_user(username, **kwargs):
    """An event-verified, non-Premium member — the beta's Cycle-eligible
    population. ``cycle_access_open`` deliberately widens beyond Premium
    (see ``connect_phase.cycle_access_open``'s docstring)."""
    kwargs.setdefault("premium", False)
    user = _make_user(username=username, **kwargs)
    _mark_attended(user)
    return user


def _seed_cycle_pool(me, n=5, gender="F"):
    out = []
    for i in range(n):
        u = _make_cycle_user(
            f"cyc_target_{i:02d}", gender=gender, preferred_genders=["M"]
        )
        _set_gate_questions(u)
        out.append(u)
    return out


def _reviewable_session_with_card(me, target):
    """A session already in its 24h review window, with one completed card
    for ``target`` — the state ``connect_week_request_send`` acts on."""
    session = ConnectWeekSession.objects.create(user=me)
    session.open_weekly_review()
    card = ConnectCycleCard.objects.create(
        session=session,
        day_number=1,
        card_index=1,
        target_user=target,
        generated_date=timezone.localdate(),
        is_completed=True,
        completed_at=timezone.now(),
    )
    return session, card


def _answer_all(card):
    membership = card.target_user.crush_connect_membership
    guesses = {gq.question_id: True for gq in membership.active_gate_questions}
    return record_card_answer(card, guesses)


def _local_noon_days_ago(days):
    """Local noon ``days`` calendar days before today, for backdating
    ``ConnectWeekSession.started_at``.

    ``sync_session_state`` counts local calendar days, while
    ``timezone.now() - timedelta(days=n)`` is n x 24 hours. For n nights
    after a clock change the two disagree for an hour (23:00-24:00 after the
    autumn change, 00:00-01:00 after the spring one), and the session lands a
    day short or a day long. Noon is never skipped or repeated.
    """
    day = timezone.localdate() - timedelta(days=days)
    return timezone.make_aware(datetime.combine(day, time(12)))


@pytest.mark.django_db(transaction=True)
def test_acceptance_notification_database_failure_cannot_roll_back_chat(settings):
    from unittest.mock import patch
    from django.db import transaction
    from crush_lu.models import Notification

    settings.CRUSH_CONNECT_LAUNCHED = True
    sender = _make_cycle_user("notify_sender")
    recipient = _make_cycle_user("notify_recipient", gender="F")
    session, _ = _reviewable_session_with_card(sender, recipient)
    pending = send_weekly_request(session, sender, recipient)
    real_create = Notification.objects.create

    def database_failure(**kwargs):
        # A real NOT NULL violation, not a mock exception: this poisons an
        # enclosing transaction if the callback runs before it commits.
        kwargs["user"] = None
        return real_create(**kwargs)

    with patch.object(
        Notification.objects, "create", side_effect=database_failure
    ) as notify:
        with transaction.atomic():
            accepted = respond_to_weekly_request(pending, accept=True)
            assert accepted.status == ConnectWeeklyRequest.Status.ACCEPTED
            notify.assert_not_called()
        notify.assert_called_once()
    pending.refresh_from_db()
    assert pending.status == ConnectWeeklyRequest.Status.ACCEPTED
    assert ConnectTemporaryChat.objects.filter(request=pending).exists()


@pytest.mark.django_db
def test_full_week_card_filter_has_bounded_queries(
    settings, django_assert_max_num_queries
):
    from crush_lu.services.connect_cycle import get_review_cards

    settings.CRUSH_CONNECT_LAUNCHED = True
    viewer = _make_cycle_user("bulk_viewer")
    targets = _seed_cycle_pool(viewer, n=21)
    session = ConnectWeekSession.objects.create(user=viewer)
    ConnectCycleCard.objects.bulk_create(
        [
            ConnectCycleCard(
                session=session,
                day_number=index // 3 + 1,
                card_index=index % 3 + 1,
                target_user=target,
                generated_date=timezone.localdate(),
                is_completed=True,
            )
            for index, target in enumerate(targets)
        ]
    )
    targets[0].crush_connect_membership.photo_share_consent = False
    targets[0].crush_connect_membership.save(update_fields=["photo_share_consent"])
    with django_assert_max_num_queries(6):
        cards = get_review_cards(session)
        assert len(cards) == 20
        assert all(card.target_user_id != targets[0].pk for card in cards)
        for card in cards:
            assert card.target_user.crushprofile.photo_1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "state",
    [
        "eligible",
        "no_consent",
        "paused",
        "no_photo",
        "inactive",
        "excluded",
        "unverified",
        "old_login",
    ],
)
def test_bulk_catalogue_filter_matches_member_eligibility(state):
    from django.contrib.auth import get_user_model
    from crush_lu.services.crush_connect import (
        filter_catalogue_eligible,
        is_catalogue_eligible,
    )

    user = _make_cycle_user("bulk_candidate")
    membership, profile = user.crush_connect_membership, user.crushprofile
    if state == "no_consent":
        membership.photo_share_consent = False
    elif state == "paused":
        membership.paused_at = timezone.now()
    elif state == "no_photo":
        profile.photo_1 = ""
    elif state == "inactive":
        profile.is_active = False
    elif state == "excluded":
        membership.excluded_by_coach = True
    elif state == "unverified":
        profile.verification_status = "unverified"
        profile.is_approved = False
    elif state == "old_login":
        user.last_login = timezone.now() - timedelta(days=400)
    membership.save()
    profile.save()
    user.save()
    assert filter_catalogue_eligible(
        get_user_model().objects.filter(pk=user.pk)
    ).exists() == is_catalogue_eligible(user)
    assert is_catalogue_eligible(user) is (state == "eligible")


@pytest.mark.django_db
@pytest.mark.parametrize("host", ["maxlooking.lu", "id.power-up.lu"])
def test_shared_login_cannot_reactivate_dormant_connect_member(settings, host):
    from allauth.account.models import EmailAddress
    from django.core.cache import cache
    from django.test import Client
    from crush_lu.models import UserActivity
    from crush_lu.services.crush_connect import (
        filter_catalogue_eligible,
        get_eligible_pool,
        is_catalogue_eligible,
    )

    settings.DJANGO_ENV = "production"
    settings.CRUSH_CONNECT_REQUIRE_ACTIVITY = False
    settings.MAXLOOKING_PRODUCTION_ENABLED = host == "maxlooking.lu"
    settings.POWERUP_ID_DASHBOARD_ENABLED = host == "id.power-up.lu"
    viewer = _make_cycle_user("shared_viewer", premium=True)
    target = _make_cycle_user("shared_target", gender="F", last_login_days_ago=45)
    _set_gate_questions(target)
    EmailAddress.objects.create(
        user=target, email=target.email, primary=True, verified=True
    )
    UserActivity.objects.create(user=target, last_seen=target.last_login)
    members = type(target).objects.filter(pk=target.pk)

    def check_visibility(expected):
        assert is_catalogue_eligible(members.get()) is expected
        assert filter_catalogue_eligible(members).exists() is expected
        assert get_eligible_pool(viewer).filter(pk=target.pk).exists() is expected
        assert get_cycle_eligible_pool(viewer).filter(pk=target.pk).exists() is expected

    response = Client(HTTP_HOST=host).post(
        "/accounts/login/",
        {"login": target.email, "password": "testpass123"},
        secure=True,
    )
    assert response.status_code == 302
    assert members.get().last_login > target.last_login
    check_visibility(False)
    assert filter_catalogue_eligible(members, require_recent_login=False).exists()

    # Closing all shared entry points must not make the recent login count
    # as a Crush visit. Production keeps this setting independently pinned.
    settings.CRUSH_CONNECT_REQUIRE_ACTIVITY = True
    settings.MAXLOOKING_PRODUCTION_ENABLED = False
    settings.POWERUP_ID_DASHBOARD_ENABLED = False
    check_visibility(False)
    assert filter_catalogue_eligible(members, require_recent_login=False).exists()

    # A real visit through the Crush web or native WebView landing page counts.
    cache.delete(f"user_activity:last_seen:{target.pk}")
    crush = Client(HTTP_HOST="crush.lu")
    crush.force_login(target)
    crush.get("/en/dashboard/", secure=True)
    check_visibility(True)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "environment,enabled,cast,onboarding_days,expected",
    [
        ("production", False, False, 60, True),
        ("production", True, False, 60, False),
        ("production", True, False, 1, True),
        ("production", True, True, 60, False),
        ("staging", False, False, 60, False),
        ("staging", False, True, 60, True),
    ],
)
def test_connect_missing_visits(
    settings, environment, enabled, cast, onboarding_days, expected
):
    from crush_lu.models import PlaygroundAccount
    from crush_lu.services.crush_connect import (
        filter_catalogue_eligible,
        is_catalogue_eligible,
    )

    settings.DJANGO_ENV = environment
    settings.CRUSH_CONNECT_REQUIRE_ACTIVITY = False
    settings.MAXLOOKING_PRODUCTION_ENABLED = False
    settings.POWERUP_ID_DASHBOARD_ENABLED = enabled
    user = _make_cycle_user("legacy_activity")
    membership = user.crush_connect_membership
    membership.onboarded_at = timezone.now() - timedelta(days=onboarding_days)
    membership.save(update_fields=["onboarded_at"])
    if cast:
        PlaygroundAccount.objects.create(user=user, kind=PlaygroundAccount.KIND_CAST)
    users = type(user).objects.filter(pk=user.pk)
    assert is_catalogue_eligible(users.get()) is expected
    assert filter_catalogue_eligible(users).exists() is expected


@pytest.mark.django_db
@pytest.mark.parametrize("lost", ["photo", "consent"])
def test_unavailable_requester_gets_recovery_guidance_without_spending_request(
    client, settings, lost
):
    settings.CRUSH_CONNECT_LAUNCHED = True
    me = _make_cycle_user("recover_sender")
    target = _make_cycle_user("recover_target", gender="F")
    session, card = _reviewable_session_with_card(me, target)
    deadline = session.review_expires_at
    _login_eligible(client, me)
    assert client.get(WEEK_REVIEW_URL).status_code == 200
    if lost == "consent":
        me.crush_connect_membership.photo_share_consent = False
        me.crush_connect_membership.save(update_fields=["photo_share_consent"])
    else:
        me.crushprofile.photo_1 = ""
        me.crushprofile.save(update_fields=["photo_1"])
    response = client.post(f"/en/crush-connect/week/review/{card.pk}/request/")
    assert response.status_code == 302
    assert response.url == "/en/crush-connect/home/"
    feedback = " ".join(str(message) for message in get_messages(response.wsgi_request))
    assert "Check your photo, sharing consent and verification" in feedback
    assert not session.weekly_requests.exists()
    session.refresh_from_db()
    assert session.review_expires_at == deadline


@pytest.mark.django_db
def test_daily_progress_and_next_card_exclude_revoked_photo_consent(client, settings):
    settings.CRUSH_CONNECT_LAUNCHED = True
    me = _make_cycle_user("daily_visibility")
    targets = _seed_cycle_pool(me, n=3)
    session = ConnectWeekSession.objects.create(user=me)
    cards = [
        ConnectCycleCard.objects.create(
            session=session,
            day_number=1,
            card_index=index + 1,
            target_user=target,
            generated_date=timezone.localdate(),
            is_completed=(index == 1),
        )
        for index, target in enumerate(targets)
    ]
    targets[0].crush_connect_membership.photo_share_consent = False
    targets[0].crush_connect_membership.save(update_fields=["photo_share_consent"])
    _login_eligible(client, me)
    response = client.get(WEEK_HOME_URL)
    assert response.status_code == 200
    assert [card.pk for card in response.context["cards"]] == [cards[1].pk, cards[2].pk]
    assert response.context["next_card_id"] == cards[2].pk
    assert response.context["completed_count"] == 1
    ConnectCycleCard.objects.filter(pk=cards[2].pk).update(is_completed=True)
    complete = client.get(WEEK_HOME_URL)
    assert complete.context["next_card_id"] is None
    assert complete.context["completed_count"] == 2
    from crush_lu.services.connect_summary import get_connect_summary

    summary = get_connect_summary(me)
    assert summary["daily_total"] == summary["daily_completed"] == 2


@pytest.mark.django_db
def test_review_highlight_is_visible_without_expanding_the_card(client, settings):
    """UX Wave 3 · WP12 (6-06): the review grid renders always-visible
    <article> cards (no collapsed <details>/<summary> hiding the highlight
    badge or photo behind a click)."""
    settings.CRUSH_CONNECT_LAUNCHED = True
    me = _make_cycle_user("highlight_viewer")
    target = _make_cycle_user("highlight_target", gender="F")
    session, _ = _reviewable_session_with_card(me, target)
    session.compatibility_highlight_user = target
    session.save(update_fields=["compatibility_highlight_user"])
    _login_eligible(client, me)
    response = client.get(WEEK_REVIEW_URL)
    body = response.content.decode()
    assert "<details" not in body
    assert "Suggested connection" in body


@pytest.mark.django_db
@pytest.mark.parametrize("when", ["before_open", "after_open"])
@pytest.mark.parametrize("loss", ["consent", "identity", "block", "coach"])
def test_highlight_tracks_visible_completed_cards(client, settings, when, loss):
    from crush_lu.models import CrushCoach
    from crush_lu.services.blocking import apply_block

    settings.CRUSH_CONNECT_LAUNCHED = True
    viewer = _make_cycle_user("rerank_viewer")
    targets = _seed_cycle_pool(viewer, n=2)
    session = ConnectWeekSession.objects.create(user=viewer)
    ConnectWeekSession.objects.filter(pk=session.pk).update(
        started_at=_local_noon_days_ago(CYCLE_LENGTH_DAYS)
    )
    for index, target in enumerate(targets):
        ConnectCycleCard.objects.create(
            session=session,
            day_number=1,
            card_index=index + 1,
            target_user=target,
            generated_date=timezone.localdate(),
            is_completed=True,
            answers_json={"gate_align": 3 if index == 0 else 0},
        )
    _login_eligible(client, viewer)
    if when == "after_open":
        first = client.get(WEEK_REVIEW_URL)
        assert first.context["highlight_user_id"] == targets[0].pk
    target = targets[0]
    if loss == "consent":
        target.crush_connect_membership.photo_share_consent = False
        target.crush_connect_membership.save(update_fields=["photo_share_consent"])
    elif loss == "identity":
        type(target.crushprofile).objects.filter(user=target).update(
            verification_status="unverified", is_approved=False
        )
    elif loss == "block":
        apply_block(target, viewer)
    else:
        coach = CrushCoach.objects.create(user=target, is_active=True)
        viewer.crushprofile.assigned_coach = coach
        viewer.crushprofile.save(update_fields=["assigned_coach"])
    response = client.get(WEEK_REVIEW_URL)
    assert response.status_code == 200
    assert response.context["highlight_user_id"] == targets[1].pk
    session.refresh_from_db()
    assert session.compatibility_highlight_user_id == targets[1].pk
    assert len(response.context["review_items"]) == 1


@pytest.mark.django_db
def test_inbox_profile_interests_are_prefetched(settings, django_assert_num_queries):
    settings.CRUSH_CONNECT_LAUNCHED = True
    recipient = _make_cycle_user("inbox_recipient", gender="F")
    for index in range(3):
        sender = _make_cycle_user(f"inbox_sender_{index}")
        session, card = _reviewable_session_with_card(sender, recipient)
        send_weekly_request(session, sender, recipient)
    requests = get_pending_inbox(recipient)
    assert len(requests) == 3
    with django_assert_num_queries(0):
        for pending in requests:
            list(pending.requester.crush_connect_membership.interests.all())


@pytest.mark.django_db
def test_review_confirmation_uses_member_name_fallback(client, settings):
    settings.CRUSH_CONNECT_LAUNCHED = True
    member = _make_cycle_user("review_viewer")
    target = _make_cycle_user("unnamed", gender="F")
    target.first_name = ""
    target.save(update_fields=["first_name"])
    _reviewable_session_with_card(member, target)
    _login_eligible(client, member)
    body = client.get(WEEK_REVIEW_URL).content.decode()
    assert "Choose A member" in body
    assert "Send your one weekly request to A member?" in body


# ---------------------------------------------------------------------------
# Eligible pool
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_pool_empty_without_cycle_access(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    # LuxID only, no event attendance — in the candidate pool but not
    # cycle-eligible in beta (see ConnectPhaseGatingTests).
    me = _make_user(username="luxid_only", premium=False)
    assert list(get_cycle_eligible_pool(me)) == []


@pytest.mark.django_db
def test_pool_includes_event_verified_target_with_gate_questions(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target", gender="F")
    _set_gate_questions(target)
    assert target in get_cycle_eligible_pool(me)


@pytest.mark.django_db
def test_pool_excludes_target_without_gate_questions(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")  # never picked 3 gate questions
    assert target not in get_cycle_eligible_pool(me)


@pytest.mark.django_db
def test_pool_excludes_recently_carded_target(settings):
    """A recently assigned card stays excluded after its session ends."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    _set_gate_questions(target)
    old_session = ConnectWeekSession.objects.create(
        user=me, status=ConnectWeekSession.Status.COMPLETED
    )
    ConnectCycleCard.objects.create(
        session=old_session,
        day_number=1,
        card_index=1,
        target_user=target,
        generated_date=timezone.localdate(),
    )
    assert target not in get_cycle_eligible_pool(me)


@pytest.mark.django_db
def test_pool_excludes_pair_exclusion(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    _set_gate_questions(target)
    ConnectPairExclusion.exclude_pair(
        me, target, reason=ConnectPairExclusion.Reason.REQUEST_DECLINED
    )
    assert target not in get_cycle_eligible_pool(me)


@pytest.mark.django_db
def test_pool_excludes_reverse_direction_pending_and_accepted_requesters(settings):
    """Cross-cycle freshness is bidirectional: if `sender` already carded and
    sent `me` a request, `me` must not later draw `sender` as a "fresh"
    stranger card in `me`'s own cycle — `me` never carded `sender`, so the
    forward `already_carded_ids` check alone would miss this."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    pending_sender = _make_cycle_user("pending_sender")
    accepted_sender = _make_cycle_user("accepted_sender")
    # Both must have gate questions, or they'd already be excluded from me's
    # pool by the GATE_QUESTION_COUNT filter regardless of this fix.
    _set_gate_questions(pending_sender)
    _set_gate_questions(accepted_sender)

    session1, _card1 = _reviewable_session_with_card(pending_sender, me)
    send_weekly_request(session1, pending_sender, me)

    session2, _card2 = _reviewable_session_with_card(accepted_sender, me)
    req2 = send_weekly_request(session2, accepted_sender, me)
    respond_to_weekly_request(req2, accept=True)

    pool = get_cycle_eligible_pool(me)
    assert pending_sender not in pool
    assert accepted_sender not in pool


# ---------------------------------------------------------------------------
# Session lifecycle + daily cards
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_get_or_create_active_session_is_idempotent():
    me = _make_cycle_user("me")
    s1 = get_or_create_active_session(me)
    s2 = get_or_create_active_session(me)
    assert s1.pk == s2.pk


@pytest.mark.django_db
def test_todays_cards_generated_and_idempotent(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=5)
    session = get_or_create_active_session(me)

    cards_1 = get_or_create_todays_cards(session)
    cards_2 = get_or_create_todays_cards(session)

    assert len(cards_1) == CARDS_PER_DAY
    assert [c.pk for c in cards_1] == [c.pk for c in cards_2]


@pytest.mark.django_db
def test_todays_cards_fewer_when_pool_smaller_than_cards_per_day(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=CARDS_PER_DAY - 1)
    session = get_or_create_active_session(me)
    cards = get_or_create_todays_cards(session)
    assert len(cards) == CARDS_PER_DAY - 1


@pytest.mark.django_db
def test_sync_session_state_advances_day_and_expires_missed_cards(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=5)
    session = get_or_create_active_session(me)
    cards = get_or_create_todays_cards(session)
    assert session.current_day_number == 1

    # 2 full days elapse without answering — day 1's cards expire, unreachable.
    ConnectWeekSession.objects.filter(pk=session.pk).update(
        started_at=_local_noon_days_ago(2)
    )
    session.refresh_from_db()
    session = sync_session_state(session)

    assert session.current_day_number == 3
    for card in cards:
        card.refresh_from_db()
        assert card.is_expired is True


@pytest.mark.django_db
def test_sync_session_state_opens_review_after_last_day(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=3)
    session = get_or_create_active_session(me)
    cards = get_or_create_todays_cards(session)
    for card in cards:
        _answer_all(card)

    ConnectWeekSession.objects.filter(pk=session.pk).update(
        started_at=_local_noon_days_ago(CYCLE_LENGTH_DAYS)
    )
    session.refresh_from_db()
    session = sync_session_state(session)

    assert session.status == ConnectWeekSession.Status.REVIEW_OPEN
    assert session.is_review_active
    assert session.compatibility_highlight_user_id in [c.target_user_id for c in cards]


@pytest.mark.django_db
def test_sync_session_state_closes_review_after_24h():
    me = _make_cycle_user("me")
    session = ConnectWeekSession.objects.create(user=me)
    session.open_weekly_review()
    assert session.is_review_open is True
    ConnectWeekSession.objects.filter(pk=session.pk).update(
        review_expires_at=timezone.now() - timedelta(minutes=1)
    )
    session.refresh_from_db()

    session = sync_session_state(session)
    assert session.status == ConnectWeekSession.Status.COMPLETED
    # Regression: is_review_open is surfaced as an admin list_filter — it
    # must flip back to False on close, or every ever-reviewed session
    # (there's no sweep command; this only runs lazily on visit) reads as
    # "review still open" forever.
    assert session.is_review_open is False
    session.refresh_from_db()
    assert session.is_review_open is False


@pytest.mark.django_db
def test_sync_session_state_is_idempotent_for_terminal_sessions():
    me = _make_cycle_user("me")
    session = ConnectWeekSession.objects.create(
        user=me, status=ConnectWeekSession.Status.COMPLETED
    )
    returned = sync_session_state(session)
    assert returned.status == ConnectWeekSession.Status.COMPLETED


# ---------------------------------------------------------------------------
# Backdating across daylight-saving changes
# ---------------------------------------------------------------------------

# Instants where n x 24 hours back is not n local calendar days back (see
# ``_local_noon_days_ago``): 23:30 CET on the 25-hour 2026-10-25, and 00:30
# CEST on 2027-03-29, after the 23-hour day. Backdating with ``timedelta``
# failed 12 Connect Week tests on the first of those evenings. Time is
# frozen so both changeovers are tested on any date.
DST_WINDOW_INSTANTS = [
    pytest.param(datetime(2026, 10, 25, 22, 30, tzinfo=dt_timezone.utc), id="autumn"),
    pytest.param(datetime(2027, 3, 28, 22, 30, tzinfo=dt_timezone.utc), id="spring"),
]


@pytest.mark.django_db
@pytest.mark.parametrize("now", DST_WINDOW_INSTANTS)
def test_backdated_session_advances_by_calendar_days_across_dst(settings, mocker, now):
    mocker.patch("django.utils.timezone.now", return_value=now)
    two_days_ago = timezone.localdate() - timedelta(days=2)
    # The frozen instant really sits in the window.
    assert timezone.localtime(now - timedelta(days=2)).date() != two_days_ago
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=5)
    session = get_or_create_active_session(me)
    cards = get_or_create_todays_cards(session)

    ConnectWeekSession.objects.filter(pk=session.pk).update(
        started_at=_local_noon_days_ago(2)
    )
    session.refresh_from_db()
    assert timezone.localtime(session.started_at).date() == two_days_ago
    session = sync_session_state(session)

    assert session.status == ConnectWeekSession.Status.ACTIVE
    assert session.current_day_number == 3
    for card in cards:
        card.refresh_from_db()
        assert card.is_expired is True


@pytest.mark.django_db
@pytest.mark.parametrize("now", DST_WINDOW_INSTANTS)
def test_backdated_session_opens_review_page_across_dst(client, settings, mocker, now):
    mocker.patch("django.utils.timezone.now", return_value=now)
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=3)
    session = get_or_create_active_session(me)
    for card in get_or_create_todays_cards(session):
        _answer_all(card)
    ConnectWeekSession.objects.filter(pk=session.pk).update(
        started_at=_local_noon_days_ago(CYCLE_LENGTH_DAYS)
    )
    _login_eligible(client, me)

    resp = client.get(WEEK_REVIEW_URL)

    assert resp.status_code == 200
    assert "Suggested connection" in resp.content.decode()
    session.refresh_from_db()
    assert session.status == ConnectWeekSession.Status.REVIEW_OPEN


# ---------------------------------------------------------------------------
# One-or-none weekly request
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_can_send_weekly_request_requires_review_open():
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session = ConnectWeekSession.objects.create(user=me)  # still ACTIVE
    ConnectCycleCard.objects.create(
        session=session,
        day_number=1,
        card_index=1,
        target_user=target,
        generated_date=timezone.localdate(),
        is_completed=True,
    )
    assert can_send_weekly_request(session, me, target) == (False, "review_closed")


@pytest.mark.django_db
def test_send_weekly_request_requires_completed_card():
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session = ConnectWeekSession.objects.create(user=me)
    session.open_weekly_review()
    ConnectCycleCard.objects.create(
        session=session,
        day_number=1,
        card_index=1,
        target_user=target,
        generated_date=timezone.localdate(),
        is_completed=False,
    )
    with pytest.raises(ValueError, match="not_in_review"):
        send_weekly_request(session, me, target)


@pytest.mark.django_db
def test_can_send_weekly_request_rejects_ineligible_recipient():
    """A completed card is an immutable snapshot — the target may have lost
    catalogue eligibility (here: coach-excluded) since it was generated.
    Covers the live recipient eligibility re-check."""
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    target.crush_connect_membership.excluded_by_coach = True
    target.crush_connect_membership.save(update_fields=["excluded_by_coach"])

    assert can_send_weekly_request(session, me, target) == (
        False,
        "recipient_unavailable",
    )
    with pytest.raises(ValueError, match="recipient_unavailable"):
        send_weekly_request(session, me, target)


def _make_assigned_coach_pair(member, coach_user):
    """Make ``coach_user`` the CrushCoach assigned to ``member`` — the one
    relationship that must never become a romantic pairing surface (see
    services.crush_connect.is_assigned_coach_pair)."""
    from crush_lu.models import CrushCoach

    coach = CrushCoach.objects.create(
        user=coach_user,
        bio="x",
        specializations="General",
        phone_number="+352999999",
        is_active=True,
    )
    member.crushprofile.assigned_coach = coach
    member.crushprofile.save(update_fields=["assigned_coach"])
    return coach


@pytest.mark.django_db
def test_can_send_weekly_request_rejects_assigned_coach_pair():
    """get_cycle_eligible_pool only excludes coach/member pairs at
    card-generation time; a coach assignment made after (a door check-in
    during the review window) must retire the completed card too, not just
    hide it from future pools. Covers the live pair-safety re-check."""
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    _make_assigned_coach_pair(me, target)

    assert can_send_weekly_request(session, me, target) == (
        False,
        "recipient_unavailable",
    )
    with pytest.raises(ValueError, match="recipient_unavailable"):
        send_weekly_request(session, me, target)


@pytest.mark.django_db
def test_send_weekly_request_enforces_one_or_none():
    me = _make_cycle_user("me")
    t1 = _make_cycle_user("t1")
    t2 = _make_cycle_user("t2")
    session = ConnectWeekSession.objects.create(user=me)
    session.open_weekly_review()
    ConnectCycleCard.objects.create(
        session=session,
        day_number=1,
        card_index=1,
        target_user=t1,
        generated_date=timezone.localdate(),
        is_completed=True,
    )
    ConnectCycleCard.objects.create(
        session=session,
        day_number=1,
        card_index=2,
        target_user=t2,
        generated_date=timezone.localdate(),
        is_completed=True,
    )

    req = send_weekly_request(session, me, t1)
    assert req.status == ConnectWeeklyRequest.Status.PENDING
    with pytest.raises(ValueError, match="already_sent"):
        send_weekly_request(session, me, t2)


@pytest.mark.django_db
def test_respond_accept_creates_chat():
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)

    updated = respond_to_weekly_request(req, accept=True)

    assert updated.status == ConnectWeeklyRequest.Status.ACCEPTED
    chat = ConnectTemporaryChat.objects.get(request=req)
    assert {chat.participant_1_id, chat.participant_2_id} == {me.pk, target.pk}


@pytest.mark.django_db
def test_respond_accept_leaves_pending_when_requester_lost_eligibility():
    """An accept must NOT fall through to the decline branch when the
    requester lost eligibility since sending (coach exclusion here) — that
    would permanently exclude the pair over what's often a recoverable,
    transient state. The response must remain atomic."""
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    me.crush_connect_membership.excluded_by_coach = True
    me.crush_connect_membership.save(update_fields=["excluded_by_coach"])

    updated = respond_to_weekly_request(req, accept=True)

    assert updated.status == ConnectWeeklyRequest.Status.PENDING
    assert not ConnectTemporaryChat.objects.filter(request=req).exists()
    assert not ConnectPairExclusion.are_excluded(me, target)


@pytest.mark.django_db
def test_respond_accept_leaves_pending_when_pair_becomes_assigned_coach():
    """A coach assignment made during the 24h response window (door
    check-in) must block the accept the same way a lost-eligibility state
    does — no chat, no permanent exclusion, request stays PENDING."""
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    _make_assigned_coach_pair(me, target)

    updated = respond_to_weekly_request(req, accept=True)

    assert updated.status == ConnectWeeklyRequest.Status.PENDING
    assert not ConnectTemporaryChat.objects.filter(request=req).exists()
    assert not ConnectPairExclusion.are_excluded(me, target)


@pytest.mark.django_db
def test_respond_decline_creates_permanent_pair_exclusion():
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)

    updated = respond_to_weekly_request(req, accept=False)

    assert updated.status == ConnectWeeklyRequest.Status.DECLINED
    assert ConnectPairExclusion.are_excluded(me, target)
    assert not ConnectTemporaryChat.objects.filter(request=req).exists()


@pytest.mark.django_db
def test_respond_decline_rolls_back_status_on_exclusion_write_failure():
    """The decline branch's status save + exclude_pair() are one atomic
    unit: this function only acts on status == PENDING, so a write that left
    DECLINED without the exclusion row would never be retried by any future
    call — a mid-write failure must roll the status back to PENDING instead
    of stranding the pair un-excluded forever."""
    from unittest.mock import patch

    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)

    with patch(
        "crush_lu.models.crush_connect_cycle.ConnectPairExclusion.exclude_pair",
        side_effect=RuntimeError("simulated DB failure"),
    ):
        with pytest.raises(RuntimeError):
            respond_to_weekly_request(req, accept=False)

    req.refresh_from_db()
    assert req.status == ConnectWeeklyRequest.Status.PENDING
    assert not ConnectPairExclusion.are_excluded(me, target)


@pytest.mark.django_db
def test_sync_request_state_expires_stale_pending_request():
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    ConnectWeeklyRequest.objects.filter(pk=req.pk).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    req.refresh_from_db()

    updated = sync_request_state(req)

    assert updated.status == ConnectWeeklyRequest.Status.EXPIRED
    assert ConnectPairExclusion.are_excluded(me, target)


@pytest.mark.django_db
def test_sync_request_state_rolls_back_status_on_exclusion_write_failure():
    """Same atomicity guarantee as the decline path, for the expiry path:
    a failure between the status save and exclude_pair() must roll back to
    PENDING so the next sync_request_state call retries both writes,
    instead of leaving an EXPIRED request whose exclusion never gets
    written (the entry guard only matches status == PENDING)."""
    from unittest.mock import patch

    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    ConnectWeeklyRequest.objects.filter(pk=req.pk).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    req.refresh_from_db()

    with patch(
        "crush_lu.models.crush_connect_cycle.ConnectPairExclusion.exclude_pair",
        side_effect=RuntimeError("simulated DB failure"),
    ):
        with pytest.raises(RuntimeError):
            sync_request_state(req)

    req.refresh_from_db()
    assert req.status == ConnectWeeklyRequest.Status.PENDING
    assert not ConnectPairExclusion.are_excluded(me, target)


@pytest.mark.django_db
def test_get_pending_inbox_excludes_resolved_and_blocked():
    from crush_lu.models import UserBlock

    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)

    assert list(get_pending_inbox(target)) == [req]

    respond_to_weekly_request(req, accept=True)
    assert list(get_pending_inbox(target)) == []

    # A second, blocked sender's pending request never appears in the inbox.
    blocked_sender = _make_cycle_user("blocked_sender")
    session2, _card2 = _reviewable_session_with_card(blocked_sender, target)
    req2 = send_weekly_request(session2, blocked_sender, target)
    UserBlock.objects.create(blocker=target, blocked=blocked_sender)
    assert req2 not in get_pending_inbox(target)


@pytest.mark.django_db
def test_get_pending_inbox_excludes_ineligible_requester():
    """A pending request from a requester who has since lost catalogue
    eligibility (coach-excluded here) must not be offered for accept —
    mirrors the live catalogue eligibility re-check."""
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    assert list(get_pending_inbox(target)) == [req]

    me.crush_connect_membership.excluded_by_coach = True
    me.crush_connect_membership.save(update_fields=["excluded_by_coach"])

    assert list(get_pending_inbox(target)) == []


@pytest.mark.django_db
def test_get_pending_inbox_excludes_assigned_coach_pair():
    """A coach assignment made during the 24h response window must hide the
    request from the inbox listing too, not just block the accept action —
    mirrors the shared assigned-coach pair exclusion."""
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, _card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    assert list(get_pending_inbox(target)) == [req]

    _make_assigned_coach_pair(target, me)

    assert list(get_pending_inbox(target)) == []


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_week_home_requires_login(client):
    resp = client.get(WEEK_HOME_URL)
    assert resp.status_code in (302, 301)


@pytest.mark.django_db
def test_week_home_redirects_luxid_only_candidate_to_teaser(client, settings):
    """A LuxID-only candidate has no Cycle access even in beta —
    cycle_access_open widens to event-verified members, not to everyone in
    the candidate pool."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_user(username="luxid_only", premium=False)
    _login_eligible(client, me)

    resp = client.get(WEEK_HOME_URL)

    assert resp.status_code in (302, 301)
    assert CONNECT_TEASER_URL in resp.url


@pytest.mark.django_db
def test_week_home_renders_cards_for_event_verified_member(client, settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=3)
    _login_eligible(client, me)

    resp = client.get(WEEK_HOME_URL)

    assert resp.status_code == 200
    assert ConnectWeekSession.objects.filter(user=me).exists()
    assert ConnectCycleCard.objects.filter(session__user=me).count() == CARDS_PER_DAY


@pytest.mark.django_db
def test_week_card_answer_view_records_and_redirects(client, settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=3)
    _login_eligible(client, me)
    client.get(WEEK_HOME_URL)  # triggers session + card generation
    card = ConnectCycleCard.objects.filter(session__user=me).first()
    membership = card.target_user.crush_connect_membership
    data = {
        f"answer_{gq.question_id}": "yes" for gq in membership.active_gate_questions
    }

    resp = client.post(f"/en/crush-connect/week/card/{card.pk}/answer/", data)

    assert resp.status_code in (302, 301)
    card.refresh_from_db()
    assert card.is_completed is True


@pytest.mark.django_db
def test_week_card_answer_view_rejects_empty_gate_questions(client, settings):
    """If the target's gate questions are gone by the time the POST lands
    (re-picked, or a direct/racy POST with no prior render), the view must
    NOT silently complete the card with zero recorded guesses — there's
    nothing to score and it would burn that day's card slot for nothing."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=3)
    _login_eligible(client, me)
    client.get(WEEK_HOME_URL)  # triggers session + card generation
    card = ConnectCycleCard.objects.filter(session__user=me).first()
    card.target_user.crush_connect_membership.gate_questions.all().delete()

    resp = client.post(f"/en/crush-connect/week/card/{card.pk}/answer/", {})

    assert resp.status_code in (302, 301)
    card.refresh_from_db()
    assert card.is_completed is False
    assert card.answers_json == {}


@pytest.mark.django_db
def test_week_review_redirects_home_while_active(client, settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=3)
    _login_eligible(client, me)
    client.get(WEEK_HOME_URL)

    resp = client.get(WEEK_REVIEW_URL)

    assert resp.status_code in (302, 301)
    assert WEEK_HOME_URL in resp.url


@pytest.mark.django_db
def test_week_review_renders_highlight_after_day_seven(client, settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=3)
    session = get_or_create_active_session(me)
    for card in get_or_create_todays_cards(session):
        _answer_all(card)
    ConnectWeekSession.objects.filter(pk=session.pk).update(
        started_at=_local_noon_days_ago(CYCLE_LENGTH_DAYS)
    )
    _login_eligible(client, me)

    resp = client.get(WEEK_REVIEW_URL)

    assert resp.status_code == 200
    assert "Suggested connection" in resp.content.decode()


@pytest.mark.django_db
def test_week_review_shows_stored_guess_not_targets_current_questions(client, settings):
    """The review must render the question text the member actually
    answered (from the card's stored answers_json), not the target's LIVE
    gate questions — those may have been re-picked since. Also verifies the
    guess (Yes/No) is shown, and the review no longer needs the target's
    live CrushConnectMembership.active_gate_questions at all."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    original_questions = _set_gate_questions(target, answers=[True, True, True])
    session, card = _reviewable_session_with_card(me, target)
    record_card_answer(card, {q.pk: True for q in original_questions})

    # Target re-picks their 3 gate questions after being answered.
    from crush_lu.models import ConnectQuestion, MemberGateQuestion

    replacement_questions = list(
        ConnectQuestion.objects.filter(is_active=True).exclude(
            pk__in=[q.pk for q in original_questions]
        )[:3]
    )
    assert len(replacement_questions) == 3, "fixture needs >=6 active questions"
    membership = target.crush_connect_membership
    membership.gate_questions.all().delete()
    for position, q in enumerate(replacement_questions, start=1):
        MemberGateQuestion.objects.create(
            membership=membership, question=q, position=position, owner_answer=True
        )

    _login_eligible(client, me)
    resp = client.get(WEEK_REVIEW_URL)
    body = resp.content.decode()

    assert resp.status_code == 200
    for q in original_questions:
        assert q.text in body
    for q in replacement_questions:
        assert q.text not in body


@pytest.mark.django_db
def test_week_review_view_syncs_stale_sent_request(client, settings):
    """The requester's own review page is the one page they reliably visit —
    it must flip a stale PENDING request to EXPIRED (and write the
    ConnectPairExclusion) rather than showing "waiting" forever."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    ConnectWeeklyRequest.objects.filter(pk=req.pk).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    _login_eligible(client, me)

    resp = client.get(WEEK_REVIEW_URL)

    assert resp.status_code == 200
    req.refresh_from_db()
    assert req.status == ConnectWeeklyRequest.Status.EXPIRED
    assert ConnectPairExclusion.are_excluded(me, target)
    assert "expired without a response" in resp.content.decode()


@pytest.mark.django_db
def test_week_request_send_view_creates_request(client, settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, card = _reviewable_session_with_card(me, target)
    _login_eligible(client, me)

    resp = client.post(f"/en/crush-connect/week/review/{card.pk}/request/")

    assert resp.status_code in (302, 301)
    assert ConnectWeeklyRequest.objects.filter(
        session=session, recipient=target
    ).exists()


@pytest.mark.django_db
def test_week_inbox_reachable_by_luxid_only_recipient(client, settings):
    """Correction: the inbox is NOT gated by cycle_access_open — the trust
    table lets a LuxID-only member accept and chat even though they can't
    browse or send from the Cycle themselves."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    recipient = _make_user(username="luxid_only", premium=False)
    session, card = _reviewable_session_with_card(me, recipient)
    send_weekly_request(session, me, recipient)

    _login_eligible(client, recipient)
    resp = client.get(WEEK_INBOX_URL)

    assert resp.status_code == 200
    assert me.first_name in resp.content.decode()


@pytest.mark.django_db
def test_week_request_respond_accept_view(client, settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    _login_eligible(client, target)

    resp = client.post(
        f"/en/crush-connect/week/inbox/{req.pk}/respond/", {"action": "accept"}
    )

    assert resp.status_code in (302, 301)
    req.refresh_from_db()
    assert req.status == ConnectWeeklyRequest.Status.ACCEPTED


@pytest.mark.django_db
def test_week_request_respond_decline_noop_does_not_claim_declined(client, settings):
    """When a decline POST arrives for a request that's already resolved
    (e.g. accepted from a second tab), respond_to_weekly_request no-ops and
    leaves the request ACCEPTED — a ConnectTemporaryChat already exists and
    no exclusion should ever be written for this pair. The view must reflect
    the ACTUAL resulting status, not the requested action: showing
    "Declined — they won't be told" here would be false (nothing was
    declined). Before the fix, the decline branch showed that message
    unconditionally regardless of respond_to_weekly_request's actual
    (no-op) outcome."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    respond_to_weekly_request(req, accept=True)  # resolved out-of-band
    _login_eligible(client, target)

    resp = client.post(
        f"/en/crush-connect/week/inbox/{req.pk}/respond/", {"action": "decline"}
    )

    assert resp.status_code in (302, 301)
    req.refresh_from_db()
    assert req.status == ConnectWeeklyRequest.Status.ACCEPTED
    assert not ConnectPairExclusion.are_excluded(me, target)
    messages_list = [str(m) for m in get_messages(resp.wsgi_request)]
    assert not any("Declined" in m for m in messages_list)


@pytest.mark.django_db
def test_week_request_respond_gated_by_candidate_access_open(client, settings):
    """connect_week_request_respond must check candidate_access_open() like
    connect_week_inbox does (its docstring claims the same gate) — not just
    is_catalogue_eligible, which alone says nothing about whether the phase
    is even open yet."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    target = _make_cycle_user("target")
    session, card = _reviewable_session_with_card(me, target)
    req = send_weekly_request(session, me, target)
    _login_eligible(client, target)

    settings.CRUSH_CONNECT_CANDIDATE_OPEN = False
    settings.CRUSH_CONNECT_LAUNCHED = False

    resp = client.post(
        f"/en/crush-connect/week/inbox/{req.pk}/respond/", {"action": "accept"}
    )

    assert resp.status_code in (302, 301)
    assert CONNECT_TEASER_URL in resp.url
    req.refresh_from_db()
    assert req.status == ConnectWeeklyRequest.Status.PENDING


@pytest.mark.django_db
def test_daily_progress_and_read_only_completed_card(client, settings):
    settings.CRUSH_CONNECT_LAUNCHED = True
    me = _make_cycle_user("progress", preferred_genders=["F"])
    _seed_cycle_pool(me, n=3)
    _login_eligible(client, me)
    response = client.get(WEEK_HOME_URL)
    card = response.context["cards"][0]
    _answer_all(card)
    response = client.get(WEEK_HOME_URL)
    assert response.context["completed_count"] == 1
    assert response.context["next_card_id"] != card.pk
    assert f"1 of {CARDS_PER_DAY} completed" in response.content.decode()
    assert "All available cards are complete" not in response.content.decode()


@pytest.mark.django_db
def test_weekly_send_rechecks_requester_consent_from_database():
    me = _make_cycle_user("stale_sender")
    target = _make_cycle_user("recipient")
    session, _ = _reviewable_session_with_card(me, target)
    type(me.crush_connect_membership).objects.filter(user=me).update(
        photo_share_consent=False
    )
    with pytest.raises(ValueError, match="requester_unavailable"):
        send_weekly_request(session, me, target)
    assert not session.weekly_requests.exists()


@pytest.mark.django_db
def test_stale_decline_cannot_overwrite_an_accepted_request():
    me = _make_cycle_user("request_sender")
    target = _make_cycle_user("request_recipient")
    session, _ = _reviewable_session_with_card(me, target)
    request = send_weekly_request(session, me, target)
    stale = ConnectWeeklyRequest.objects.get(pk=request.pk)
    respond_to_weekly_request(request, accept=True)
    result = respond_to_weekly_request(stale, accept=False)
    assert result.status == ConnectWeeklyRequest.Status.ACCEPTED
    assert not ConnectPairExclusion.are_excluded(me, target)
    assert ConnectTemporaryChat.objects.filter(request=request).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("accept", [True, False])
def test_request_response_locks_only_request_row_with_nullable_relations(
    mocker, accept
):
    sender = _make_cycle_user("response_lock_sender")
    recipient = _make_cycle_user("response_lock_recipient")
    session, _ = _reviewable_session_with_card(sender, recipient)
    request = send_weekly_request(session, sender, recipient)
    lock = mocker.spy(ConnectWeeklyRequest.objects, "select_for_update")
    result = respond_to_weekly_request(request, accept=accept)
    assert result.status == ("accepted" if accept else "declined")
    assert lock.call_count >= 1
    # SQLite ignores locking; guard PostgreSQL's nullable outer-join restriction.
    assert all(call.kwargs == {"of": ("self",)} for call in lock.call_args_list)


@pytest.mark.django_db
def test_weekly_send_locks_session_before_checking_limit(mocker):
    from django.db import connection
    from crush_lu.services import connect_cycle

    me = _make_cycle_user("locked_sender")
    target = _make_cycle_user("locked_recipient")
    session, _ = _reviewable_session_with_card(me, target)
    lock = mocker.spy(ConnectWeekSession.objects, "select_for_update")
    original = connect_cycle.can_send_weekly_request

    def check(*args):
        assert connection.in_atomic_block
        assert lock.call_count == 1
        return original(*args)

    mocker.patch.object(connect_cycle, "can_send_weekly_request", side_effect=check)
    send_weekly_request(session, me, target)


@pytest.mark.django_db
def test_stored_cards_hide_revoked_photo_consent_in_review_and_summary():
    from crush_lu.services.connect_cycle import get_review_cards
    from crush_lu.services.connect_summary import get_connect_summary

    me = _make_cycle_user("private_viewer")
    target = _make_cycle_user("private_target")
    session, _ = _reviewable_session_with_card(me, target)
    membership = target.crush_connect_membership
    membership.photo_share_consent = False
    membership.save(update_fields=["photo_share_consent"])
    assert get_review_cards(session) == []
    assert get_connect_summary(me)["daily_total"] == 0


@pytest.mark.django_db
def test_week_home_progress_dots_follow_cycle_length(client, settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    _seed_cycle_pool(me, n=CARDS_PER_DAY)
    _login_eligible(client, me)

    resp = client.get(WEEK_HOME_URL)

    assert resp.status_code == 200
    assert list(resp.context["cycle_days"]) == list(range(1, CYCLE_LENGTH_DAYS + 1))
    assert resp.context["cycle_length"] == CYCLE_LENGTH_DAYS


@pytest.mark.django_db
def test_in_flight_longer_cycle_lands_in_review_with_late_cards_settled(settings):
    """A session that started under a longer cycle (the 7 -> 5 day change
    shipped with 35 sessions in flight) and already sits past the new last
    day: the next sync opens the review, keeps its completed late-day card in
    the review grid, and expires the incomplete one instead of leaving it
    live forever behind a review."""
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    me = _make_cycle_user("me")
    targets = _seed_cycle_pool(me, n=2)
    session = ConnectWeekSession.objects.create(user=me)
    ConnectWeekSession.objects.filter(pk=session.pk).update(
        started_at=_local_noon_days_ago(CYCLE_LENGTH_DAYS + 3),
        current_day_number=CYCLE_LENGTH_DAYS + 2,
    )
    late_day = CYCLE_LENGTH_DAYS + 1
    done = ConnectCycleCard.objects.create(
        session=session,
        day_number=late_day,
        card_index=1,
        target_user=targets[0],
        generated_date=timezone.localdate(),
        is_completed=True,
        completed_at=timezone.now(),
    )
    missed = ConnectCycleCard.objects.create(
        session=session,
        day_number=late_day,
        card_index=2,
        target_user=targets[1],
        generated_date=timezone.localdate(),
    )

    session.refresh_from_db()
    session = sync_session_state(session)

    assert session.status == ConnectWeekSession.Status.REVIEW_OPEN
    assert session.current_day_number == CYCLE_LENGTH_DAYS
    assert {card.pk for card in get_review_cards(session)} == {done.pk}
    missed.refresh_from_db()
    assert missed.is_expired is True
    done.refresh_from_db()
    assert done.is_expired is False
