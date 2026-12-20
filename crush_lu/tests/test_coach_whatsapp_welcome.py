"""Only an explicit calendar offer can send a WhatsApp invitation."""

import inspect
import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
import requests
from django.db import transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from crush_lu.models import (
    CallAttempt,
    CrushProfile,
    EmailPreference,
    ProfileSubmission,
    UserDataConsent,
    ScreeningSlot,
    VerificationCallInvite,
)
from crush_lu.services import call_invites, call_whatsapp
from crush_lu.services import coach_whatsapp as wa
from crush_lu.tests.test_coach_whatsapp_followup import (
    COACH_NUMBER_ID,
    POST,
    TEMPLATE,
    _graph_ok,
    _make_coach,
    _make_member,
)
from hub.models import WhatsAppInboundMessage, WhatsAppMessage
from hub.tests.test_whatsapp_inbound import APP_SECRET, _inbound_payload, _post_webhook

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def setup(settings, client):
    settings.META_WHATSAPP_ACCESS_TOKEN = "test-token"
    settings.WHATSAPP_COACH_DIRECT_SEND = False
    settings.META_WHATSAPP_APP_SECRET = APP_SECRET
    settings.META_PHONE_NUMBER_ID = "1000"
    settings.META_WABA_ID = "test-waba"
    settings.WHATSAPP_COACH_FOLLOWUP_TEMPLATE = TEMPLATE
    settings.WHATSAPP_COACH_WELCOME_TEMPLATE = wa.WELCOME_TEMPLATE
    coach, profile = _make_coach(), _make_member(language="fr")
    client.force_login(coach.user)

    def success(*args, **kwargs):
        resp = _graph_ok()
        resp.json.return_value = {"messages": [{"id": f"wamid.OUT{post.call_count}"}]}
        return resp

    with patch(POST, side_effect=success) as post:
        yield coach, profile, post


def _take(client, profile):
    return client.post(reverse("crush_lu:coach_call_claim", args=[profile.pk]))


