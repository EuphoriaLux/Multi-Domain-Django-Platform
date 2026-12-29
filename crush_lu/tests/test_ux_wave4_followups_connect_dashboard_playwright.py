"""Browser checks for UX Wave 4 · WP13a (decision I, #1083):

- the Connect chat's block confirmation sheet shows an optional, unticked
  "Also let a Crush Coach know" checkbox, and ticking it files the chat
  block's existing ConnectReport escalation.

Run with:
    pytest crush_lu/tests/test_ux_wave4_followups_connect_dashboard_playwright.py -m playwright
"""

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import expect  # noqa: E402

from crush_lu.models.crush_connect_cycle import (  # noqa: E402
    ConnectReport,
    ConnectTemporaryChat,
)
from crush_lu.tests.test_connect_chat_flows import _make_open_chat  # noqa: E402
from crush_lu.tests.test_connect_review_choice_playwright import (  # noqa: E402
    _log_in,
)
from crush_lu.tests.test_crush_connect import _grant_consent  # noqa: E402

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]

MOBILE_VIEWPORT = {"width": 390, "height": 844}


def _open_block_sheet(page, live_server, chat):
    response = page.goto(f"{live_server.url}/en/crush-connect/week/chats/{chat.pk}/")
    assert response is not None and response.ok
    page.locator("[data-safety-menu] summary").click()
    page.get_by_role("button", name="Just block this member").click()
    sheet = page.locator("#crush-confirm-dialog")
    expect(sheet).to_be_visible()
    return sheet


@pytest.mark.parametrize("tick", [True, False])
def test_block_sheet_coach_checkbox(page, live_server, tick):
    me, target, chat = _make_open_chat()
    _grant_consent(me)
    _log_in(page, live_server, me)
    page.set_viewport_size(MOBILE_VIEWPORT)

    sheet = _open_block_sheet(page, live_server, chat)
    box = sheet.get_by_role("checkbox", name="Also let a Crush Coach know")
    expect(box).to_be_visible()
    expect(box).not_to_be_checked()
    if tick:
        box.check()
    sheet.get_by_role("button", name="Yes, block").click()
    page.wait_for_url(f"{live_server.url}/en/crush-connect/week/chats/")

    chat.refresh_from_db()
    assert chat.status == ConnectTemporaryChat.Status.BLOCKED
    reports = ConnectReport.objects.filter(reporter=me, reported_user=target)
    assert reports.count() == (1 if tick else 0)


def test_other_confirmations_do_not_show_the_checkbox(page, live_server):
    me, _target, chat = _make_open_chat()
    _grant_consent(me)
    _log_in(page, live_server, me)
    page.set_viewport_size(MOBILE_VIEWPORT)

    sheet = _open_block_sheet(page, live_server, chat)
    sheet.get_by_role("button", name="Cancel").click()
    expect(sheet).not_to_be_visible()
    # A plain crushConfirm() call (no option) must not leave the box behind.
    page.evaluate("() => { window.crushConfirm('Sure?'); }")
    expect(sheet).to_be_visible()
    expect(sheet.locator("[data-confirm-option]")).to_be_hidden()
