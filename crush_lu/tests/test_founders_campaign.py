"""The founders' campaign (crush_lu/models/founders.py, views_founders.py).

Every HTTP call to Mollie is mocked at ``requests.request``. Requests use
literal paths on the crush.lu host (AGENTS.md: ``reverse()`` resolves against
the default urlconf, not the host's).
"""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from crush_lu.models.founders import (
    FounderCampaign,
    FounderContribution,
    FounderTier,
    is_founder,
)
from crush_lu.models.payments import PaymentTransaction
from crush_lu.models.profiles import CrushProfile, UserDataConsent

User = get_user_model()

HOST = "crush.lu"
PAGE = "/en/founders/"
CHECKOUT = "/en/founders/contribute/"
WEBHOOK = "/payments/mollie/webhook/"
RETURN = "/payments/mollie/return/"
CHECKOUT_HREF = "https://www.mollie.com/checkout/select-method/7UhSN1zuXS"
MOLLIE_ON = {"MOLLIE_API_KEY": "test_xxxxxxxxxxxxxxxxxxxxxxxx"}
ON = MOLLIE_ON
REQUEST = "crush_lu.services.mollie.requests.request"
RECEIPT = "crush_lu.email_helpers.send_founder_contribution_receipt"


def _response(status_code, body):
    response = mock.Mock(status_code=status_code)
    response.json.return_value = body
    return response


def _opened(payment_id="tr_7UhSN1zuXS", value="25.00"):
    return _response(
        201,
        {
            "id": payment_id,
            "status": "open",
            "amount": {"value": value, "currency": "EUR"},
            "_links": {"checkout": {"href": CHECKOUT_HREF}},
        },
    )


def _payment(status, value="25.00", payment_id="tr_7UhSN1zuXS", embedded=None):
    body = {
        "id": payment_id,
        "status": status,
        "amount": {"value": value, "currency": "EUR"},
    }
    if embedded:
        body["_embedded"] = embedded
    return _response(200, body)


def _member(email, first_name="Anna"):
    user = User.objects.create_user(
        username=email, email=email, password="pw12345678", first_name=first_name
    )
    UserDataConsent.objects.update_or_create(
        user=user,
        defaults={"powerup_consent_given": True, "crushlu_consent_given": True},
    )
    CrushProfile.objects.create(
        user=user, verification_status="verified", completion_status="step4"
    )
    return user


def _open_campaign():
    """The seeded campaign (migration 0312), published and taking money now."""
    campaign = FounderCampaign.objects.get()
    now = timezone.now()
    campaign.starts_at = now - timedelta(days=1)
    campaign.ends_at = now + timedelta(days=30)
    campaign.is_published = True
    campaign.accepting_contributions = True
    campaign.seller_name = "Crush Test S.à r.l.-S"
    campaign.seller_details = "Luxembourg"
    campaign.vat_note = "VAT line for tests"
    campaign.save()
    return campaign


def _contribution(user, tier, status, ref, wall_name="", payment_id=""):
    tx = PaymentTransaction.objects.create(
        transaction_reference=ref,
        provider=PaymentTransaction.Provider.MOLLIE,
        mollie_payment_id=payment_id,
        amount=tier.price,
        currency="EUR",
        status=status,
        purpose=PaymentTransaction.Purpose.FOUNDER_CONTRIBUTION,
        user=user,
    )
    return FounderContribution.objects.create(
        campaign=tier.campaign,
        tier=tier,
        user=user,
        amount=tier.price,
        payment=tx,
        show_on_wall=bool(wall_name),
        wall_name=wall_name,
    )