def _offer(client, profile, **kwargs):
    start = (timezone.localtime() + timedelta(days=2)).replace(hour=18, minute=30)
    data = {
        "action": "offer",
        "start_1": start.strftime("%Y-%m-%dT%H:%M"),
        "start_2": (start + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
        "send_whatsapp": "1",
        **kwargs,
    }
    return client.post(reverse("crush_lu:coach_call_invite", args=[profile.pk]), data)


def test_member_sees_the_purpose_next_to_the_opt_in(setup, client, settings):
    _, profile, post = setup
    client.force_login(profile.user)
    url = "/en/profile/edit/?section=account&sub=notifications"
    assert b"data-whatsapp-welcome-consent" in client.get(url, follow=True).content
    settings.WHATSAPP_COACH_WELCOME_TEMPLATE = ""
    assert b"data-whatsapp-welcome-consent" not in client.get(url, follow=True).content
    post.assert_not_called()


def test_template_variants_match_sender():
    drafts = json.loads(
        (
            Path(__file__).parents[1]
            / "whatsapp_templates"
            / "crush_coach_welcome.json"
        ).read_text(encoding="utf-8")
    )
    assert {t["language"] for t in drafts} == {"en", "de", "fr"}
    for draft in drafts:
        assert draft["name"] == wa.WELCOME_TEMPLATE != TEMPLATE
        assert draft["category"] == "UTILITY"
        body, actions = draft["components"]
        assert body["type"] == "BODY"
        assert body["text"].index("{{1}}") < body["text"].index("{{2}}")
        assert body["example"]["body_text"] == [["Lou", "Camille"]]
        assert actions["type"] == "BUTTONS"
        # The first reply requests available times. The second asks for a coach.
        labels = {
            "fr": ("Choisir un créneau", "Contacter mon coach"),
            "de": ("Termin auswählen", "Coach kontaktieren"),
            "en": ("Choose a time", "Contact my coach"),
        }
        assert actions["buttons"] == [
            {"type": "QUICK_REPLY", "text": label}
            for label in labels[draft["language"]]
        ]


@pytest.mark.parametrize("source", ["queue", "channel", "overview"])
def test_only_offer_sends_after_commit_once(
    setup, client, django_capture_on_commit_callbacks, source
):
    coach, profile, post = setup
    CrushProfile.objects.filter(pk=profile.pk).update(
        photo_1="uploads/approved.jpg",
        photo_review_status="approved",
        photo_review_key="uploads/approved.jpg",
    )
    call_url = reverse("crush_lu:coach_call", args=[profile.pk])
    before_claim = client.get(call_url)
    assert before_claim.status_code == 200
    assert b"invite-whatsapp" not in before_claim.content
    with django_capture_on_commit_callbacks(execute=True):
        if source == "queue":
            _take(client, profile)
        else:
            review = ProfileSubmission.objects.create(profile=profile, status="pending")
            if source == "channel":
                response = client.post(
                    reverse("api_coach_claim_submission"),
                    {"submission_id": review.pk},
                    content_type="application/json",
                )
                assert response.status_code == 200
            else:
                client.post(
                    reverse("crush_lu:coach_reassign_submission", args=[review.pk]),
                    {"action": "claim"},
                )
        post.assert_not_called()
    post.assert_not_called()
    page = client.get(call_url)
    assert page.context["wa_invite"]["language"] == "fr"
    assert b"Bonjour Bea" in page.content
    assert b"Contacter mon coach" in page.content
    with django_capture_on_commit_callbacks(execute=True):
        _offer(client, profile)
        post.assert_not_called()
    post.assert_called_once()
    assert f"/{COACH_NUMBER_ID}/messages" in post.call_args.args[0]
    payload = post.call_args.kwargs["json"]
    assert payload["to"] == "352621000001"
    template = payload["template"]
    assert template["name"] == "crush_coach_welcome"
    assert template["language"]["code"] == "fr"
    assert [p["text"] for p in template["components"][0]["parameters"]] == [
        "Bea",
        "Anna",
    ]
    attempt = CallAttempt.objects.get()
    assert attempt.result == "whatsapp_sent"
    assert attempt.submission.profile == profile
    assert attempt.coach == coach
    assert not attempt.submission.review_call_completed
    assert not wa.followup_status(coach, profile).ready
    WhatsAppMessage.objects.update(status=WhatsAppMessage.Status.DELIVERED)
    with override("fr"):
        assert call_whatsapp.welcome_receipt(
            VerificationCallInvite.objects.get()
        ).endswith(" · Distribué")
    with django_capture_on_commit_callbacks(execute=True):
        assert b"data-welcome-receipt" in client.get(call_url).content
        _take(client, profile)
        _offer(client, profile)
    post.assert_called_once()


def test_unreviewed_upload_blocks_legacy_offer_before_whatsapp(
    setup, client, django_capture_on_commit_callbacks
):
    _, profile, post = setup
    _take(client, profile)
    CrushProfile.objects.filter(pk=profile.pk).update(photo_1="uploads/new.jpg")
    with django_capture_on_commit_callbacks(execute=True):
        response = _offer(client, profile)
    assert response.url.endswith(f"/coach/verify/{profile.pk}/#photos")
    assert not VerificationCallInvite.objects.exists()
    post.assert_not_called()


@pytest.mark.parametrize(
    "blocked",
    [
        "disabled",
        "wrong_template",
        "no_webhook",
        "no_inbox",
        "new_number",
        "opted_out",
        "unsubscribed",
        "no_whatsapp",
        "no_number",
        "consent",
        "already_verified",
        "paused",
        "other_coach",
        "previous_followup",
        "prior_welcome",
    ],
)
def test_gates_including_changes_before_commit(
    setup, client, settings, django_capture_on_commit_callbacks, blocked
):
    coach, profile, post = setup
    if blocked == "disabled":
        settings.WHATSAPP_COACH_WELCOME_TEMPLATE = ""
    if blocked == "wrong_template":
        settings.WHATSAPP_COACH_WELCOME_TEMPLATE = TEMPLATE
    if blocked == "no_webhook":
        settings.META_WHATSAPP_APP_SECRET = ""
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
        _offer(client, profile)
        if blocked == "new_number":
            CrushProfile.objects.filter(pk=profile.pk).update(
                phone_number="+352621000003"
            )
        review = ProfileSubmission.objects.get(profile=profile)
        if blocked == "no_inbox":
            coach.whatsapp_phone_number_id = ""
            coach.save(update_fields=["whatsapp_phone_number_id"])
        if blocked == "opted_out":
            EmailPreference.objects.filter(user=profile.user).update(
                whatsapp_opt_in=False
            )
        if blocked == "unsubscribed":
            EmailPreference.objects.filter(user=profile.user).update(
                unsubscribed_all=True
            )
        if blocked == "no_whatsapp":
            CrushProfile.objects.filter(pk=profile.pk).update(not_on_whatsapp=True)
        if blocked == "no_number":
            CrushProfile.objects.filter(pk=profile.pk).update(phone_verified=False)
        if blocked == "consent":
            UserDataConsent.objects.filter(user=profile.user).update(
                crushlu_consent_given=False
            )
        if blocked == "already_verified":
            CrushProfile.objects.filter(pk=profile.pk).update(
                verification_status="verified"
            )
        if blocked == "paused":
            ProfileSubmission.objects.filter(pk=review.pk).update(is_paused=True)
        if blocked == "other_coach":
            ProfileSubmission.objects.filter(pk=review.pk).update(coach=None)
        if blocked in ("previous_followup", "prior_welcome"):
            WhatsAppMessage.objects.create(
                user=coach.user,
                recipient=profile.phone_number,
                template_name=(
                    TEMPLATE if blocked == "previous_followup" else wa.WELCOME_TEMPLATE
                ),
                business_phone_number_id="3000",
            )
    post.assert_not_called()
    assert not CallAttempt.objects.exists()


def test_timeout_does_not_retry_or_undo_offer(
    setup, client, django_capture_on_commit_callbacks
):
    coach, profile, post = setup
    post.side_effect = requests.Timeout()
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
        _offer(client, profile)
    review = ProfileSubmission.objects.get(profile=profile)
    assert review.coach == coach
    assert WhatsAppMessage.objects.get().status == "failed"
    assert not CallAttempt.objects.exists()
    assert "could not confirm" in call_whatsapp.welcome_receipt(review.call_invite)
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
        _offer(client, profile)
    post.assert_called_once()


def test_rollback_and_reassignment_are_silent(
    setup, client, django_capture_on_commit_callbacks
):
    coach, profile, post = setup
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            _take(client, profile)
            _offer(client, profile)
            transaction.set_rollback(True)
        assert not ProfileSubmission.objects.filter(profile=profile).exists()
        review = ProfileSubmission.objects.create(profile=profile, status="pending")
        client.post(
            reverse("crush_lu:coach_reassign_submission", args=[review.pk]),
            {"action": "reassign", "target_coach_id": coach.pk},
        )
        review.refresh_from_db()
        assert review.coach == coach
    post.assert_not_called()


@pytest.mark.parametrize(
    "data,created",
    [
        ({"send_whatsapp": ""}, True),
        ({"whatsapp_language": "it"}, False),
        ({"start_1": ""}, False),
    ],
)
def test_no_send_for_unchecked_or_invalid(
    setup, client, django_capture_on_commit_callbacks, data, created
):
    _, profile, post = setup
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
        _offer(client, profile, **data)
    assert VerificationCallInvite.objects.exists() == created
    post.assert_not_called()


def _tap(
    post,
    index=0,
    *,
    parent=None,
    sender=None,
    number=None,
    payload=None,
    signature=True,
    expired=False,
    missing_timestamp=False,
):
    data = post.call_args.kwargs["json"]
    if data["type"] == "template":
        key = data["template"]["components"][index + 1]["parameters"][0]["payload"]
    else:
        key = data["interactive"]["action"]["buttons"][index]["reply"]["id"]
    event = _inbound_payload(
        wa_id=f"wamid.IN{post.call_count}", frm=sender or data["to"]
    )
    val = event["entry"][0]["changes"][0]["value"]
    val["metadata"] = {"phone_number_id": number or COACH_NUMBER_ID}
    msg = val["messages"][0]
    del msg["text"]
    at = timezone.now() - timedelta(hours=25 if expired else 0)
    msg.update(
        context={"id": parent or f"wamid.OUT{post.call_count}"},
        timestamp=str(int(at.timestamp())),
    )
    if missing_timestamp:
        del msg["timestamp"]
    if data["type"] == "template" or data.get("category") == "utility":
        msg.update(type="button", button={"payload": payload or key, "text": "Choose"})
    else:
        msg.update(
            type="interactive",
            interactive={
                "type": "button_reply",
                "button_reply": {"id": payload or key, "title": "Confirm"},
            },
        )
    for i in range(2):
        resp = _post_webhook(Client(), event, secret_ok=signature)
        assert resp.status_code == (200 if signature else 403)


@pytest.mark.parametrize("direct", [True, False])
def test_slots_and_confirmation_from_signed_webhook(
    setup, client, settings, django_capture_on_commit_callbacks, direct
):
    coach, profile, post = setup
    settings.WHATSAPP_COACH_DIRECT_SEND = direct
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
        _offer(client, profile, whatsapp_language="de")
    post.assert_called_once()
    first = post.call_args.kwargs["json"]
    if direct:
        assert first["category"] == "utility"
        assert 30 <= first["ttl_seconds"] <= 43200
        assert first["interactive"]["body"]["text"].startswith("Hallo Bea")
    else:
        assert first["template"]["language"]["code"] == "de"
        with django_capture_on_commit_callbacks(execute=True):
            _tap(post)
        assert post.call_count == 2
        assert "category" not in post.call_args.kwargs["json"]
    options = post.call_args.kwargs["json"]["interactive"]["action"]["buttons"]
    assert options[0]["reply"]["title"].endswith("18:30")
    assert options[2]["reply"]["title"] == "Anderer Termin"
    with django_capture_on_commit_callbacks(execute=True):
        _tap(post, 1)
    assert not ScreeningSlot.objects.filter(status="booked").exists()
    assert "Bestätigen" in str(post.call_args.kwargs["json"])
    with django_capture_on_commit_callbacks(execute=True):
        _tap(post)
    invite = VerificationCallInvite.objects.get()
    assert invite.status == "booked"
    assert ScreeningSlot.objects.get(status="booked").start_at == invite.second
    assert invite.slot.coach == coach
    assert "bestätigt" in post.call_args.kwargs["json"]["text"]["body"]
    assert post.call_count == (3 if direct else 4)
    profile.refresh_from_db()
    assert profile.preferred_language == "fr"
    assert not invite.submission.review_call_completed
    assert WhatsAppInboundMessage.objects.count() == post.call_count - 1


@pytest.mark.parametrize(
    "reason",
    [
        "sender",
        "number",
        "parent",
        "payload",
        "signature",
        "expired",
        "missing_timestamp",
        "withdrawn",
        "stale",
        "contact",
        "phone_change",
        "reassigned",
    ],
)
def test_invalid_or_non_booking_reply_cannot_schedule(
    setup, client, django_capture_on_commit_callbacks, reason
):
    _, profile, post = setup
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
        _offer(client, profile)
    args = {}
    if reason in ("sender", "number", "parent", "payload"):
        args[reason] = "999999"
    elif reason == "signature":
        args["signature"] = False
    elif reason in ("expired", "missing_timestamp"):
        args[reason] = True
    elif reason == "contact":
        args["index"] = 1
    elif reason == "withdrawn":
        EmailPreference.objects.filter(user=profile.user).update(whatsapp_opt_in=False)
    elif reason == "stale":
        _offer(
            client,
            profile,
            revision=str(VerificationCallInvite.objects.get().revision),
            send_whatsapp="",
        )
    elif reason == "phone_change":
        CrushProfile.objects.filter(pk=profile.pk).update(phone_number="+352621000002")
    elif reason == "reassigned":
        ProfileSubmission.objects.filter(profile=profile).update(coach=None)
    with django_capture_on_commit_callbacks(execute=True):
        _tap(post, **args)
    assert not ScreeningSlot.objects.filter(status="booked").exists()
    post.assert_called_once()


def test_taken_slot_prompts_again_and_allows_request_for_other_times(
    setup, client, django_capture_on_commit_callbacks
):
    coach, profile, post = setup
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
        _offer(client, profile)
    for i in range(2):
        with django_capture_on_commit_callbacks(execute=True):
            _tap(post)
    invite = VerificationCallInvite.objects.get()
    ScreeningSlot.objects.create(
        coach=coach,
        start_at=invite.first,
        end_at=invite.first + timedelta(minutes=15),
        status="booked",
    )
    with django_capture_on_commit_callbacks(execute=True):
        _tap(post)
    options = post.call_args.kwargs["json"]["interactive"]["action"]["buttons"]
    assert len(options) == 2
    assert options[0]["reply"]["id"].endswith("pick1")
    with django_capture_on_commit_callbacks(execute=True):
        _tap(post, 1)
    invite.refresh_from_db()
    assert invite.status == "requested"
    assert invite.slot_id is None


def test_whatsapp_lock_order_acquires_coach_before_profile():
    review_src = inspect.getsource(call_invites.lock_review)
    assert review_src.index("lock_calendar(coach_id)") < review_src.index(
        "CrushCoach.objects.select_for_update"
    )
    assert review_src.index("CrushCoach.objects.select_for_update") < review_src.index(
        "callable_profiles()"
    )
    assert review_src.index("callable_profiles()") < review_src.index(
        "ProfileSubmission.latest_for_profile"
    )

    locked_src = inspect.getsource(call_whatsapp._locked)
    assert "lock_coach=True" in locked_src
    assert "CrushCoach.objects.select_for_update" not in locked_src
