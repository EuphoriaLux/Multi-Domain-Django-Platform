"""Browser check for the swipe questions on the Connect Week "Today" page:
right is yes, left is no, a small drag decides nothing, "Back" returns, and the
form saves what was swiped.

Run with:
    pytest crush_lu/tests/test_connect_swipe_playwright.py -m playwright
"""

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import expect  # noqa: E402

from crush_lu.models.crush_connect_cycle import ConnectCycleCard  # noqa: E402
from crush_lu.tests.test_connect_review_choice_playwright import (  # noqa: E402
    MOBILE_VIEWPORT,
    _log_in,
)
from crush_lu.tests.test_connect_week_experience import (  # noqa: E402
    _make_cycle_user,
    _seed_cycle_pool,
    _set_gate_questions,
)
from crush_lu.tests.test_crush_connect import _grant_consent  # noqa: E402

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


def _drag(page, card, distance):
    card.scroll_into_view_if_needed()
    box = card.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + distance, y, steps=20)
    page.wait_for_timeout(150)  # slow: only the distance may decide
    page.mouse.up()


def test_swiping_answers_the_three_questions(page, live_server):
    me = _make_cycle_user("swipe_me")
    for target in _seed_cycle_pool(me, n=2):
        _set_gate_questions(target)
    _grant_consent(me)
    _log_in(page, live_server, me)
    page.set_viewport_size(MOBILE_VIEWPORT)
    page.goto(f"{live_server.url}/en/crush-connect/week/")

    form = page.locator("details[open] form[x-data=connectGateCard]")
    front = form.locator("[x-ref=front]")
    position = form.locator("[x-text=position]")
    submit = form.locator("[data-gate-submit]")
    expect(position).to_have_text("1/3")
    expect(submit).not_to_be_visible()

    _drag(page, front, 40)
    page.wait_for_timeout(400)
    expect(position).to_have_text("1/3")

    _drag(page, front, 180)
    expect(position).to_have_text("2/3")
    # The card that flew out did not make the page wider.
    assert page.evaluate("document.documentElement.scrollWidth") == 390

    _drag(page, front, -180)
    expect(position).to_have_text("3/3")
    form.get_by_role("button", name="Back").click()
    expect(position).to_have_text("2/3")
    form.get_by_role("button", name="Yes", exact=True).click()
    expect(position).to_have_text("3/3")
    form.get_by_role("button", name="No", exact=True).click()

    # All three on one last look, then saved.
    expect(front).not_to_be_visible()
    expect(submit).to_be_enabled()
    names = form.locator("input[data-gate]:checked").evaluate_all(
        "radios => radios.map(radio => radio.value)"
    )
    assert names == ["yes", "yes", "no"]
    submit.click()
    expect(page.get_by_text("1 of 2 completed")).to_be_visible()
    card = ConnectCycleCard.objects.get(session__user=me, is_completed=True)
    assert list(card.answers_json["guesses"].values()) == [True, True, False]
