"""The iOS app neither mentions nor unlocks Premium (App Review 3.1.1).

Apple rejected version 1.0 (8) on 2026-12-23: the app gave access to a "premium
package" bought outside the app that could not be bought with In-App Purchase.
Until the app sells Premium through Apple, ``ios_app_utils.premium_hidden`` takes
it out of the iOS app altogether, also for members who already are Premium. The
website and the Android app stay as they were.

Literal paths + HTTP_HOST='crush.lu' per AGENTS.md (reverse() resolves against
the default urlconf, not the host-selected one).
"""

import re
import time
from datetime import date, timedelta
from decimal import Decimal
from html.parser import HTMLParser

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from crush_lu.mobile_auth import SESSION_KEY as MOBILE_HANDOFF_SESSION_KEY
from crush_lu.models import (
    ConnectCoachPick,
    CrushCoach,
    CrushConnectMembership,
    CrushConnectWaitlist,
    CrushProfile,
    EventRegistration,
    MeetupEvent,
    PaymentTransaction,
    PremiumMembership,
)
from crush_lu.models.profiles import UserDataConsent

# Not only the word: the old hint is what the reviewer saw next to the tile.
FORBIDDEN = re.compile(
    r"premium|outside the mobile app|außerhalb der mobile-app"
    r"|en dehors de l'application|no personal coach|weekly pick",
    re.I,
)

PUBLIC_PAGES = (
    "",
    "about/",
    "how-it-works/",
    "membership/",
    "coaching/",
    "crush-connect/",
    "events/",
    "support/",
    "signup/",
    "login/",
)
MEMBER_PAGES = (
    "",
    "dashboard/",
    "membership/",
    "coaching/",
    "events/",
    "my-events/",
    "id/",
    "id/verify/",
    "crush-connect/",
    "crush-connect/home/",
    "crush-connect/catalogue/",
    "crush-connect/pause/",
    "crush-connect/profile/",
    "crush-connect/experiences/in-the-mix/",
    "crush-connect/experiences/read-the-photo/",
)


class _Seen(HTMLParser):
    """What a member can see or tap: text, labels, link targets, page title."""

    ATTRS = ("alt", "aria-label", "title", "placeholder", "content", "href", "action")

    def __init__(self):
        super().__init__()
        self.parts = []
        self._hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._hidden += 1
        self.parts += [value for name, value in attrs if name in self.ATTRS and value]

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._hidden -= 1

    def handle_data(self, data):
        if not self._hidden:
            self.parts.append(data)


def _forbidden_in(response):
    parser = _Seen()
    parser.feed(response.content.decode())
    seen = " ".join(" ".join(parser.parts).split())
    return [
        seen[max(0, m.start() - 50) : m.end() + 30] for m in FORBIDDEN.finditer(seen)
    ]


