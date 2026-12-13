"""Tests for the Restophone table-to-table WebRTC app."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.db import IntegrityError
from django.test import Client, TestCase
from django.utils import timezone

from power_up.permissions import POWER_UP_STAFF_GROUP
from power_up.restophone.consumers import (
    RestophoneHostConsumer,
    RestophoneTableConsumer,
    host_group_name,
    table_group_name,
    venue_group_name,
)
from power_up.restophone.models import (
    RestophoneAlert,
    RestophoneCall,
    RestophoneTable,
    RestophoneVenue,
)

User = get_user_model()
POWER_UP_HOST = "power-up.localhost"


class RestophoneModelTests(TestCase):
    def test_auto_token_rotation_and_unique_label_per_venue(self):
        venue = RestophoneVenue.objects.create(
            name="Crush Pilot",
            slug="crush-pilot",
            branding=RestophoneVenue.Branding.CRUSH,
        )
        self.assertEqual(venue.effective_title, "Crush.lu")
        self.assertEqual(len(venue.icebreaker_list()), 5)
        self.assertEqual(
            venue.effective_subtitle, "Pick a table to start a conversation"
        )

    def test_custom_icebreakers_and_subtitle_win_over_theme_defaults(self):
        venue = RestophoneVenue.objects.create(
            name="Mama",
            slug="mama",
            branding=RestophoneVenue.Branding.MAMA_SHELTER,
            language=RestophoneVenue.Language.FR,
            subtitle="Bonsoir !",
            icebreakers="Salut\n\n Ça va ? ",
        )
        self.assertEqual(venue.effective_title, "Mama Shelter")
        self.assertEqual(venue.effective_subtitle, "Bonsoir !")
        self.assertEqual(venue.icebreaker_list(), ["Salut", "Ça va ?"])

        t1 = RestophoneTable.objects.create(venue=venue, number=1, label="Table 1")
        self.assertTrue(t1.device_token)
        old_token = t1.device_token
        new_token = t1.rotate_token()
        self.assertNotEqual(old_token, new_token)

        with self.assertRaises(IntegrityError):
            RestophoneTable.objects.create(venue=venue, number=2, label="Table 1")


class RestophoneViewTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST=POWER_UP_HOST)
        self.venue = RestophoneVenue.objects.create(
            name="Crush.lu Night",
            slug="crush-night",
            branding=RestophoneVenue.Branding.CRUSH,
        )
        self.table = RestophoneTable.objects.create(
            venue=self.venue,
            number=1,
            label="Table 1",
        )

    def test_table_kiosk_renders_crush_branding_and_allows_microphone(self):
        resp = self.client.get(f"/restophone/t/{self.table.device_token}/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Crush.lu · Restophone")
        self.assertContains(resp, "Table 1")
        self.assertContains(resp, 'id="batteryPill"')
        self.assertContains(resp, 'id="muteBtn"')
        self.assertContains(resp, "Mute Mic")
        self.assertIn("microphone=(self)", resp["Permissions-Policy"])

    def test_table_kiosk_mama_shelter_theme_in_french(self):
        venue = RestophoneVenue.objects.create(
            name="Mama Shelter Luxembourg",
            slug="mama-shelter-demo",
            branding=RestophoneVenue.Branding.MAMA_SHELTER,
            language=RestophoneVenue.Language.FR,
        )
        table = RestophoneTable.objects.create(venue=venue, number=4, label="Table 4")
        resp = self.client.get(f"/restophone/t/{table.device_token}/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '<html lang="fr">')
        self.assertContains(resp, 'class="brand-mamashelter"')
        self.assertContains(resp, "Mama Shelter")
        self.assertContains(resp, "Mama vous a installés à la")
        self.assertContains(resp, "Choisissez une table pour lancer la conversation")
        self.assertNotContains(resp, "Tables in the Room")
        config = resp.context["config"]
        self.assertEqual(config["strings"]["ring_table"], "Appeler")
        self.assertEqual(config["strings"]["flirt"], "Clin d'œil")
        self.assertEqual(config["strings"]["mute_mic"], "Couper micro")
        self.assertEqual(config["strings"]["host_help_sent"], "Mama prévenue")
        self.assertIn("Appel manqué", config["strings"]["missed_call"])
        self.assertIn("On se retrouve au bar ?", config["icebreakers"])

    def test_default_venue_keeps_english_copy(self):
        resp = self.client.get(f"/restophone/t/{self.table.device_token}/")
        self.assertContains(resp, '<html lang="en">')
        self.assertContains(resp, "Tables in the Room")
        self.assertEqual(resp.context["config"]["strings"]["ring_table"], "Ring Table")

    def test_table_kiosk_404_for_inactive_or_unknown_token(self):
        resp_missing = self.client.get("/restophone/t/does-not-exist-123/")
        self.assertEqual(resp_missing.status_code, 404)

        self.table.is_active = False
        self.table.save(update_fields=["is_active"])
        resp_inactive = self.client.get(f"/restophone/t/{self.table.device_token}/")
        self.assertEqual(resp_inactive.status_code, 404)

    def test_ice_servers_endpoint(self):
        resp = self.client.get(f"/restophone/t/{self.table.device_token}/ice-servers/")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["iceTransportPolicy"], "all")
        self.assertIn("iceServers", data)

    def test_host_console_requires_power_up_staff_group(self):
        # Anonymous -> redirect to login
        anon_resp = self.client.get(f"/restophone/host/{self.venue.slug}/")
        self.assertEqual(anon_resp.status_code, 302)

        # Plain is_staff without power_up_staff group -> denied (redirect to login)
        plain_staff = User.objects.create_user(
            "plain_staff", "plain@example.com", "pw", is_staff=True
        )
        self.client.force_login(plain_staff)
        plain_resp = self.client.get(f"/restophone/host/{self.venue.slug}/")
        self.assertEqual(plain_resp.status_code, 302)

        # Member of power_up_staff -> allowed
        group, _ = Group.objects.get_or_create(name=POWER_UP_STAFF_GROUP)
        plain_staff.groups.add(group)
        ok_resp = self.client.get(f"/restophone/host/{self.venue.slug}/")
        self.assertEqual(ok_resp.status_code, 200)
        self.assertContains(ok_resp, "Host Console")
        self.assertContains(ok_resp, 'id="reloadAllBtn"')
        self.assertContains(ok_resp, 'id="fleetSummary"')

        # Home page also works for superuser
        su = User.objects.create_superuser("su", "su@example.com", "pw")
        self.client.force_login(su)
        home_resp = self.client.get("/restophone/host/")
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, self.venue.name)


class RestophoneConsumerTests(TestCase):
    def setUp(self):
        patcher = patch("channels.db.close_old_connections", lambda *a, **kw: None)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.venue = RestophoneVenue.objects.create(
            name="Crush Pilot",
            slug="crush-pilot",
            branding=RestophoneVenue.Branding.CRUSH,
        )
        self.t1 = RestophoneTable.objects.create(
            venue=self.venue, number=1, label="Table 1"
        )
        self.t2 = RestophoneTable.objects.create(
            venue=self.venue, number=2, label="Table 2"
        )
        self.t3 = RestophoneTable.objects.create(
            venue=self.venue, number=3, label="Table 3"
        )

        group, _ = Group.objects.get_or_create(name=POWER_UP_STAFF_GROUP)
        self.staff_user = User.objects.create_user("host1", "host1@example.com", "pw")
        self.staff_user.groups.add(group)

    def _table_consumer(self, token: str, channel_name: str):
        c = RestophoneTableConsumer()
        c.scope = {"url_route": {"kwargs": {"device_token": token}}}
        c.channel_name = channel_name
        c.channel_layer = AsyncMock()
        c.accept = AsyncMock()
        c.close = AsyncMock()
        c.send_json = AsyncMock()
        return c

    def _host_consumer(self, user, slug: str, channel_name: str = "host-chan"):
        c = RestophoneHostConsumer()
        c.scope = {"user": user, "url_route": {"kwargs": {"venue_slug": slug}}}
        c.channel_name = channel_name
        c.channel_layer = AsyncMock()
        c.accept = AsyncMock()
        c.close = AsyncMock()
        c.send_json = AsyncMock()
        return c

    def test_invalid_table_token_closes(self):
        c = self._table_consumer("invalid-token-xyz", "c-bad")
        async_to_sync(c.connect)()
        c.close.assert_awaited_once_with(code=4404)
        c.accept.assert_not_awaited()

    def test_call_answer_signal_hangup_and_telemetry_flow(self):
        c1 = self._table_consumer(self.t1.device_token, "chan-t1")
        c2 = self._table_consumer(self.t2.device_token, "chan-t2")
        async_to_sync(c1.connect)()
        async_to_sync(c2.connect)()
        c1.accept.assert_awaited_once()
        c2.accept.assert_awaited_once()

        # Heartbeat updates telemetry
        async_to_sync(c1.receive_json)(
            {
                "action": "heartbeat",
                "battery_pct": 84,
                "is_charging": True,
                "handset_connected": True,
                "handset_name": "AB17X USB Audio",
            }
        )
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.battery_pct, 84)
        self.assertTrue(self.t1.is_charging)
        self.assertTrue(self.t1.handset_connected)
        self.assertEqual(self.t1.handset_name, "AB17X USB Audio")

        # Table 1 calls Table 2
        c1.channel_layer.group_send.reset_mock()
        async_to_sync(c1.receive_json)(
            {"action": "call", "target_table_id": str(self.t2.id)}
        )
        call = RestophoneCall.objects.get()
        self.assertEqual(call.status, RestophoneCall.Status.RINGING)
        self.assertEqual(call.caller_table_id, self.t1.id)
        self.assertEqual(call.callee_table_id, self.t2.id)

        sent_groups = [
            args[0] for args, _ in c1.channel_layer.group_send.call_args_list
        ]
        self.assertIn(table_group_name(self.t2.id), sent_groups)

        # Table 2 answers
        c2.channel_layer.group_send.reset_mock()
        async_to_sync(c2.receive_json)({"action": "answer", "call_id": str(call.id)})
        call.refresh_from_db()
        self.assertEqual(call.status, RestophoneCall.Status.ACTIVE)
        self.assertIsNotNone(call.answered_at)

        # WebRTC signaling relays only to peer table; Table 3 cannot inject into the call
        c1.channel_layer.group_send.reset_mock()
        async_to_sync(c1.receive_json)(
            {
                "action": "signal",
                "call_id": str(call.id),
                "signal_type": "offer",
                "payload": {"type": "offer", "sdp": "v=0"},
            }
        )
        c1.channel_layer.group_send.assert_awaited_once_with(
            table_group_name(self.t2.id),
            {
                "type": "table_event",
                "payload": {
                    "type": "webrtc_signal",
                    "call_id": str(call.id),
                    "from_table_id": str(self.t1.id),
                    "signal_type": "offer",
                    "payload": {"type": "offer", "sdp": "v=0"},
                },
            },
        )

        c3 = self._table_consumer(self.t3.device_token, "chan-t3")
        async_to_sync(c3.connect)()
        c3.channel_layer.group_send.reset_mock()
        async_to_sync(c3.receive_json)(
            {
                "action": "signal",
                "call_id": str(call.id),
                "signal_type": "offer",
                "payload": {"type": "offer", "sdp": "evil"},
            }
        )
        c3.channel_layer.group_send.assert_not_awaited()

        # Table 1 hangs up
        async_to_sync(c1.receive_json)({"action": "hangup", "call_id": str(call.id)})
        call.refresh_from_db()
        self.assertEqual(call.status, RestophoneCall.Status.ENDED)
        self.assertIsNotNone(call.ended_at)

    def test_dnd_blocks_calls_and_safety_alert_notifies_host(self):
        c1 = self._table_consumer(self.t1.device_token, "chan-t1")
        c2 = self._table_consumer(self.t2.device_token, "chan-t2")
        async_to_sync(c1.connect)()
        async_to_sync(c2.connect)()

        async_to_sync(c2.receive_json)({"action": "toggle_dnd"})
        self.t2.refresh_from_db()
        self.assertTrue(self.t2.dnd_enabled)

        c1.send_json.reset_mock()
        async_to_sync(c1.receive_json)(
            {"action": "call", "target_table_id": str(self.t2.id)}
        )
        self.assertEqual(RestophoneCall.objects.count(), 0)
        c1.send_json.assert_awaited_with(
            {"type": "call_error", "message": "Table 2 has Do Not Disturb enabled."}
        )

        # Safety alert
        c1.channel_layer.group_send.reset_mock()
        async_to_sync(c1.receive_json)(
            {
                "action": "safety_alert",
                "reported_table_id": str(self.t2.id),
                "note": "Need host",
            }
        )
        alert = RestophoneAlert.objects.get()
        self.assertEqual(alert.from_table_id, self.t1.id)
        self.assertEqual(alert.reported_table_id, self.t2.id)
        self.assertFalse(alert.resolved)
        sent_groups = [
            args[0] for args, _ in c1.channel_layer.group_send.call_args_list
        ]
        self.assertIn(host_group_name(self.venue.id), sent_groups)

    def test_host_auth_and_moderation_actions(self):
        anon = self._host_consumer(AnonymousUser(), self.venue.slug)
        async_to_sync(anon.connect)()
        anon.close.assert_awaited_once_with(code=4403)

        host = self._host_consumer(self.staff_user, self.venue.slug)
        async_to_sync(host.connect)()
        host.accept.assert_awaited_once()

        # Pause venue
        async_to_sync(host.receive_json)({"action": "toggle_live"})
        self.venue.refresh_from_db()
        self.assertFalse(self.venue.is_live)

        # Broadcast message
        async_to_sync(host.receive_json)(
            {"action": "set_broadcast", "message": "Round 2 starts now!"}
        )
        self.venue.refresh_from_db()
        self.assertEqual(self.venue.broadcast_message, "Round 2 starts now!")

        # Terminate active call
        self.t1.last_seen_at = timezone.now()
        self.t2.last_seen_at = timezone.now()
        self.t1.save(update_fields=["last_seen_at"])
        self.t2.save(update_fields=["last_seen_at"])
        call = RestophoneCall.objects.create(
            venue=self.venue,
            caller_table=self.t1,
            callee_table=self.t2,
            status=RestophoneCall.Status.ACTIVE,
        )
        async_to_sync(host.receive_json)(
            {"action": "terminate_call", "call_id": str(call.id)}
        )
        call.refresh_from_db()
        self.assertEqual(call.status, RestophoneCall.Status.TERMINATED_BY_HOST)

        # Block table + resolve alert
        alert = RestophoneAlert.objects.create(
            venue=self.venue, from_table=self.t1, note="Check"
        )
        async_to_sync(host.receive_json)(
            {"action": "toggle_block", "table_id": str(self.t2.id)}
        )
        async_to_sync(host.receive_json)(
            {"action": "resolve_alert", "alert_id": str(alert.id)}
        )
        self.t2.refresh_from_db()
        alert.refresh_from_db()
        self.assertTrue(self.t2.is_blocked)
        self.assertTrue(alert.resolved)

        # Host reload broadcast (all tables + single table)
        host.channel_layer.group_send.reset_mock()
        async_to_sync(host.receive_json)({"action": "reload_tables"})
        host.channel_layer.group_send.assert_awaited_once_with(
            venue_group_name(self.venue.id),
            {"type": "table_event", "payload": {"type": "host_reload"}},
        )

        host.channel_layer.group_send.reset_mock()
        async_to_sync(host.receive_json)(
            {"action": "reload_tables", "table_id": str(self.t2.id)}
        )
        host.channel_layer.group_send.assert_awaited_once_with(
            table_group_name(self.t2.id),
            {"type": "table_event", "payload": {"type": "host_reload"}},
        )

    def test_stale_ring_expires_caller_hangup_metadata_and_alert_dedupe(self):
        # A stale ringing call older than 45s expires to MISSED on table connect
        stale_call = RestophoneCall.objects.create(
            venue=self.venue,
            caller_table=self.t3,
            callee_table=self.t1,
            status=RestophoneCall.Status.RINGING,
        )
        RestophoneCall.objects.filter(pk=stale_call.pk).update(
            started_at=timezone.now() - timedelta(seconds=60)
        )

        c1 = self._table_consumer(self.t1.device_token, "chan-t1")
        c2 = self._table_consumer(self.t2.device_token, "chan-t2")
        async_to_sync(c1.connect)()
        async_to_sync(c2.connect)()

        stale_call.refresh_from_db()
        self.assertEqual(stale_call.status, RestophoneCall.Status.MISSED)
        self.assertIsNotNone(stale_call.ended_at)
        sent_types = [call.args[0]["type"] for call in c1.send_json.call_args_list]
        self.assertNotIn("incoming_call", sent_types)

        # Caller cancelling a ringing call sends caller_id + caller_label for missed toast
        async_to_sync(c1.receive_json)(
            {"action": "call", "target_table_id": str(self.t2.id)}
        )
        ringing_call = RestophoneCall.objects.get(status=RestophoneCall.Status.RINGING)
        c1.channel_layer.group_send.reset_mock()
        async_to_sync(c1.receive_json)(
            {"action": "hangup", "call_id": str(ringing_call.id)}
        )
        ringing_call.refresh_from_db()
        self.assertEqual(ringing_call.status, RestophoneCall.Status.MISSED)
        callee_payloads = [
            call.args[1]["payload"]
            for call in c1.channel_layer.group_send.call_args_list
            if call.args[0] == table_group_name(self.t2.id)
        ]
        self.assertEqual(len(callee_payloads), 1)
        self.assertEqual(callee_payloads[0]["type"], "call_ended")
        self.assertEqual(callee_payloads[0]["reason"], RestophoneCall.Status.MISSED)
        self.assertEqual(callee_payloads[0]["caller_id"], str(self.t1.id))
        self.assertEqual(callee_payloads[0]["caller_label"], "Table 1")

        # Duplicate safety_alert within 15s does not create a second DB row or spam host
        c1.send_json.reset_mock()
        c1.channel_layer.group_send.reset_mock()
        async_to_sync(c1.receive_json)({"action": "safety_alert", "note": "Help"})
        async_to_sync(c1.receive_json)({"action": "safety_alert", "note": "Help"})
        self.assertEqual(RestophoneAlert.objects.count(), 1)
        self.assertEqual(c1.send_json.await_count, 2)
        host_alerts = [
            call
            for call in c1.channel_layer.group_send.call_args_list
            if call.args[0] == host_group_name(self.venue.id)
            and call.args[1].get("type") == "host_alert"
        ]
        self.assertEqual(len(host_alerts), 1)
