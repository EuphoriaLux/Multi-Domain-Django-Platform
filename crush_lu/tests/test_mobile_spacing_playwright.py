"""Phone gutters, tap targets and the return to desktop panels."""

import json

import pytest
from django.core.cache import cache
from django.test import Client
from playwright.sync_api import expect

from crush_lu.models import ConnectQuestion
from crush_lu.models import EventRegistration
from crush_lu.tests.test_coach_photo_review import _make_coach
from crush_lu.tests.test_connect_chat_flows import _make_open_chat
from crush_lu.tests.test_crush_connect import (
    _grant_consent,
    _login_eligible,
    _make_user,
    _mark_attended,
)
from crush_lu.tests.test_ux_wave3_dashboard import _make_event

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def member_site(page, live_server, settings):
    cache.clear()
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    member = _make_user(username="alex")
    # Privacy autosave validates the member's contact details too.
    profile = member.crushprofile
    profile.phone_number = "+352621555123"
    profile.phone_verified = True
    profile.location = "canton-luxembourg"
    profile.event_languages = ["en"]
    profile.save()
    _mark_attended(member)
    client = Client()
    _login_eligible(client, member)
    site = live_server.url.replace("localhost", "crush.localhost")
    settings.CSRF_TRUSTED_ORIGINS = [site]
    settings.CSRF_COOKIE_SECURE = False
    settings.SESSION_COOKIE_SECURE = False
    cookie = settings.SESSION_COOKIE_NAME
    page.context.add_cookies(
        [
            {"name": cookie, "value": client.cookies[cookie].value, "url": site},
            {
                "name": "cookie_consent",
                "value": json.dumps(
                    {"essential": True, "analytics": False, "marketing": False}
                ),
                "url": site,
            },
        ]
    )
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(color_scheme="dark", reduced_motion="reduce")
    return site


def _check_inset(page, element):
    expect(element).to_be_visible()
    box = element.bounding_box()
    assert box["x"] == 16
    assert box["width"] == page.viewport_size["width"] - 32
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_photo_picker_stays_in_its_slot(page, member_site):
    assert page.goto(f"{member_site}/en/id/profile/?section=photos").ok
    slot = page.locator("#photo-card-2")
    _check_inset(page, slot)
    trigger = slot.locator(".photo-upload-btn")
    assert trigger.bounding_box()["height"] >= 44
    trigger.click()
    picker = slot.locator(".photo-picker-popover")
    _check_inset(page, picker)
    box = picker.bounding_box()
    assert box["y"] + box["height"] <= page.locator("#photo-card-3").bounding_box()["y"]
    trigger.click()
    expect(picker).to_be_hidden()
    page.set_viewport_size({"width": 1280, "height": 900})
    assert slot.bounding_box()["x"] > page.locator("#photo-card-1").bounding_box()["x"]


def test_privacy_switches_still_autosave(page, member_site):
    url = f"{member_site}/en/id/profile/?section=privacy"
    assert page.goto(url).ok
    form = page.locator("#editPrivacyForm")
    row = form.locator("label[for=id_show_full_name]")
    _check_inset(page, row)
    switch = form.get_by_role("switch", name="Show my full name")
    was_checked = switch.is_checked()
    assert row.bounding_box()["height"] >= 44
    endpoint = form.get_attribute("data-save-url")
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(endpoint)
    ) as saved:
        row.click()
    assert saved.value.ok, (saved.value.status, saved.value.text()[:400])
    page.reload()
    expect(switch).to_be_checked(checked=not was_checked)


def test_crush_id_uses_one_inset_until_desktop_cards_return(page, member_site):
    assert page.goto(f"{member_site}/en/id/").ok
    step = page.locator("[data-readiness-step]").first
    _check_inset(page, step)
    expect(step).to_have_css("padding-left", "0px")
    page.set_viewport_size({"width": 640, "height": 844})
    expect(step).to_have_css("padding-left", "12px")


def test_german_question_choices_fit_a_small_phone(page, member_site):
    ConnectQuestion.objects.create(
        slug="mobile-spacing",
        text="Do I like coffee?",
        text_de="Mag ich Kaffee?",
        category=ConnectQuestion.Category.LIFESTYLE,
    )
    page.set_viewport_size({"width": 320, "height": 740})
    page.emulate_media(color_scheme="light")
    assert page.goto(f"{member_site}/de/id/connect/profile/?section=questions").ok
    row = page.locator("[data-gate-row]").first
    _check_inset(page, row)
    choices = row.locator("label")
    expect(choices).to_have_count(3)
    for choice in choices.all():
        assert choice.bounding_box()["height"] >= 44
        assert choice.evaluate("el => el.scrollWidth <= el.clientWidth")
    choices.nth(1).click()
    expect(row.locator('input[value="yes"]')).to_be_checked()


