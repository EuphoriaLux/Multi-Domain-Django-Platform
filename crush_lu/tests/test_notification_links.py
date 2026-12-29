"""Where a notification leads: a page that exists, and in the member app a screen."""

import json
import os
from types import SimpleNamespace

import pytest
from django.urls import resolve, reverse
from django.utils.translation import override

from crush_lu.models import Notification
from crush_lu.notification_service import NotificationService, NotificationType
from crush_lu.tests.test_crush_connect import _make_user
from crush_lu.tests.test_member_app_api import API, APP_FIXTURES
from crush_lu.tests.test_member_app_screens import SCREENS, _app

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

# The pages that services outside NotificationService send people to.
OTHER_PAGES = [
    ("connect_week_home", []),
    ("crush_connect_coach_pick", []),
    ("coach_connect_member", [7]),
    ("event_lobby_people", []),
    ("crush_connect_real_person_contact", [7]),
    ("coach_real_person_check", [7]),
    ("connect_verification", []),
    ("verification_call_invite", []),
    ("coach_verify_workspace", [7]),
    ("coach_whatsapp_thread", [7]),
    ("support_whatsapp_thread", [7]),
]
OLD_LINKS = [
    "/my-connections/",
    "/crush-connect/sparks/",
    "/crush-connect/verification/",
]


def _links(user):
    context = {
        "event": SimpleNamespace(id=7, title="Quiz Night"),
        "photo_review_log_id": 1,
        "photo_swap_id": 1,
        "main_changed": True,
        "count": 1,
    }
    links = {
        NotificationService._render_inapp_payload(user, kind, context, None)["link_url"]
        for kind in NotificationType
    }
    with override("en"):
        links |= {reverse(f"crush_lu:{name}", args=args) for name, args in OTHER_PAGES}
    return sorted(links | set(OLD_LINKS))


def test_every_notification_leads_to_a_page_and_a_screen():
    """The app has the screens of ``links.dart`` itself: its own test goes through
    the links that the file gives to ``app``. ``WRITE_APP_FIXTURES=1`` rewrites
    the file."""
    user = _make_user(username="bell")
    app = _app(user)
    links = {"app": [], "server": []}
    for link in _links(user):
        path = link.removeprefix("/en")
        resolve(f"/en{path.partition('?')[0]}")  # Raises when there is no page.
        answer = app.get(SCREENS + path)
        # "not_found" is a screen too, but not one for this member.
        is_missing = (
            answer.status_code == 404 and answer.json().get("code") != "not_found"
        )
        links["app" if is_missing else "server"].append(link)

    file = APP_FIXTURES / "notification_links.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(links, indent=2) + "\n")
    assert json.loads(file.read_text()) == links


@pytest.mark.parametrize("old", OLD_LINKS)
def test_old_links_lead_to_a_screen(old):
    answer = _app(_make_user(username="bell")).get(SCREENS + old)
    assert answer.status_code == 200, answer.content
    assert "path" in answer.json() or answer.json()["blocks"]


@pytest.mark.parametrize("language", ["en", "de", "fr"])
def test_the_old_address_of_the_connections_still_works(client, language):
    """On the website, where the bell led to a page that did not exist."""
    user = _make_user(username="bell")
    app = _app(user)
    client.force_login(user)
    Notification.objects.create(user=user, title="Match", link_url="/my-connections/")

    response = client.get(f"/{language}/my-connections/")
    assert response.status_code == 302
    assert response.url == f"/{language}/connections/"

    path = app.get(f"{API}/notifications/").json()["items"][0]["path"]
    moved = app.get(SCREENS + path, headers={"accept-language": language}).json()
    assert moved["path"] == f"/{language}/connections/"
