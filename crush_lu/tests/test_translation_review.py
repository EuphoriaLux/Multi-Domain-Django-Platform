"""Verify the rendered German and French text, including context and interpolation."""

import html
import re
from datetime import timedelta
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.db import connection
from django.template.loader import render_to_string
from django.test import Client
from django.utils import timezone, translation

from crush_lu.models import CrushCoach, MeetupEvent


@pytest.fixture(params=["de", "fr"])
def lang(request, settings):
    settings.ROOT_URLCONF = "azureproject.urls_crush"
    with translation.override(request.param):
        yield request.param


@pytest.mark.django_db
def test_public_copy_and_cancellation_percentages(lang):
    client = Client(HTTP_HOST="crush.lu")

    def page(path):
        response = client.get(f"/{lang}/{path}/")
        assert response.status_code == 200
        return html.unescape(response.content.decode())

    terms = page("terms-of-service")
    for pct in (100, 50):
        amount = "des gezahlten Betrags" if lang == "de" else "du montant payé"
        assert f"{pct} % {amount}" in terms
    assert "If a replacement pays" not in terms
    assert "%%" not in terms
    deletion = page("data-deletion")
    assert "Other users will see" not in deletion
    assert "This removes the matching Facebook" not in deletion
    safety = page("child-safety-standards")
    assert "If you believe a child is in immediate danger" not in safety
    if lang == "de":
        assert "Dein Profil ist für andere Mitglieder nicht mehr sichtbar" in deletion
        assert "Bei Crush.lu melden" in safety
    else:
        assert "Signaler à Crush.lu" in safety
        assert "Comment gagner des points" in page("membership")


def test_german_progress_labels_say_what_happens():
    # All three once read "Sparen...", which means saving money.
    with translation.override("de"):
        assert translation.gettext("Saving...") == "Speichern..."
        assert translation.gettext("Sending...") == "Wird gesendet..."
        assert translation.gettext("Checking...") == "Wird geprüft..."


def test_coach_note_label_agrees_with_inserted_text(lang):
    decision = render_to_string(
        "crush_lu/_decision_tab.html",
        {"submission": SimpleNamespace(id=1, review_call_completed=True)},
    )
    button = re.search(
        r'data-note="✓ Identity verified via call">\s*✓ ([^<]+)</button>', decision
    )
    expected = "Identität bestätigt" if lang == "de" else "Identité vérifiée"
    assert button and button[1].strip() == expected


@pytest.mark.django_db
def test_expiration_and_pending_approval_are_distinct(lang):
    event = SimpleNamespace(title="Quiz & Drinks", date_time=timezone.now())
    context = {
        "invitation": SimpleNamespace(guest_first_name="Jo", event=event),
        "event": event,
        "LANGUAGE_CODE": lang,
    }
    expired = render_to_string("crush_lu/invitation_expired.html", context)
    pending = render_to_string("crush_lu/invitation_pending_approval.html", context)
    assert "Quiz &amp; Drinks" in expired
    assert "24-48" not in pending
    if lang == "de":
        assert "ist abgelaufen" in expired
        assert "Einladung erhalten" in pending
        assert "Dein Gastkonto wurde eingerichtet" in pending
        assert "Schließe deine Anmeldung für Quiz &amp; Drinks ab" in pending
    else:
        assert "a expiré" in expired
        assert "Invitation reçue" in pending
        assert "Votre compte invité a été créé" in pending
        assert "Finalisez votre inscription à Quiz &amp; Drinks" in pending


def test_approval_and_credit_emails(lang):
    context = {
        "user": SimpleNamespace(first_name="Sam"),
        "first_name": "Sam",
        "coach_name": "Alex",
        "events_url": f"/{lang}/events/",
        "credit_total": Decimal("12.50"),
        "credit_lines": [
            {
                "amount": Decimal("12.50"),
                "expires_at": timezone.now(),
                "cash_refund_available": True,
            }
        ],
    }
    approved = render_to_string("crush_lu/emails/profile_approved.html", context)
    reminder = render_to_string(
        "crush_lu/emails/crush_credit_expiry_reminder.html", context
    )
    assert "Your Crush.lu profile is now verified" not in approved
    assert "Sam" in approved and "Alex" in approved
    assert "12,50 EUR" in reminder
    assert "cash-refund option" not in reminder
    assert ("läuft bald ab" if lang == "de" else "expire bientôt") in reminder


@pytest.mark.django_db
def test_event_cards_use_localized_labels_and_price_context(lang):
    event = MeetupEvent.objects.create(
        title="Test",
        event_type="single_parents",
        location="Luxembourg",
        date_time=timezone.now() + timedelta(days=8),
        registration_deadline=timezone.now() + timedelta(days=7),
        max_participants=16,
        is_published=True,
        registration_fee=0,
    )
    for path in (f"/{lang}/events/", f"/{lang}/events/{event.pk}/"):
        response = Client(HTTP_HOST="crush.lu").get(path)
        assert response.status_code == 200
        text = response.content.decode()
        label = "Abend für Alleinerziehende" if lang == "de" else "Soirée parents solos"
        assert label in text
        assert ("Kostenlos" if lang == "de" else "Gratuit") in text
    assert event.get_event_type_display() == "Single Parents Night"


@pytest.mark.django_db
def test_specialization_backfill_preserves_coach_edits(django_user_model):
    migration = import_module(
        "crush_lu.migrations.0324_translate_coach_specialization_de"
    )
    source = (
        "35+ singles, reserved or introverts, curious minds, professionals, "
        "people starting a new chapter, people looking for real connections."
    )
    coaches = [
        CrushCoach.objects.create(
            user=django_user_model.objects.create(username=f"coach{i}"),
            specializations_en=en,
            specializations_de=de,
        )
        for i, (en, de) in enumerate(
            [(source, None), (source, source), (source, "Mein Text"), ("Other", "")]
        )
    ]
    editor = SimpleNamespace(connection=connection)
    migration.translate_specialization(apps, editor)
    migration.translate_specialization(apps, editor)
    for coach in coaches:
        coach.refresh_from_db()
    assert coaches[0].specializations_de.startswith("Singles ab 35")
    assert coaches[1].specializations_de == coaches[0].specializations_de
    assert coaches[2].specializations_de == "Mein Text"
    assert not coaches[3].specializations_de
