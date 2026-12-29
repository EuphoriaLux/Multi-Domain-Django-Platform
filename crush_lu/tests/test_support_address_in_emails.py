"""The emails come from noreply@crush.lu, so none may say "reply to this email".

The refund and credit emails show a clickable support address instead, with a
subject that names the event: a new mail does not quote ours, so without it
nobody could tell which payment the member means.
"""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

EMAILS = Path(__file__).resolve().parents[1] / "templates" / "crush_lu" / "emails"

LINK = (
    'href="mailto:support@crush.lu?subject='
    "My%20payment%20for%20Wine%20%26%20Quiz%20at%20L%27Atelier"
    '">support@crush.lu</a>'
)


def test_no_email_asks_for_a_reply_to_a_noreply_sender():
    asks = re.compile(r"reply(ing)?\s+to\s+this\s+(e-?mail|message)", re.IGNORECASE)
    offenders = [
        path.name
        for path in sorted(EMAILS.rglob("*"))
        if path.suffix in {".html", ".txt"} and asks.search(path.read_text("utf-8"))
    ]
    assert offenders == []


@pytest.mark.parametrize(
    "template, flags",
    [
        ("event_cancelled_by_organiser", {"cash_refund_available": True}),
        ("curated_group_payment_remedy", {"cash_refund_available": True}),
        ("curated_group_payment_remedy", {}),
        ("event_released_seat_credit", {"cash_refund_eligible": True}),
    ],
)
def test_refund_emails_link_support_with_the_event_in_the_subject(template, flags):
    html = render_to_string(
        f"crush_lu/emails/{template}.html",
        {
            "event": SimpleNamespace(title="Wine & Quiz at L'Atelier"),
            "user": SimpleNamespace(first_name="Lena"),
            "has_credit": True,
            "credit_total": 20,
            **flags,
        },
    )
    assert html.count(LINK) == 1


@pytest.mark.parametrize(
    "template, flags",
    [
        ("event_cancelled_by_organiser", {"cash_refund_option_closed": True}),
        ("curated_group_payment_remedy", {"cash_refund_option_closed": True}),
        ("curated_group_payment_remedy", {"credit_funded": True}),
        ("event_released_seat_credit", {"cash_refund_eligible": False}),
    ],
)
def test_no_refund_contact_when_no_cash_refund_is_possible(template, flags):
    html = render_to_string(
        f"crush_lu/emails/{template}.html",
        {
            "event": SimpleNamespace(title="Quiz Night"),
            "user": SimpleNamespace(first_name="Lena"),
            "has_credit": True,
            "credit_total": 20,
            **flags,
        },
    )
    assert "mailto:support@crush.lu?subject=" not in html
