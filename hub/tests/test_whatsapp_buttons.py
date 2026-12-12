"""Coach button payloads and transport safeguards. All network calls are mocked."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from hub.models import ErasedPhoneNumber, WhatsAppMessage
from hub.tests.test_whatsapp_service import (
    SENT_BODY,
    graph_response,
    meta_test_settings,
)
from hub.whatsapp_service import (
    deliver_whatsapp_buttons,
    deliver_whatsapp_template,
    queue_whatsapp_template,
)


@meta_test_settings
class WhatsAppButtonsTests(TestCase):
    def setUp(self):
        self.sender = User.objects.create_user(username="button-coach")
        self.post = self.enterContext(
            patch(
                "hub.whatsapp_service.requests.post",
                return_value=graph_response(body=SENT_BODY),
            )
        )

    def queued(self, number="2000"):
        return WhatsAppMessage.objects.create(
            user=self.sender,
            recipient="+352621000001",
            business_phone_number_id=number,
            text="Choose a time",
        )

    def test_template_preserves_body_and_appends_ordered_quick_replies(self):
        message = queue_whatsapp_template(
            sender=self.sender,
            recipient="+352621000001",
            template_name="crush_coach_welcome",
            language="fr",
            parameters={"1": "Lou"},
            phone_number_id="2000",
        )
        deliver_whatsapp_template(message, quick_replies=["choose", "contact"])
        components = self.post.call_args.kwargs["json"]["template"]["components"]
        self.assertEqual(
            components[0],
            {"type": "body", "parameters": [{"type": "text", "text": "Lou"}]},
        )
        for index, key in enumerate(("choose", "contact")):
            self.assertEqual(
                components[index + 1],
                {
                    "type": "button",
                    "sub_type": "quick_reply",
                    "index": str(index),
                    "parameters": [{"type": "payload", "payload": key}],
                },
            )

    def test_default_reply_and_explicit_direct_send(self):
        for ttl in (None, 30, 43200):
            with self.subTest(ttl=ttl):
                message = self.queued()
                kwargs = {} if ttl is None else {"ttl_seconds": ttl}
                deliver_whatsapp_buttons(
                    message, buttons=[("slot-1", "18:30")], **kwargs
                )
                self.assertTrue(self.post.call_args.args[0].endswith("/2000/messages"))
                payload = self.post.call_args.kwargs["json"]
                self.assertEqual(payload["to"], "352621000001")
                self.assertEqual(payload["type"], "interactive")
                self.assertEqual(
                    payload["interactive"],
                    {
                        "type": "button",
                        "body": {"text": message.text},
                        "action": {
                            "buttons": [
                                {
                                    "type": "reply",
                                    "reply": {"id": "slot-1", "title": "18:30"},
                                }
                            ]
                        },
                    },
                )
                if ttl is None:
                    self.assertNotIn("category", payload)
                    self.assertNotIn("ttl_seconds", payload)
                else:
                    self.assertEqual(payload["category"], "utility")
                    self.assertEqual(payload["ttl_seconds"], ttl)
                message.refresh_from_db()
                self.assertEqual(message.status, WhatsAppMessage.Status.SENT)
                self.assertEqual(message.wa_message_id, SENT_BODY["messages"][0]["id"])

    def test_invalid_coach_number_never_falls_back_to_main(self):
        for number in ("", " ", "12345", "../other"):
            message = self.queued(number)
            deliver_whatsapp_buttons(message, buttons=[("slot", "18:30")])
            self.assertEqual(message.status, WhatsAppMessage.Status.FAILED)
            reply = self.queued(number)
            deliver_whatsapp_template(reply, quick_replies=["choose"])
            self.assertEqual(reply.status, WhatsAppMessage.Status.FAILED)
        self.post.assert_not_called()

    def test_reject_invalid_buttons_and_ttl_before_post(self):
        buttons = [("a", "One"), ("b", "Two"), ("c", "Three")]
        for bad in ([], buttons + [("d", "Four")], [("", "Time")], buttons[:1] * 2):
            message = deliver_whatsapp_buttons(self.queued(), buttons=bad)
            self.assertEqual(message.status, WhatsAppMessage.Status.FAILED)
        for ttl in (0, 29, 43201, "30", 30.5):
            message = deliver_whatsapp_buttons(
                self.queued(), buttons=buttons, ttl_seconds=ttl
            )
            self.assertEqual(message.status, WhatsAppMessage.Status.FAILED)
        self.post.assert_not_called()

    def test_transport_failure_and_erasure_during_delivery(self):
        message = self.queued()

        def erase_during_send(*args, **kwargs):
            ErasedPhoneNumber.record([message.recipient])
            return graph_response(ok=False, status_code=400, body={"error": {}})

        self.post.side_effect = erase_during_send
        deliver_whatsapp_buttons(message, buttons=[("slot", "18:30")])
        message.refresh_from_db()
        self.assertEqual(message.status, WhatsAppMessage.Status.FAILED)
        self.assertEqual(message.recipient, "")
        self.assertEqual(message.text, "")
        self.assertEqual(message.status_history, [])