class SeededTiersTests(TestCase):
    def test_six_tiers_from_the_mockup_are_seeded_switched_off(self):
        campaign = FounderCampaign.objects.get()
        self.assertEqual(campaign.goal_amount, Decimal("13000.00"))
        self.assertFalse(campaign.is_published)
        self.assertFalse(campaign.accepting_contributions)
        tiers = list(campaign.tiers.all())
        self.assertEqual(
            [t.price for t in tiers],
            [Decimal(p) for p in ("10", "25", "50", "100", "250", "500")],
        )
        self.assertEqual([t.places_limit for t in tiers][3:], [50, 20, 6])
        self.assertEqual(tiers[0].name_de, "Gründungsmitglied")
        self.assertEqual(tiers[0].name_fr, "Membre fondateur")
        self.assertEqual(len(tiers[1].perk_list()), 3)
        self.assertTrue(tiers[5].is_partner_tier)
        # Nobody named as seller yet: the new company does not exist.
        self.assertEqual(campaign.seller_name, "")

    @override_settings(**MOLLIE_ON)
    def test_as_seeded_the_page_is_hidden_and_nobody_can_pay(self):
        client = Client(HTTP_HOST=HOST)
        self.assertEqual(client.get(PAGE).status_code, 404)
        client.force_login(_member("m@crush.lu"))
        self.assertEqual(client.get(PAGE).status_code, 404)
        tier = FounderCampaign.objects.get().tiers.first()
        with mock.patch(REQUEST) as call:
            response = client.post(CHECKOUT, {"tier": tier.pk})
        self.assertEqual(response.status_code, 404)
        call.assert_not_called()


class CampaignPageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.campaign = _open_campaign()
        self.client = Client(HTTP_HOST=HOST)

    def test_unpublished_members_get_404_and_staff_a_preview(self):
        self.campaign.is_published = False
        self.campaign.save()
        member = _member("m@crush.lu")
        self.client.force_login(member)
        self.assertEqual(self.client.get(PAGE).status_code, 404)

        staff = _member("staff@crush.lu")
        staff.is_staff = True
        staff.save()
        self.client.force_login(staff)
        response = self.client.get(PAGE)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-founders-staff-preview")
        # Nobody can pay while the switch is off, staff included.
        self.assertNotContains(response, "data-founders-submit")

    @override_settings(**ON)
    def test_progress_counts_only_paid_contributions(self):
        tiers = list(self.campaign.tiers.all())
        anna = _member("anna@crush.lu")
        ben = _member("ben@crush.lu", first_name="Ben")
        _contribution(anna, tiers[3], "paid", "R1", wall_name="Anna")
        _contribution(ben, tiers[1], "paid", "R2")
        _contribution(ben, tiers[0], "pending", "R3", wall_name="Ben")
        _contribution(ben, tiers[0], "refunded", "R4", wall_name="Ben")

        response = self.client.get(PAGE)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["raised"], Decimal("125.00"))
        self.assertEqual(response.context["founder_count"], 2)
        self.assertEqual(response.context["wall"], ["Anna"])
        # 50 + 20 coach places, one taken.
        self.assertEqual(response.context["coach_places_left"], 69)
        self.assertContains(response, "49 of 50 left")
        self.assertContains(response, "Seller: Crush Test S.à r.l.-S, Luxembourg.")
        self.assertNotContains(response, "data-founders-staff-preview")

    @override_settings(**ON)
    def test_partners_are_listed_apart_from_the_wall(self):
        partner_tier = self.campaign.tiers.get(is_partner_tier=True)
        venue = _member("venue@crush.lu")
        _contribution(venue, partner_tier, "paid", "R1", wall_name="Café Test")
        response = self.client.get(PAGE)
        self.assertEqual(response.context["partners"], ["Café Test"])
        self.assertEqual(response.context["wall"], [])

    @override_settings(**ON)
    def test_not_open_yet_shows_the_start_date_and_no_button(self):
        self.campaign.starts_at = timezone.now() + timedelta(days=10)
        self.campaign.save()
        self.client.force_login(_member("m@crush.lu"))
        response = self.client.get(PAGE)
        self.assertContains(response, "data-founders-closed")
        self.assertNotContains(response, "data-founders-submit")

    @override_settings(**ON)
    def test_page_renders_in_german_and_french(self):
        for lang, name, heading in (
            ("de", "Gründungsfreund", "Wähle deine Stufe"),
            ("fr", "Ami fondateur", "Choisissez votre palier"),
        ):
            response = self.client.get(f"/{lang}/founders/")
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, name)
            self.assertContains(response, heading)