@pytest.mark.parametrize(
    "section,parent",
    [("privacy", ""), ("photos", ""), ("account&sub=settings", "?section=account")],
)
def test_mobile_profile_back_uses_the_section_parent(
    page, member_site, section, parent
):
    profile = f"{member_site}/en/id/profile/"
    page.goto(f"{profile}?section={section}")
    back = page.locator(".top-bar-mobile-back")
    expect(back).to_be_visible()
    link = page.locator("main a[data-mobile-back]")
    expect(link).to_have_count(1)
    expect(link).to_be_hidden()
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(link).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    back.click()
    expect(page).to_have_url(profile + parent)


def test_confirmed_ticket_and_events_without_artwork(page, member_site):
    from django.contrib.auth import get_user_model

    member = get_user_model().objects.get(username="alex")
    event = _make_event("Next meetup")
    EventRegistration.objects.create(user=member, event=event, status="confirmed")
    page.goto(f"{member_site}/en/dashboard/")
    ticket = page.locator(f'main a[href$="/events/{event.pk}/ticket/"]').first
    expect(ticket).to_be_visible()
    assert ticket.bounding_box()["y"] < 360
    page.goto(f"{member_site}/en/my-events/")
    expect(ticket).to_be_visible()
    page.set_viewport_size({"width": 320, "height": 740})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(f"{member_site}/en/events/")
    card = page.locator("[data-event-type]").filter(has_text=event.title).first
    expect(card).to_be_visible()
    cover = card.locator(".h-24")
    expect(cover).to_have_count(1)
    expect(cover).to_be_hidden()
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(cover).to_be_visible()


def _login(page, site, user):
    client = Client()
    client.force_login(user)
    page.context.add_cookies(
        [
            {
                "name": "sessionid",
                "value": client.cookies["sessionid"].value,
                "url": site,
            },
            {
                "name": "cookie_consent",
                "value": json.dumps({"essential": True}),
                "url": site,
            },
        ]
    )


@pytest.mark.parametrize("language", ["en", "de", "fr"])
def test_coach_queue_filters_fit_and_remember_selection(page, live_server, language):
    cache.clear()
    _login(page, live_server.url, _make_coach().user)
    page.set_viewport_size({"width": 320, "height": 740})
    page.goto(f"{live_server.url}/{language}/coach/unverified/")
    toggle = page.locator('summary[aria-controls="queue-filters"]')
    sort = page.locator("#filter-sort")
    expect(sort).to_be_hidden()
    toggle.click()
    for field in [sort, page.locator("#filter-signal")]:
        expect(field).to_be_visible()
        box = field.bounding_box()
        assert box["x"] >= 16 and box["x"] + box["width"] <= 304
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    selected = sort.select_option(index=1)
    label = sort.locator("option:checked").inner_text()
    with page.expect_navigation():
        page.locator('#queue-filters button[type="submit"]').click()
    expect(toggle).to_contain_text(label)
    page.set_viewport_size({"width": 640, "height": 844})
    expect(toggle).to_be_hidden()
    expect(sort).to_be_visible()
    expect(sort).to_have_value(selected[0])


def test_chat_on_direct_visit_keeps_composer_and_returns_to_inbox(
    page, live_server, settings
):
    cache.clear()
    settings.CRUSH_CONNECT_LAUNCHED = True
    me, _, chat = _make_open_chat()
    _grant_consent(me)
    _login(page, live_server.url, me)
    inbox = f"{live_server.url}/en/crush-connect/week/chats/"
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{inbox}{chat.pk}/")
    composer = page.locator("[data-composer]")
    expect(composer).to_be_visible()
    expect(page.locator("main a[data-mobile-back]")).to_be_hidden()
    expect(page.locator("[data-safety-menu] > summary")).to_be_visible()
    # Emulate an overlay keyboard that shrinks only the visual viewport.
    composer.locator("textarea").focus()
    page.evaluate("""() => {
        Object.defineProperty(visualViewport, 'height', {value: 440, configurable: true});
        visualViewport.dispatchEvent(new Event('resize'));
    }""")
    page.wait_for_function(
        """() => {
            const box = document.querySelector('[data-composer]').getBoundingClientRect();
            return box.top >= 0 && box.bottom <= visualViewport.height + 1;
        }""",
        timeout=3000,
    )
    page.evaluate("""() => {
        delete visualViewport.height;
        visualViewport.dispatchEvent(new Event('resize'));
    }""")
    page.locator(".top-bar-mobile-back").click()
    expect(page).to_have_url(inbox)
