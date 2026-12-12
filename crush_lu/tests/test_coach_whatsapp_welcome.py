"""An explicit first claim can send one opted-in WhatsApp introduction."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import requests
from django.db import transaction
from django.urls import reverse
from django.utils.translation import override

from crush_lu.models import (
    CallAttempt,
    CrushProfile,
    EmailPreference,
    ProfileSubmission,
    UserDataConsent,
)
from crush_lu.services import coach_whatsapp as wa
from crush_lu.tests.test_coach_whatsapp_followup import (
    COACH_NUMBER_ID,
    POST,
    TEMPLATE,
    _graph_ok,
    _make_coach,
    _make_member,
)
from hub.models import WhatsAppMessage

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def setup(settings, client):
    settings.META_WHATSAPP_ACCESS_TOKEN = "test-token"
    settings.META_PHONE_NUMBER_ID = "1000"
    settings.META_WABA_ID = "test-waba"
    settings.WHATSAPP_COACH_FOLLOWUP_TEMPLATE = TEMPLATE
    settings.WHATSAPP_COACH_WELCOME_TEMPLATE = wa.WELCOME_TEMPLATE
    coach, profile = _make_coach(), _make_member(language="fr")
    client.force_login(coach.user)
    with patch(POST, return_value=_graph_ok()) as post:
        yield coach, profile, post


def _take(client, profile):
    return client.post(reverse("crush_lu:coach_call_claim", args=[profile.pk]))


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
def test_welcome_after_commit_and_once_per_member(
    setup, client, django_capture_on_commit_callbacks, source
):
    coach, profile, post = setup
    call_url = reverse("crush_lu:coach_call", args=[profile.pk])
    before_claim = client.get(call_url)
    assert before_claim.status_code == 200
    assert b"data-welcome-hint" in before_claim.content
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
        assert wa.welcome_receipt(attempt.submission).endswith(" · Distribué")
    with django_capture_on_commit_callbacks(execute=True):
        assert b"data-welcome-receipt" in client.get(call_url).content
        _take(client, profile)
        wa.welcome_on_claim(attempt.submission)
    post.assert_called_once()


@pytest.mark.parametrize(
    "blocked",
    [
        "disabled",
        "wrong_template",
        "no_inbox",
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
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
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


def test_timeout_does_not_retry_or_undo_claim(
    setup, client, django_capture_on_commit_callbacks
):
    coach, profile, post = setup
    post.side_effect = requests.Timeout()
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
    review = ProfileSubmission.objects.get(profile=profile)
    assert review.coach == coach
    assert WhatsAppMessage.objects.get().status == "failed"
    assert not CallAttempt.objects.exists()
    assert "could not confirm" in wa.welcome_receipt(review)
    with django_capture_on_commit_callbacks(execute=True):
        _take(client, profile)
        wa.welcome_on_claim(review)
    post.assert_called_once()


def test_rollback_and_reassignment_are_silent(
    setup, client, django_capture_on_commit_callbacks
):
    coach, profile, post = setup
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            _take(client, profile)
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