@override_settings(**ON)
class FounderCheckoutTests(TestCase):
    def setUp(self):
        cache.clear()
        self.campaign = _open_campaign()
        self.tier = self.campaign.tiers.get(price=Decimal("25"))
        self.user = _member("founder@crush.lu")
        self.client = Client(HTTP_HOST=HOST)
        self.client.force_login(self.user)

    def _post(self, tier=None, **data):
        return self.client.post(CHECKOUT, {"tier": (tier or self.tier).pk, **data})

    def test_opens_a_mollie_payment_for_the_tier_price(self):
        with mock.patch(REQUEST, return_value=_opened()) as call:
            response = self._post(show_on_wall="1", wall_name="  Anna  ")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], CHECKOUT_HREF)
        body = call.call_args.kwargs["json"]
        self.assertEqual(body["amount"], {"currency": "EUR", "value": "25.00"})
        self.assertIn("/payments/mollie/return/?ref=CRUSH-FND-", body["redirectUrl"])
        contribution = FounderContribution.objects.get()
        self.assertEqual(contribution.tier, self.tier)
        self.assertEqual(contribution.amount, Decimal("25.00"))
        self.assertTrue(contribution.show_on_wall)
        self.assertEqual(contribution.wall_name, "Anna")
        tx = contribution.payment
        self.assertEqual(tx.status, PaymentTransaction.Status.PENDING)
        self.assertEqual(tx.purpose, PaymentTransaction.Purpose.FOUNDER_CONTRIBUTION)
        self.assertEqual(tx.mollie_payment_id, "tr_7UhSN1zuXS")
        self.assertEqual(tx.owner_id(), self.user.id)

    def test_without_the_wall_box_no_name_is_kept(self):
        with mock.patch(REQUEST, return_value=_opened()):
            self._post(wall_name="Anna")
        contribution = FounderContribution.objects.get()
        self.assertFalse(contribution.show_on_wall)
        self.assertEqual(contribution.wall_name, "")

    def test_unpublished_nobody_pays_not_even_staff(self):
        # Still accepting contributions with a seller: unpublished wins.
        self.campaign.is_published = False
        self.campaign.save()
        self.user.is_staff = True
        self.user.save()
        with mock.patch(REQUEST) as call:
            response = self._post()
        self.assertEqual(response.status_code, 404)
        call.assert_not_called()
        self.assertFalse(PaymentTransaction.objects.exists())

    def test_refused_when_the_campaign_does_not_accept_money(self):
        self.campaign.accepting_contributions = False
        self.campaign.save()
        with mock.patch(REQUEST) as call:
            response = self._post()
        self.assertEqual(response.status_code, 302)
        call.assert_not_called()
        self.assertFalse(FounderContribution.objects.exists())

    def test_refused_while_no_seller_is_named(self):
        self.campaign.seller_name = "  "
        self.campaign.save()
        self.assertFalse(self.campaign.is_open())
        with mock.patch(REQUEST) as call:
            self._post()
        call.assert_not_called()
        self.assertFalse(FounderContribution.objects.exists())

    def test_refused_without_a_mollie_key(self):
        with (
            override_settings(MOLLIE_API_KEY=""),
            mock.patch(REQUEST) as call,
        ):
            self._post()
        call.assert_not_called()
        self.assertFalse(FounderContribution.objects.exists())

    def test_a_tier_of_another_campaign_or_switched_off_is_refused(self):
        self.tier.is_active = False
        self.tier.save()
        with mock.patch(REQUEST) as call:
            self._post()
        call.assert_not_called()
        self.assertFalse(FounderContribution.objects.exists())

    def test_a_sold_out_tier_is_refused(self):
        partner = self.campaign.tiers.get(is_partner_tier=True)
        for i in range(partner.places_limit):
            _contribution(_member(f"p{i}@crush.lu"), partner, "paid", f"P{i}")
        with mock.patch(REQUEST) as call:
            self._post(tier=partner)
        call.assert_not_called()
        self.assertEqual(partner.contributions.count(), 6)

    def test_an_open_checkout_holds_its_place_then_releases_it(self):
        partner = self.campaign.tiers.get(is_partner_tier=True)
        partner.places_limit = 1
        partner.save()
        held = _contribution(_member("other@crush.lu"), partner, "pending", "H1")
        self.assertEqual(partner.places_left(), 0)
        FounderContribution.objects.filter(pk=held.pk).update(
            created_at=timezone.now() - timedelta(hours=1)
        )
        self.assertEqual(partner.places_left(), 1)

    def test_a_refused_payment_leaves_a_failed_row_that_holds_no_place(self):
        refused = _response(422, {"detail": "nope"})
        with mock.patch(REQUEST, return_value=refused):
            response = self._post()
        self.assertEqual(response.status_code, 302)
        tx = PaymentTransaction.objects.get()
        self.assertEqual(tx.status, PaymentTransaction.Status.FAILED)
        self.assertEqual(self.tier.places_taken(), 0)

    def test_login_is_required(self):
        self.client.logout()
        with mock.patch(REQUEST) as call:
            response = self._post()
        self.assertEqual(response.status_code, 302)
        call.assert_not_called()