@override_settings(
    IOS_NATIVE_COMMERCE_ENABLED=False,
    ANDROID_NATIVE_COMMERCE_ENABLED=False,
    CRUSH_CONNECT_CANDIDATE_OPEN=True,
    COACHING_OFFERS_ENABLED=True,
)
class IosNoPremiumTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        coach_user = User.objects.create_user(
            username="coach@example.com",
            email="coach@example.com",
            password="x",
            first_name="Nora",
        )
        cls.coach = CrushCoach.objects.create(
            user=coach_user, is_active=True, accepting_premium=True
        )
        cls.event = MeetupEvent.objects.create(
            title="Mixer",
            description="An evening out",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=5),
            registration_deadline=timezone.now() + timedelta(days=4),
            location="Luxembourg",
            address="1 Rue Test",
            max_participants=10,
            is_published=True,
        )

    def setUp(self):
        cache.clear()

    def _member(self, name, *, verified=True, membership=None):
        user = User.objects.create_user(
            username=f"{name}@example.com",
            email=f"{name}@example.com",
            password="x",
            first_name="Mia",
        )
        UserDataConsent.objects.update_or_create(
            user=user,
            defaults={"crushlu_consent_given": True, "powerup_consent_given": True},
        )
        CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1995, 5, 5),
            gender="F",
            location="canton-luxembourg",
            phone_number=f"+352621{user.pk:06d}",
            phone_verified=True,
            completion_status="submitted",
            verification_status="verified" if verified else "pending",
            verification_method="coach_event" if verified else "",
            assigned_coach=self.coach if verified else None,
        )
        if verified:
            EventRegistration.objects.create(
                event=self.event, user=user, status="attended"
            )
            CrushConnectWaitlist.objects.create(user=user, selected_as_tester=True)
            CrushConnectMembership.objects.create(
                user=user, onboarded_at=timezone.now(), preferred_genders=["M"]
            )
        if membership:
            PremiumMembership.objects.create(
                user=user,
                coach=self.coach,
                status=membership,
                payment_confirmed=membership == "active",
            )
        return user

    def _client(self, user=None, app="ios-app"):
        headers = {"HTTP_X_CRUSH_CLIENT": app} if app else {}
        client = Client(HTTP_HOST="crush.lu", **headers)
        if user:
            client.force_login(user)
        return client

    def _assert_no_premium(self, client, pages, langs=("en",)):
        for lang in langs:
            for page in pages:
                url = f"/{lang}/{page}"
                with self.subTest(url=url):
                    response = client.get(url, follow=True)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(_forbidden_in(response), [])

    # ── No mention ──────────────────────────────────────────────────────

    def test_public_pages(self):
        self._assert_no_premium(self._client(), PUBLIC_PAGES, ("en", "de", "fr"))

    def test_waiting_member(self):
        client = self._client(self._member("w", verified=False))
        self._assert_no_premium(client, MEMBER_PAGES + ("profile-submitted/",))

    def test_verified_member_in_every_language(self):
        client = self._client(self._member("v"))
        self._assert_no_premium(client, MEMBER_PAGES, ("en", "de", "fr"))

    def test_member_who_is_premium_on_the_website(self):
        client = self._client(self._member("p", membership="active"))
        self._assert_no_premium(client, MEMBER_PAGES)

    def test_member_with_an_open_premium_request(self):
        user = self._member("o", verified=False, membership="pending")
        self._assert_no_premium(
            self._client(user), MEMBER_PAGES + ("profile-submitted/",)
        )

    @override_settings(CRUSH_CONNECT_LAUNCHED=True, PREMIUM_REDIRECTS_TO_BETA=False)
    def test_still_true_once_premium_is_on_sale(self):
        self._assert_no_premium(self._client(self._member("v")), MEMBER_PAGES)

    def test_paused_connect_member(self):
        user = self._member("v")
        CrushConnectMembership.objects.filter(user=user).update(
            paused_at=timezone.now()
        )
        self._assert_no_premium(self._client(user), ("crush-connect/home/",))

    # ── Nothing sold, nothing unlocked ──────────────────────────────────

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=False)
    def test_premium_links_lead_to_events(self):
        client = self._client(self._member("v"))
        for path in ("premium/", "premium/coaches/"):
            self.assertRedirects(
                client.get(f"/en/{path}"),
                "/en/events/",
                fetch_redirect_response=False,
            )
        for path in ("premium/notify/", f"premium/coaches/{self.coach.pk}/select/"):
            self.assertRedirects(
                client.post(f"/en/{path}"),
                "/en/events/",
                fetch_redirect_response=False,
            )
        self.assertFalse(PremiumMembership.objects.exists())

    def test_founders_campaign_is_not_in_the_app(self):
        self.assertEqual(self._client().get("/en/founders/").status_code, 404)

    def test_coach_pick_is_not_unlocked(self):
        member = self._member("p", membership="active")
        pick = ConnectCoachPick.objects.create(
            coach=self.coach,
            member=member,
            candidate=self._member("candidate"),
            note="You both love hiking",
        )
        client = self._client(member)
        self.assertRedirects(
            client.get("/en/crush-connect/coach-pick/"),
            "/en/crush-connect/home/",
            fetch_redirect_response=False,
        )
        hub = client.get("/en/crush-connect/home/")
        self.assertIsNone(hub.context["coach_pick"])
        self.assertFalse(hub.context["has_premium"])
        client.post(f"/en/crush-connect/pick/{pick.pk}/respond/", {"action": "decline"})
        pick.refresh_from_db()
        self.assertEqual(pick.status, "proposed")

    def test_coaching_offers_are_not_unlocked(self):
        member = self._member("p", membership="active")
        self.assertTemplateUsed(
            self._client(member).get("/en/coaching/"),
            "crush_lu/crush_id/coaching_soon.html",
        )
        self.assertTemplateNotUsed(
            self._client(member, app=None).get("/en/coaching/"),
            "crush_lu/crush_id/coaching_soon.html",
        )

    def test_captured_payment_still_reaches_support(self):
        # #1099: a payment already taken on the website is not commerce.
        user = self._member("o", verified=False, membership="pending")
        membership = PremiumMembership.objects.get(user=user)
        PaymentTransaction.objects.create(
            transaction_reference=f"CRUSH-PREM-{membership.pk}-paid01",
            provider=PaymentTransaction.Provider.SUMUP,
            amount=Decimal("10.00"),
            currency="EUR",
            status=PaymentTransaction.Status.PAID,
            purpose=PaymentTransaction.Purpose.PREMIUM_MEMBERSHIP,
            user=user,
            premium_membership=membership,
        )
        response = self._client(user).get("/en/membership/")
        self.assertContains(response, 'data-testid="payment-support"')

    # ── The login sheet is a plain browser, marked by the handoff only ──

    def _login_sheet(self, platform="ios"):
        """Open the app's login window the way the app does."""
        client = self._client(app=None)
        response = client.get(
            f"/api/mobile/{platform}/auth/handoff/", {"redirect_uri": "crushlu://auth"}
        )
        self.assertEqual(response.status_code, 302)
        return client

    def test_login_sheet_pages(self):
        client = self._login_sheet()
        self._assert_no_premium(client, PUBLIC_PAGES, ("en", "de", "fr"))
        self.assertRedirects(
            client.get("/en/premium/"), "/en/events/", fetch_redirect_response=False
        )
        self.assertEqual(client.get("/en/founders/").status_code, 404)

    def test_login_sheet_of_android_still_shows_premium(self):
        response = self._login_sheet("android").get("/en/membership/")
        self.assertNotEqual(_forbidden_in(response), [])

    def test_premium_returns_to_safari_after_an_abandoned_sheet(self):
        client = self._login_sheet()
        session = client.session
        session[MOBILE_HANDOFF_SESSION_KEY] = {
            **session[MOBILE_HANDOFF_SESSION_KEY],
            "expires": time.time() - 1,
        }
        session.save()
        self.assertNotEqual(_forbidden_in(client.get("/en/membership/")), [])

    # ── Everyone else keeps Premium ─────────────────────────────────────

    def test_website_and_android_still_show_premium(self):
        premium = self._member("p", membership="active")
        free = self._member("v")
        for app in (None, "android-app"):
            for user, page in (
                (None, ""),
                (None, "membership/"),
                (None, "crush-connect/"),
                (premium, "crush-connect/home/"),
                (premium, "id/"),
                (free, "dashboard/"),
            ):
                with self.subTest(app=app, page=page):
                    response = self._client(user, app=app).get(f"/en/{page}")
                    self.assertEqual(response.status_code, 200)
                    self.assertNotEqual(_forbidden_in(response), [])

    @override_settings(IOS_NATIVE_COMMERCE_ENABLED=True)
    def test_premium_returns_when_the_app_sells_it(self):
        response = self._client().get("/en/membership/")
        self.assertNotEqual(_forbidden_in(response), [])
