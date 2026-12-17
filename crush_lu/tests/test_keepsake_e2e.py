"""Exercise the reader without any personal content or external resources."""

import json
from pathlib import Path

import pytest

from crush_lu.tests.test_keepsake import story


@pytest.mark.playwright
def test_continue_after_checkpoint(page):
    assets = Path(__file__).parents[1] / "static/crush_lu/keepsake"
    page.set_viewport_size({"width": 375, "height": 760})
    page.emulate_media(reduced_motion="reduce")
    payload = dict(story(), offline=True, preview=True, state={}, assets=[], replies={})
    payload["chapters"][1]["games"][0].update(kind="hunt")
    page.set_content(
        '<main id="app"></main><script type="application/json" id="story">'
        + json.dumps(payload)
        + "</script>"
    )
    page.add_style_tag(path=assets / "night.css")
    page.add_script_tag(path=assets / "night.js")
    page.locator('[data-action="start"]').last.click()
    page.locator('[data-action="p0"]').click()
    page.locator('[data-action="next"]').click()
    page.locator('[data-action="finish"]').click()
    # The hidden collectible must never obstruct a search target.
    assert page.locator(".secret").count() == 0
    page.get_by_role("button", name="A", exact=True).click()
    page.locator('[data-action="next"]').click()
    assert "Secret 1" in page.locator(".letter").inner_text()


@pytest.mark.playwright
def test_musical_scene_and_keyboard_reveal(page):
    assets = Path(__file__).parents[1] / "static/crush_lu/keepsake"
    page.emulate_media(reduced_motion="reduce")
    payload = dict(story(), offline=True, preview=True, state={}, assets=[], replies={})
    games = payload["chapters"][0]["games"]
    games[0].update(kind="scene", items="piano", lines=[["Note"] * 4] * 2, labels=[])
    games.append(dict(games[0], items="mirror", labels=[["Clear"] * 4]))
    page.set_content(
        '<main id="app"></main><script type="application/json" id="story">'
        + json.dumps(payload)
        + "</script>"
    )
    page.add_style_tag(path=assets / "night.css")
    page.add_script_tag(path=assets / "night.js")
    for _ in range(7):
        page.locator(".keys .cue").click()
    page.locator(".forward button").click()
    page.get_by_role("button", name="Clear").press("Enter")
    assert page.locator("canvas").is_hidden()
    page.locator(".forward button").click()
    assert "Secret 0" in page.locator(".letter").inner_text()
