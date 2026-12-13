"""Django Channels WebSocket consumers for Restophone table signaling and host console."""

from __future__ import annotations

import time
import uuid
from datetime import timedelta

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from power_up.permissions import is_power_up_staff

from .models import (
    RestophoneAlert,
    RestophoneCall,
    RestophoneTable,
    RestophoneVenue,
)

MAX_MESSAGE_CHARS = 32 * 1024
MAX_MESSAGES_PER_MINUTE = 240
ALLOWED_SIGNAL_TYPES = ("offer", "answer", "ice")
RING_TIMEOUT_SECONDS = 45
ALERT_DEDUPE_SECONDS = 15


def _expire_stale_ringing_calls(venue_id) -> int:
    """Mark unanswered ringing calls older than RING_TIMEOUT_SECONDS as missed."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=RING_TIMEOUT_SECONDS)
    return RestophoneCall.objects.filter(
        venue_id=venue_id,
        status=RestophoneCall.Status.RINGING,
        started_at__lt=cutoff,
    ).update(status=RestophoneCall.Status.MISSED, ended_at=now)


def venue_group_name(venue_id) -> str:
    return f"restophone.venue.{venue_id}"


def host_group_name(venue_id) -> str:
    return f"restophone.host.{venue_id}"


def table_group_name(table_id) -> str:
    return f"restophone.table.{table_id}"


def _derive_table_status(
    table: RestophoneTable, ringing_ids: set, active_ids: set
) -> str:
    if table.is_blocked:
        return "blocked"
    if table.id in ringing_ids:
        return "ringing"
    if table.id in active_ids:
        return "in_call"
    if table.dnd_enabled:
        return "dnd"
    if table.is_online:
        return "available"
    return "offline"


def serialize_venue_snapshot(venue_id, include_host_details: bool = False) -> dict:
    venue = RestophoneVenue.objects.get(pk=venue_id)
    tables = list(
        RestophoneTable.objects.filter(venue_id=venue_id, is_active=True).order_by(
            "number", "label"
        )
    )
    live_calls = list(
        RestophoneCall.objects.filter(
            venue_id=venue_id,
            status__in=RestophoneCall.ACTIVE_STATUSES,
        ).select_related("caller_table", "callee_table")
    )

    ringing_ids = set()
    active_ids = set()
    active_calls_payload = []
    for call in live_calls:
        if call.status == RestophoneCall.Status.RINGING:
            ringing_ids.add(call.caller_table_id)
            ringing_ids.add(call.callee_table_id)
        else:
            active_ids.add(call.caller_table_id)
            active_ids.add(call.callee_table_id)

        if include_host_details:
            active_calls_payload.append(
                {
                    "id": str(call.id),
                    "caller_table_id": str(call.caller_table_id),
                    "caller_label": call.caller_table.label,
                    "callee_table_id": str(call.callee_table_id),
                    "callee_label": call.callee_table.label,
                    "status": call.status,
                    "started_at": call.started_at.isoformat(),
                }
            )

    tables_payload = []
    for table in tables:
        entry = {
            "id": str(table.id),
            "number": table.number,
            "label": table.label,
            "status": _derive_table_status(table, ringing_ids, active_ids),
            "dnd_enabled": table.dnd_enabled,
        }
        if include_host_details:
            entry.update(
                {
                    "device_token": table.device_token,
                    "kiosk_path": reverse(
                        "restophone:table_kiosk",
                        urlconf="azureproject.urls_power_up",
                        kwargs={"device_token": table.device_token},
                    ),
                    "is_blocked": table.is_blocked,
                    "is_online": table.is_online,
                    "battery_pct": table.battery_pct,
                    "is_charging": table.is_charging,
                    "handset_connected": table.handset_connected,
                    "handset_name": table.handset_name,
                    "last_seen_at": (
                        table.last_seen_at.isoformat() if table.last_seen_at else None
                    ),
                }
            )
        tables_payload.append(entry)

    payload = {
        "venue": {
            "id": str(venue.id),
            "name": venue.name,
            "slug": venue.slug,
            "branding": venue.branding,
            "display_title": venue.effective_title,
            "subtitle": venue.subtitle,
            "is_live": venue.is_live,
            "broadcast_message": venue.broadcast_message,
        },
        "tables": tables_payload,
    }
    if include_host_details:
        alerts = list(
            RestophoneAlert.objects.filter(venue_id=venue_id, resolved=False)
            .select_related("from_table", "reported_table")
            .order_by("-created_at")[:25]
        )
        payload["active_calls"] = active_calls_payload
        payload["alerts"] = [
            {
                "id": str(alert.id),
                "from_table_label": alert.from_table.label,
                "reported_table_label": (
                    alert.reported_table.label if alert.reported_table else ""
                ),
                "note": alert.note,
                "created_at": alert.created_at.isoformat(),
            }
            for alert in alerts
        ]
    return payload


class _RateLimitMixin:
    def _reset_rate_limit(self):
        self._rl_window_start = time.monotonic()
        self._rl_count = 0

    def _within_rate_limit(self) -> bool:
        now = time.monotonic()
        if now - self._rl_window_start >= 60.0:
            self._rl_window_start = now
            self._rl_count = 0
        self._rl_count += 1
        return self._rl_count <= MAX_MESSAGES_PER_MINUTE


class RestophoneTableConsumer(_RateLimitMixin, AsyncJsonWebsocketConsumer):
    """Per-table WebSocket handling presence, call setup, and WebRTC signaling."""

    async def connect(self):
        self.device_token = self.scope["url_route"]["kwargs"]["device_token"]
        table_info = await self._connect_table(self.device_token)
        if table_info is None:
            await self.close(code=4404)
            return

        self.table_id = table_info["table_id"]
        self.venue_id = table_info["venue_id"]
        self.venue_group = venue_group_name(self.venue_id)
        self.host_group = host_group_name(self.venue_id)
        self.table_group = table_group_name(self.table_id)
        self._reset_rate_limit()

        if self.channel_layer is not None:
            await self.channel_layer.group_add(self.venue_group, self.channel_name)
            await self.channel_layer.group_add(self.table_group, self.channel_name)

        await self.accept()
        await self.send_json({"type": "venue_snapshot", "data": table_info["snapshot"]})
        if table_info["pending_ring"]:
            await self.send_json(
                {"type": "incoming_call", **table_info["pending_ring"]}
            )
        await self._broadcast_snapshots()

    async def disconnect(self, close_code):
        if hasattr(self, "table_id"):
            await self._disconnect_table(self.table_id)
            if self.channel_layer is not None:
                await self.channel_layer.group_discard(
                    self.venue_group, self.channel_name
                )
                await self.channel_layer.group_discard(
                    self.table_group, self.channel_name
                )
            await self._broadcast_snapshots()

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if not text_data or len(text_data) > MAX_MESSAGE_CHARS:
            return
        if not self._within_rate_limit():
            return
        await super().receive(text_data=text_data, bytes_data=bytes_data, **kwargs)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        action = content.get("action")
        if action == "heartbeat":
            await self._update_heartbeat(content)
            await self._broadcast_host_snapshot()
        elif action == "toggle_dnd":
            await self._toggle_dnd()
            await self._broadcast_snapshots()
        elif action == "call":
            await self._handle_call(content)
        elif action == "answer":
            await self._handle_answer(content)
        elif action in ("decline", "hangup"):
            await self._handle_hangup(content, is_decline=(action == "decline"))
        elif action == "signal":
            await self._handle_signal(content)
        elif action == "icebreaker":
            await self._handle_icebreaker(content)
        elif action == "safety_alert":
            await self._handle_safety_alert(content)

    # ---- Group message handlers ----

    async def venue_snapshot(self, event):
        await self.send_json({"type": "venue_snapshot", "data": event["data"]})

    async def table_event(self, event):
        await self.send_json(event["payload"])

    # ---- Action handlers ----

    async def _handle_call(self, content):
        target_id = str(content.get("target_table_id", "")).strip()
        result = await self._db_start_call(target_id)
        if result.get("error"):
            await self.send_json({"type": "call_error", "message": result["error"]})
            return

        if self.channel_layer is not None:
            await self.channel_layer.group_send(
                table_group_name(result["callee_id"]),
                {
                    "type": "table_event",
                    "payload": {
                        "type": "incoming_call",
                        "call_id": result["call_id"],
                        "from_table_id": result["caller_id"],
                        "from_table_label": result["caller_label"],
                    },
                },
            )
        await self.send_json(
            {
                "type": "outgoing_ringing",
                "call_id": result["call_id"],
                "to_table_id": result["callee_id"],
                "to_table_label": result["callee_label"],
            }
        )
        await self._broadcast_snapshots()

    async def _handle_answer(self, content):
        call_id = str(content.get("call_id", "")).strip()
        result = await self._db_answer_call(call_id)
        if result.get("error"):
            await self.send_json({"type": "call_error", "message": result["error"]})
            return

        if self.channel_layer is not None:
            await self.channel_layer.group_send(
                table_group_name(result["caller_id"]),
                {
                    "type": "table_event",
                    "payload": {
                        "type": "call_answered",
                        "call_id": result["call_id"],
                        "by_table_id": result["callee_id"],
                        "by_table_label": result["callee_label"],
                    },
                },
            )
        await self._broadcast_snapshots()

    async def _handle_hangup(self, content, is_decline: bool):
        call_id = str(content.get("call_id", "")).strip()
        result = await self._db_end_call(call_id, is_decline=is_decline)
        if not result:
            return
        payload = {
            "type": "call_ended",
            "call_id": result["call_id"],
            "reason": result["reason"],
            "ended_by_table_id": str(self.table_id),
            "caller_id": result["caller_id"],
            "caller_label": result["caller_label"],
        }
        if self.channel_layer is not None:
            for tid in (result["caller_id"], result["callee_id"]):
                await self.channel_layer.group_send(
                    table_group_name(tid),
                    {"type": "table_event", "payload": payload},
                )
        await self._broadcast_snapshots()

    async def _handle_signal(self, content):
        sig_type = content.get("signal_type")
        if sig_type not in ALLOWED_SIGNAL_TYPES:
            return
        call_id = str(content.get("call_id", "")).strip()
        payload = content.get("payload")
        if payload is None:
            return
        peer_id = await self._db_signal_peer(call_id)
        if not peer_id or self.channel_layer is None:
            return
        await self.channel_layer.group_send(
            table_group_name(peer_id),
            {
                "type": "table_event",
                "payload": {
                    "type": "webrtc_signal",
                    "call_id": call_id,
                    "from_table_id": str(self.table_id),
                    "signal_type": sig_type,
                    "payload": payload,
                },
            },
        )

    async def _handle_icebreaker(self, content):
        target_id = str(content.get("target_table_id", "")).strip()
        try:
            prompt_index = int(content.get("prompt_index"))
        except (TypeError, ValueError):
            return
        result = await self._db_send_icebreaker(target_id, prompt_index)
        if result.get("error"):
            await self.send_json({"type": "call_error", "message": result["error"]})
            return
        if self.channel_layer is not None:
            await self.channel_layer.group_send(
                table_group_name(result["target_id"]),
                {
                    "type": "table_event",
                    "payload": {
                        "type": "icebreaker_received",
                        "from_table_id": str(self.table_id),
                        "from_table_label": result["from_label"],
                        "prompt": result["prompt"],
                    },
                },
            )
        await self.send_json(
            {
                "type": "icebreaker_sent",
                "to_table_label": result["target_label"],
                "prompt": result["prompt"],
            }
        )

    async def _handle_safety_alert(self, content):
        reported_id = str(content.get("reported_table_id", "") or "").strip()
        note = str(content.get("note", "") or "").strip()[:240]
        alert_data = await self._db_create_alert(reported_id, note)
        if alert_data is None:
            return
        is_duplicate = bool(alert_data.pop("duplicate", False))
        await self.send_json({"type": "alert_confirmed"})
        if not is_duplicate:
            if self.channel_layer is not None:
                await self.channel_layer.group_send(
                    self.host_group,
                    {
                        "type": "host_alert",
                        "alert": alert_data,
                    },
                )
            await self._broadcast_host_snapshot()

    async def _broadcast_snapshots(self):
        if self.channel_layer is None:
            return
        guest_snap, host_snap = await self._db_both_snapshots()
        await self.channel_layer.group_send(
            self.venue_group,
            {"type": "venue_snapshot", "data": guest_snap},
        )
        await self.channel_layer.group_send(
            self.host_group,
            {"type": "host_snapshot", "data": host_snap},
        )

    async def _broadcast_host_snapshot(self):
        if self.channel_layer is None:
            return
        host_snap = await self._db_host_snapshot()
        await self.channel_layer.group_send(
            self.host_group,
            {"type": "host_snapshot", "data": host_snap},
        )

    # ---- Database operations ----

    @database_sync_to_async
    def _connect_table(self, token: str):
        table = (
            RestophoneTable.objects.select_related("venue")
            .filter(device_token=token, is_active=True)
            .first()
        )
        if table is None:
            return None
        table.last_seen_at = timezone.now()
        table.save(update_fields=["last_seen_at"])

        _expire_stale_ringing_calls(table.venue_id)

        pending = (
            RestophoneCall.objects.filter(
                callee_table_id=table.id,
                status=RestophoneCall.Status.RINGING,
            )
            .select_related("caller_table")
            .first()
        )
        pending_ring = None
        if pending is not None:
            pending_ring = {
                "call_id": str(pending.id),
                "from_table_id": str(pending.caller_table_id),
                "from_table_label": pending.caller_table.label,
            }

        return {
            "table_id": table.id,
            "venue_id": table.venue_id,
            "snapshot": serialize_venue_snapshot(
                table.venue_id, include_host_details=False
            ),
            "pending_ring": pending_ring,
        }

    @database_sync_to_async
    def _disconnect_table(self, table_id):
        RestophoneTable.objects.filter(pk=table_id).update(last_seen_at=None)

    @database_sync_to_async
    def _update_heartbeat(self, content: dict):
        update_fields = ["last_seen_at"]
        table = RestophoneTable.objects.filter(pk=self.table_id).first()
        if table is None:
            return
        table.last_seen_at = timezone.now()

        if "battery_pct" in content and content["battery_pct"] is not None:
            try:
                pct = int(content["battery_pct"])
                if 0 <= pct <= 100:
                    table.battery_pct = pct
                    update_fields.append("battery_pct")
            except (TypeError, ValueError):
                pass
        if "is_charging" in content:
            table.is_charging = bool(content["is_charging"])
            update_fields.append("is_charging")
        if "handset_connected" in content and content["handset_connected"] is not None:
            table.handset_connected = bool(content["handset_connected"])
            update_fields.append("handset_connected")
        if "handset_name" in content and content["handset_name"] is not None:
            table.handset_name = str(content["handset_name"])[:120]
            update_fields.append("handset_name")

        table.save(update_fields=update_fields)

    @database_sync_to_async
    def _toggle_dnd(self):
        with transaction.atomic():
            table = RestophoneTable.objects.select_for_update().get(pk=self.table_id)
            table.dnd_enabled = not table.dnd_enabled
            table.save(update_fields=["dnd_enabled"])

    @database_sync_to_async
    def _db_start_call(self, target_id: str) -> dict:
        try:
            target_uuid = uuid.UUID(target_id)
        except ValueError:
            return {"error": "Invalid target table."}

        with transaction.atomic():
            venue = RestophoneVenue.objects.select_for_update().get(pk=self.venue_id)
            if not venue.is_live:
                return {"error": "Calls are paused right now for a host announcement."}

            caller = RestophoneTable.objects.select_for_update().get(pk=self.table_id)
            if not caller.is_active or caller.is_blocked:
                return {"error": "This table cannot place calls right now."}

            if target_uuid == caller.id:
                return {"error": "Cannot call your own table."}

            callee = (
                RestophoneTable.objects.select_for_update()
                .filter(pk=target_uuid, venue_id=self.venue_id, is_active=True)
                .first()
            )
            if callee is None:
                return {"error": "Table not found."}
            if callee.is_blocked:
                return {"error": f"{callee.label} is unavailable."}
            if callee.dnd_enabled:
                return {"error": f"{callee.label} has Do Not Disturb enabled."}
            if not callee.is_online:
                return {"error": f"{callee.label} is currently offline."}

            _expire_stale_ringing_calls(self.venue_id)

            busy = (
                RestophoneCall.objects.filter(
                    venue_id=self.venue_id,
                    status__in=RestophoneCall.ACTIVE_STATUSES,
                )
                .filter(
                    Q(caller_table_id__in=(caller.id, callee.id))
                    | Q(callee_table_id__in=(caller.id, callee.id))
                )
                .exists()
            )
            if busy:
                return {"error": "One of the tables is already on another call."}

            call = RestophoneCall.objects.create(
                venue_id=self.venue_id,
                caller_table=caller,
                callee_table=callee,
                status=RestophoneCall.Status.RINGING,
            )
            return {
                "call_id": str(call.id),
                "caller_id": str(caller.id),
                "caller_label": caller.label,
                "callee_id": str(callee.id),
                "callee_label": callee.label,
            }

    @database_sync_to_async
    def _db_answer_call(self, call_id: str) -> dict:
        try:
            call_uuid = uuid.UUID(call_id)
        except ValueError:
            return {"error": "Invalid call ID."}

        with transaction.atomic():
            call = (
                RestophoneCall.objects.select_for_update()
                .select_related("caller_table", "callee_table")
                .filter(
                    pk=call_uuid,
                    callee_table_id=self.table_id,
                    status=RestophoneCall.Status.RINGING,
                )
                .first()
            )
            if call is None:
                return {"error": "Call is no longer ringing."}
            call.status = RestophoneCall.Status.ACTIVE
            call.answered_at = timezone.now()
            call.save(update_fields=["status", "answered_at"])
            return {
                "call_id": str(call.id),
                "caller_id": str(call.caller_table_id),
                "callee_id": str(call.callee_table_id),
                "callee_label": call.callee_table.label,
            }

    @database_sync_to_async
    def _db_end_call(self, call_id: str, is_decline: bool):
        with transaction.atomic():
            qs = (
                RestophoneCall.objects.select_for_update()
                .select_related("caller_table")
                .filter(
                    venue_id=self.venue_id,
                    status__in=RestophoneCall.ACTIVE_STATUSES,
                )
                .filter(
                    Q(caller_table_id=self.table_id) | Q(callee_table_id=self.table_id)
                )
            )
            if call_id:
                try:
                    qs = qs.filter(pk=uuid.UUID(call_id))
                except ValueError:
                    return None
            call = qs.first()
            if call is None:
                return None

            if call.status == RestophoneCall.Status.RINGING:
                if is_decline or self.table_id == call.callee_table_id:
                    call.status = RestophoneCall.Status.DECLINED
                else:
                    call.status = RestophoneCall.Status.MISSED
            else:
                call.status = RestophoneCall.Status.ENDED

            call.ended_at = timezone.now()
            call.save(update_fields=["status", "ended_at"])
            return {
                "call_id": str(call.id),
                "caller_id": str(call.caller_table_id),
                "caller_label": call.caller_table.label,
                "callee_id": str(call.callee_table_id),
                "reason": call.status,
            }

    @database_sync_to_async
    def _db_signal_peer(self, call_id: str):
        try:
            call_uuid = uuid.UUID(call_id)
        except ValueError:
            return None
        call = RestophoneCall.objects.filter(
            pk=call_uuid,
            status__in=RestophoneCall.ACTIVE_STATUSES,
        ).first()
        if call is None:
            return None
        if self.table_id == call.caller_table_id:
            return str(call.callee_table_id)
        if self.table_id == call.callee_table_id:
            return str(call.caller_table_id)
        return None

    @database_sync_to_async
    def _db_send_icebreaker(self, target_id: str, prompt_index: int) -> dict:
        try:
            target_uuid = uuid.UUID(target_id)
        except ValueError:
            return {"error": "Invalid target table."}
        venue = RestophoneVenue.objects.get(pk=self.venue_id)
        if not venue.is_live:
            return {"error": "Venue is currently paused."}
        prompts = venue.icebreaker_list()
        if prompt_index < 0 or prompt_index >= len(prompts):
            return {"error": "Invalid icebreaker."}
        caller = RestophoneTable.objects.get(pk=self.table_id)
        if caller.is_blocked:
            return {"error": "This table cannot send prompts right now."}
        callee = RestophoneTable.objects.filter(
            pk=target_uuid, venue_id=self.venue_id, is_active=True
        ).first()
        if (
            callee is None
            or callee.id == caller.id
            or callee.is_blocked
            or callee.dnd_enabled
        ):
            return {"error": "Target table is unavailable."}
        return {
            "target_id": str(callee.id),
            "target_label": callee.label,
            "from_label": caller.label,
            "prompt": prompts[prompt_index],
        }

    @database_sync_to_async
    def _db_create_alert(self, reported_id: str, note: str):
        reported = None
        if reported_id:
            try:
                reported = RestophoneTable.objects.filter(
                    pk=uuid.UUID(reported_id), venue_id=self.venue_id
                ).first()
            except ValueError:
                reported = None
        caller = RestophoneTable.objects.get(pk=self.table_id)
        cutoff = timezone.now() - timedelta(seconds=ALERT_DEDUPE_SECONDS)
        existing = (
            RestophoneAlert.objects.select_related("reported_table")
            .filter(
                venue_id=self.venue_id,
                from_table=caller,
                resolved=False,
                created_at__gte=cutoff,
            )
            .first()
        )
        if existing is not None:
            return {
                "duplicate": True,
                "id": str(existing.id),
                "from_table_label": caller.label,
                "reported_table_label": (
                    existing.reported_table.label if existing.reported_table else ""
                ),
                "note": existing.note,
                "created_at": existing.created_at.isoformat(),
            }
        alert = RestophoneAlert.objects.create(
            venue_id=self.venue_id,
            from_table=caller,
            reported_table=reported,
            note=note,
        )
        return {
            "id": str(alert.id),
            "from_table_label": caller.label,
            "reported_table_label": reported.label if reported else "",
            "note": alert.note,
            "created_at": alert.created_at.isoformat(),
        }

    @database_sync_to_async
    def _db_both_snapshots(self):
        return (
            serialize_venue_snapshot(self.venue_id, include_host_details=False),
            serialize_venue_snapshot(self.venue_id, include_host_details=True),
        )

    @database_sync_to_async
    def _db_host_snapshot(self):
        return serialize_venue_snapshot(self.venue_id, include_host_details=True)


class RestophoneHostConsumer(_RateLimitMixin, AsyncJsonWebsocketConsumer):
    """Staff-authenticated host/coach console WebSocket for live moderation."""

    async def connect(self):
        user = self.scope.get("user")
        if not await database_sync_to_async(is_power_up_staff)(user):
            await self.close(code=4403)
            return

        venue_slug = self.scope["url_route"]["kwargs"]["venue_slug"]
        snapshot = await self._load_venue_snapshot(venue_slug)
        if snapshot is None:
            await self.close(code=4404)
            return

        self.venue_id = snapshot["venue"]["id"]
        self.venue_group = venue_group_name(self.venue_id)
        self.host_group = host_group_name(self.venue_id)
        self._reset_rate_limit()

        if self.channel_layer is not None:
            await self.channel_layer.group_add(self.host_group, self.channel_name)

        await self.accept()
        await self.send_json({"type": "host_snapshot", "data": snapshot})

    async def disconnect(self, close_code):
        if hasattr(self, "host_group") and self.channel_layer is not None:
            await self.channel_layer.group_discard(self.host_group, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if not text_data or len(text_data) > MAX_MESSAGE_CHARS:
            return
        if not self._within_rate_limit():
            return
        await super().receive(text_data=text_data, bytes_data=bytes_data, **kwargs)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        action = content.get("action")
        if action == "toggle_live":
            await self._db_toggle_live()
            await self._broadcast_snapshots()
        elif action == "set_broadcast":
            msg = str(content.get("message", "") or "").strip()[:240]
            await self._db_set_broadcast(msg)
            await self._broadcast_snapshots()
        elif action == "terminate_call":
            call_id = str(content.get("call_id", "")).strip()
            ended = await self._db_terminate_call(call_id)
            if ended and self.channel_layer is not None:
                payload = {
                    "type": "call_ended",
                    "call_id": ended["call_id"],
                    "reason": "terminated_by_host",
                    "ended_by_table_id": "host",
                }
                for tid in (ended["caller_id"], ended["callee_id"]):
                    await self.channel_layer.group_send(
                        table_group_name(tid),
                        {"type": "table_event", "payload": payload},
                    )
            await self._broadcast_snapshots()
        elif action == "toggle_block":
            table_id = str(content.get("table_id", "")).strip()
            await self._db_toggle_block(table_id)
            await self._broadcast_snapshots()
        elif action == "resolve_alert":
            alert_id = str(content.get("alert_id", "")).strip()
            await self._db_resolve_alert(alert_id)
            await self._broadcast_host_snapshot()
        elif action == "ring_test":
            table_id = str(content.get("table_id", "")).strip()
            if (
                await self._db_table_in_venue(table_id)
                and self.channel_layer is not None
            ):
                await self.channel_layer.group_send(
                    table_group_name(table_id),
                    {"type": "table_event", "payload": {"type": "host_ring_test"}},
                )
        elif action == "reload_tables":
            if self.channel_layer is None:
                return
            table_id = str(content.get("table_id", "") or "").strip()
            if table_id:
                if await self._db_table_in_venue(table_id):
                    await self.channel_layer.group_send(
                        table_group_name(table_id),
                        {"type": "table_event", "payload": {"type": "host_reload"}},
                    )
            else:
                await self.channel_layer.group_send(
                    self.venue_group,
                    {"type": "table_event", "payload": {"type": "host_reload"}},
                )

    async def host_snapshot(self, event):
        await self.send_json({"type": "host_snapshot", "data": event["data"]})

    async def host_alert(self, event):
        await self.send_json({"type": "safety_alert", "alert": event["alert"]})

    async def _broadcast_snapshots(self):
        if self.channel_layer is None:
            return
        guest_snap, host_snap = await self._db_both_snapshots()
        await self.channel_layer.group_send(
            self.venue_group,
            {"type": "venue_snapshot", "data": guest_snap},
        )
        await self.channel_layer.group_send(
            self.host_group,
            {"type": "host_snapshot", "data": host_snap},
        )

    async def _broadcast_host_snapshot(self):
        if self.channel_layer is None:
            return
        host_snap = await self._db_host_snapshot()
        await self.channel_layer.group_send(
            self.host_group,
            {"type": "host_snapshot", "data": host_snap},
        )

    @database_sync_to_async
    def _load_venue_snapshot(self, slug: str):
        venue = RestophoneVenue.objects.filter(slug=slug).first()
        if venue is None:
            return None
        return serialize_venue_snapshot(venue.id, include_host_details=True)

    @database_sync_to_async
    def _db_toggle_live(self):
        with transaction.atomic():
            venue = RestophoneVenue.objects.select_for_update().get(pk=self.venue_id)
            venue.is_live = not venue.is_live
            venue.save(update_fields=["is_live", "updated_at"])

    @database_sync_to_async
    def _db_set_broadcast(self, message: str):
        RestophoneVenue.objects.filter(pk=self.venue_id).update(
            broadcast_message=message,
            updated_at=timezone.now(),
        )

    @database_sync_to_async
    def _db_terminate_call(self, call_id: str):
        try:
            call_uuid = uuid.UUID(call_id)
        except ValueError:
            return None
        with transaction.atomic():
            call = (
                RestophoneCall.objects.select_for_update()
                .filter(
                    pk=call_uuid,
                    venue_id=self.venue_id,
                    status__in=RestophoneCall.ACTIVE_STATUSES,
                )
                .first()
            )
            if call is None:
                return None
            call.status = RestophoneCall.Status.TERMINATED_BY_HOST
            call.ended_at = timezone.now()
            call.save(update_fields=["status", "ended_at"])
            return {
                "call_id": str(call.id),
                "caller_id": str(call.caller_table_id),
                "callee_id": str(call.callee_table_id),
            }

    @database_sync_to_async
    def _db_toggle_block(self, table_id: str):
        try:
            table_uuid = uuid.UUID(table_id)
        except ValueError:
            return
        with transaction.atomic():
            table = (
                RestophoneTable.objects.select_for_update()
                .filter(pk=table_uuid, venue_id=self.venue_id)
                .first()
            )
            if table is None:
                return
            table.is_blocked = not table.is_blocked
            table.save(update_fields=["is_blocked"])

    @database_sync_to_async
    def _db_resolve_alert(self, alert_id: str):
        try:
            alert_uuid = uuid.UUID(alert_id)
        except ValueError:
            return
        RestophoneAlert.objects.filter(pk=alert_uuid, venue_id=self.venue_id).update(
            resolved=True
        )

    @database_sync_to_async
    def _db_table_in_venue(self, table_id: str) -> bool:
        try:
            table_uuid = uuid.UUID(table_id)
        except ValueError:
            return False
        return RestophoneTable.objects.filter(
            pk=table_uuid, venue_id=self.venue_id, is_active=True
        ).exists()

    @database_sync_to_async
    def _db_both_snapshots(self):
        return (
            serialize_venue_snapshot(self.venue_id, include_host_details=False),
            serialize_venue_snapshot(self.venue_id, include_host_details=True),
        )

    @database_sync_to_async
    def _db_host_snapshot(self):
        return serialize_venue_snapshot(self.venue_id, include_host_details=True)