@override_settings(**ON)
class FounderSettlementTests(TestCase):
    def setUp(self):
        cache.clear()
        self.campaign = _open_campaign()
        self.tier = self.campaign.tiers.get(price=Decimal("25"))
        self.user = _member("founder@crush.lu")
        self.contribution = _contribution(
            self.user,
            self.tier,
            "pending",
            "CRUSH-FND-1",
            wall_name="Anna",
            payment_id="tr_7UhSN1zuXS",
        )
        self.webhook = Client(HTTP_HOST=HOST, enforce_csrf_checks=True)

    def _notify(self):
        return self.webhook.post(WEBHOOK, {"id": "tr_7UhSN1zuXS"})

    def test_paid_makes_a_founder_and_sends_the_receipt(self):
        self.assertFalse(is_founder(self.user))
        with (
            mock.patch(REQUEST, return_value=_payment("paid")),
            mock.patch(RECEIPT) as receipt,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertEqual(self._notify().status_code, 200)
        self.contribution.payment.refresh_from_db()
        self.assertEqual(self.contribution.payment.status, "paid")
        self.assertTrue(is_founder(self.user))
        receipt.assert_called_once()
        self.assertEqual(self.campaign.totals(), (Decimal("25.00"), 1))

    def test_the_receipt_names_the_seller_and_the_vat_line(self):
        from crush_lu.email_helpers import send_founder_contribution_receipt

        tx = self.contribution.payment
        with mock.patch("crush_lu.email_helpers.send_domain_email") as send:
            send_founder_contribution_receipt(tx)
        html = send.call_args.kwargs["html_message"]
        self.assertIn("Crush Test S.à r.l.-S", html)
        self.assertIn("VAT line for tests", html)
        self.assertIn(self.tier.name, html)

    def test_a_full_refund_takes_it_off_the_totals_wall_and_badge(self):
        with (
            mock.patch(REQUEST, return_value=_payment("paid")),
            mock.patch(RECEIPT),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self._notify()
        refunded = _payment(
            "paid",
            embedded={
                "refunds": [
                    {
                        "amount": {"value": "25.00", "currency": "EUR"},
                        "status": "refunded",
                    }
                ],
                "chargebacks": [],
            },
        )
        with mock.patch(REQUEST, return_value=refunded):
            self._notify()
        self.contribution.payment.refresh_from_db()
        self.assertEqual(self.contribution.payment.status, "refunded")
        self.assertFalse(is_founder(self.user))
        self.assertEqual(self.campaign.totals(), (Decimal("0"), 0))

    def test_returned_before_settling_grants_nothing(self):
        refunded = _payment(
            "paid",
            embedded={
                "refunds": [
                    {
                        "amount": {"value": "25.00", "currency": "EUR"},
                        "status": "refunded",
                    }
                ],
            },
        )
        with (
            mock.patch(REQUEST, return_value=refunded),
            mock.patch(RECEIPT) as receipt,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self._notify()
        self.contribution.payment.refresh_from_db()
        self.assertEqual(self.contribution.payment.status, "refunded")
        receipt.assert_not_called()
        self.assertFalse(is_founder(self.user))

    def test_the_return_page_goes_back_to_the_campaign_without_premium(self):
        # A partner tier starts no Premium, so there is no coach step.
        partner = self.campaign.tiers.get(is_partner_tier=True)
        self.contribution.tier = partner
        self.contribution.save(update_fields=["tier"])
        client = Client(HTTP_HOST=HOST)
        client.force_login(self.user)
        with (
            mock.patch(REQUEST, return_value=_payment("paid")),
            mock.patch(RECEIPT),
        ):
            response = client.get(f"{RETURN}?ref=CRUSH-FND-1")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/founders/", response["Location"])

    def test_the_badge_shows_on_crush_id(self):
        PaymentTransaction.objects.filter(pk=self.contribution.payment_id).update(
            status="paid"
        )
        client = Client(HTTP_HOST=HOST)
        client.force_login(self.user)
        response = client.get("/en/id/")
        self.assertContains(response, "data-crush-id-founder")


class FounderErasureAndMergeTests(TestCase):
    def setUp(self):
        self.campaign = FounderCampaign.objects.get()
        self.tier = FounderTier.objects.filter(campaign=self.campaign).first()

    def test_profile_deletion_takes_the_name_off_the_wall(self):
        from crush_lu.views_account import _erase_crushlu_profile

        user = _member("gone@crush.lu")
        contribution = _contribution(user, self.tier, "paid", "E1", wall_name="Anna")
        with mock.patch("crush_lu.storage.delete_user_storage", return_value=(True, 0)):
            _erase_crushlu_profile(user)
        contribution.refresh_from_db()
        self.assertFalse(contribution.show_on_wall)
        self.assertEqual(contribution.wall_name, "")
        # The sale itself stays.
        self.assertEqual(contribution.payment.status, "paid")

    def test_an_account_merge_moves_the_contribution(self):
        from crush_lu.services.account_merge import merge_accounts

        keeper = _member("keep@crush.lu")
        duplicate = _member("dup@crush.lu")
        contribution = _contribution(duplicate, self.tier, "paid", "M1")
        merge_accounts(keeper, duplicate)
        contribution.refresh_from_db()
        self.assertEqual(contribution.user, keeper)
        self.assertTrue(is_founder(keeper))


def _coach(name, capacity=1):
    from crush_lu.models.profiles import CrushCoach

    user = User.objects.create_user(
        username=f"{name}@coach.lu",
        email=f"{name}@coach.lu",
        password="pw12345678",
        first_name=name.capitalize(),
    )
    return CrushCoach.objects.create(
        user=user, is_active=True, accepting_premium=True, max_premium_members=capacity
    )


def _pay(contribution):
    """Settle ``contribution`` the way the Mollie webhook does."""
    from crush_lu.views_payments import _apply_paid_checkout

    _apply_paid_checkout(contribution.payment, {"status": "paid"})
    contribution.refresh_from_db()
    return contribution


@override_settings(**ON)
class FounderPremiumTests(TestCase):
    """Slice 2: founders get normal Premium at once, then choose a coach or
    wait for a coach place in order of contribution (Tom, 2026-11-30)."""

    def setUp(self):
        cache.clear()
        self.campaign = _open_campaign()
        self.tiers = {t.price: t for t in self.campaign.tiers.all()}
        self.client = Client(HTTP_HOST=HOST)

    def _founder(self, email, price="10", ref=None):
        user = _member(email)
        c = _contribution(user, self.tiers[Decimal(price)], "pending", ref or email)
        with mock.patch(RECEIPT):
            _pay(c)
        return user, c

    def test_paying_starts_premium_without_a_coach(self):
        from crush_lu.services.premium_billing import add_months

        user, c = self._founder("a@crush.lu", price="25")
        membership = c.premium_membership
        self.assertIsNotNone(membership)
        self.assertEqual(membership.status, "active")
        self.assertIsNone(membership.coach_id)
        self.assertTrue(membership.cancel_at_period_end)
        self.assertEqual(
            membership.current_period_end, add_months(self.campaign.ends_at, 3)
        )
        user.crushprofile.refresh_from_db()
        self.assertTrue(user.crushprofile.has_active_premium)

    def test_a_second_contribution_extends_the_same_membership(self):
        from crush_lu.services.premium_billing import add_months

        user, first = self._founder("a@crush.lu", price="10")
        second = _contribution(user, self.tiers[Decimal("100")], "pending", "R2")
        with mock.patch(RECEIPT):
            _pay(second)
        self.assertEqual(second.premium_membership_id, first.premium_membership_id)
        second.premium_membership.refresh_from_db()
        self.assertEqual(
            second.premium_membership.current_period_end,
            add_months(self.campaign.ends_at, 12),
        )

    def test_partner_tier_starts_no_premium(self):
        _, c = self._founder("venue@crush.lu", price="500")
        self.assertIsNone(c.premium_membership_id)

    def test_founder_chooses_a_coach_at_onboarding(self):
        coach = _coach("cora", capacity=1)
        user, c = self._founder("a@crush.lu")
        self.client.force_login(user)

        page = self.client.get("/en/premium/coaches/")
        self.assertContains(page, "data-founder-coach-step")
        self.assertContains(page, "Choose Cora")

        response = self.client.post(f"/en/premium/coaches/{coach.pk}/select/")
        self.assertEqual(response.status_code, 302)
        c.premium_membership.refresh_from_db()
        self.assertEqual(c.premium_membership.coach, coach)
        user.crushprofile.refresh_from_db()
        self.assertEqual(user.crushprofile.assigned_coach, coach)

    def test_coaches_full_means_waitlist_in_contribution_order(self):
        coach = _coach("cora", capacity=1)
        first, _ = self._founder("first@crush.lu", ref="F1")
        second, _ = self._founder("second@crush.lu", ref="F2")

        # One place: the first founder may choose, the second waits.
        self.client.force_login(second)
        page = self.client.get("/en/premium/coaches/")
        self.assertContains(page, "data-founder-waitlist")
        self.assertNotContains(page, "Choose Cora")
        refused = self.client.post(f"/en/premium/coaches/{coach.pk}/select/")
        self.assertEqual(refused.status_code, 302)

        # A regular Premium buyer cannot take the place founders wait for.
        from crush_lu.views_premium import _available_coaches

        self.assertEqual(_available_coaches(), [])

        self.client.force_login(first)
        self.client.post(f"/en/premium/coaches/{coach.pk}/select/")
        from crush_lu.services.founder_premium import founder_membership

        self.assertEqual(founder_membership(first).coach, coach)
        self.assertIsNone(founder_membership(second).coach_id)
        # Premium is active for the waiting founder all along.
        second.crushprofile.refresh_from_db()
        self.assertTrue(second.crushprofile.has_active_premium)

    def test_the_return_page_leads_to_the_coach_step(self):
        user = _member("a@crush.lu")
        c = _contribution(
            user,
            self.tiers[Decimal("10")],
            "pending",
            "CRUSH-FND-9",
            payment_id="tr_7UhSN1zuXS",
        )
        c.payment.amount = Decimal("10.00")
        c.payment.save()
        self.client.force_login(user)
        with (
            mock.patch(REQUEST, return_value=_payment("paid", value="10.00")),
            mock.patch(RECEIPT),
        ):
            response = self.client.get(f"{RETURN}?ref=CRUSH-FND-9")
        self.assertIn("/premium/coaches/", response["Location"])

    def test_a_full_refund_ends_the_premium_and_frees_the_coach(self):
        coach = _coach("cora", capacity=1)
        user = _member("a@crush.lu")
        c = _contribution(
            user,
            self.tiers[Decimal("10")],
            "pending",
            "R1",
            payment_id="tr_7UhSN1zuXS",
        )
        with mock.patch(RECEIPT):
            _pay(c)
        c.premium_membership.assign_coach(coach)
        refunded = _payment(
            "paid",
            value="10.00",
            embedded={
                "refunds": [
                    {
                        "amount": {"value": "10.00", "currency": "EUR"},
                        "status": "refunded",
                    }
                ]
            },
        )
        with mock.patch(REQUEST, return_value=refunded):
            Client(HTTP_HOST=HOST).post(WEBHOOK, {"id": "tr_7UhSN1zuXS"})
        c.premium_membership.refresh_from_db()
        self.assertEqual(c.premium_membership.status, "cancelled")
        user.crushprofile.refresh_from_db()
        self.assertIsNone(user.crushprofile.assigned_coach)
        self.assertFalse(user.crushprofile.has_active_premium)

    def test_a_paying_premium_member_keeps_their_subscription(self):
        from crush_lu.models.profiles import PremiumMembership

        coach = _coach("cora", capacity=3)
        user = _member("a@crush.lu")
        own = PremiumMembership.objects.create(user=user, coach=coach)
        own.confirm()
        c = _contribution(user, self.tiers[Decimal("25")], "pending", "R1")
        with mock.patch(RECEIPT):
            _pay(c)
        self.assertIsNone(c.premium_membership_id)
        own.refresh_from_db()
        self.assertFalse(own.cancel_at_period_end)


@override_settings(**ON)
class FounderRefundOfOneOfTwoTests(TestCase):
    def test_refunding_one_of_two_keeps_premium_to_the_other_end(self):
        from crush_lu.services.founder_premium import end_founder_premium
        from crush_lu.services.premium_billing import add_months

        campaign = _open_campaign()
        tiers = {t.price: t for t in campaign.tiers.all()}
        user = _member("a@crush.lu")
        small = _contribution(user, tiers[Decimal("25")], "pending", "S1")
        big = _contribution(user, tiers[Decimal("100")], "pending", "B1")
        with mock.patch(RECEIPT):
            _pay(small)
            _pay(big)
        PaymentTransaction.objects.filter(pk=big.payment_id).update(status="refunded")
        end_founder_premium(big, reason="test")
        membership = small.premium_membership
        membership.refresh_from_db()
        self.assertEqual(membership.status, "active")
        self.assertEqual(membership.current_period_end, add_months(campaign.ends_at, 3))

        PaymentTransaction.objects.filter(pk=small.payment_id).update(status="refunded")
        end_founder_premium(small, reason="test")
        membership.refresh_from_db()
        self.assertEqual(membership.status, "cancelled")


class PremiumPageLinkTests(TestCase):
    def test_premium_page_links_the_campaign_only_when_visible(self):
        campaign = _open_campaign()
        campaign.is_published = False
        campaign.save()
        client = Client(HTTP_HOST=HOST)
        self.assertNotContains(client.get("/en/premium/"), "premium-founders-link")
        campaign.is_published = True
        campaign.save()
        response = client.get("/en/premium/")
        self.assertContains(response, "premium-founders-link")
        self.assertContains(client.get(PAGE), "data-founders-premium-link")


@override_settings(**ON)
class FounderMergeGuardTests(TestCase):
    def test_merge_refused_while_the_duplicate_has_founder_premium(self):
        from crush_lu.services.account_merge import merge_accounts

        campaign = _open_campaign()
        tier = campaign.tiers.get(price=Decimal("10"))
        keeper = _member("keep@crush.lu")
        duplicate = _member("dup@crush.lu")
        c = _contribution(duplicate, tier, "pending", "G1")
        with mock.patch(RECEIPT):
            _pay(c)
        with self.assertRaises(ValueError):
            merge_accounts(keeper, duplicate)
        c.refresh_from_db()
        self.assertEqual(c.user, duplicate)
