"""Private coach rehearsal sync. No live hunt, participant data or event writes."""

import asyncio
import json
import logging
import time
from collections import deque
from threading import Lock

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from django.core.cache import cache

from crush_lu.consumers import BaseCrushWebsocketConsumer
from crush_lu.ios_app_utils import ios_cache_suppressed_scope
from crush_lu.models import CrushCoach
from crush_lu.services import cache_access, cache_rehearsal, cache_rotations

logger = logging.getLogger(__name__)

STATE_TTL_SECONDS = 30 * 60
MAX_UPDATES_PER_SECOND = 12
MAX_MESSAGE_CHARS = 1024
_local_lock = Lock()
_STATE_FIELDS = {"ids", "index", "phase", "seconds", "playing", "arrived", "solved"}
_SECONDS = {
    "round": cache_rotations.ROUND_SECONDS,
    "travel": 120,
    "change": cache_rotations.CHANGE_SECONDS,
    "finale": 0,
}


def _now_ms():
    return time.time_ns() // 1_000_000


def _valid_state(state, *, stamped=False):
    """Only allow fictional player IDs and controls understood by the simulator."""
    if not isinstance(state, dict):
        return False
    if stamped:
        if (
            state.keys() != _STATE_FIELDS | {"updated_ms"}
            or type(state["updated_ms"]) is not int
        ):
            return False
    elif state.keys() != _STATE_FIELDS:
        return False

    ids, index, phase = state["ids"], state["index"], state["phase"]
    seconds, arrived = state["seconds"], state["arrived"]
    if (
        not isinstance(ids, str)
        or len(ids) not in (6, 7, 8)
        or ids != "".join(key for key in cache_rotations.SEATS if key in ids)
        or type(index) is not int
        or not isinstance(phase, str)
        or phase not in _SECONDS
        or type(seconds) not in (int, float)
        or not 0 <= seconds <= _SECONDS[phase]
        or type(state["playing"]) is not bool
        or type(state["solved"]) is not bool
        or not isinstance(arrived, list)
        or len(arrived) != 2
        or not all(type(flag) is bool for flag in arrived)
    ):
        return False

    markets = (
        cache_rotations.SIX_BY_MARKET if len(ids) == 6 else cache_rotations.BY_MARKET
    )
    number = index + 1
    if not 1 <= number <= markets[-1][-1]:
        return False
    if phase == "finale":
        return number == markets[-1][-1] and not state["playing"]
    if state["solved"]:
        return False
    if phase == "travel":
        return any(number == rounds[0] for rounds in markets)
    if phase == "change":
        return any(number in rounds[1:] for rounds in markets)
    return True


@sync_to_async(thread_sensitive=False)
def _store_state(key, update):
    """Serialize a coach's actions across workers, including simultaneous arrivals."""
    # Staging uses django-redis. Local development may use a process-local cache.
    lock = (
        cache.lock(f"{key}:lock", timeout=5, blocking_timeout=1, sleep=0.02)
        if hasattr(cache, "lock")
        else _local_lock
    )
    with lock:
        previous = cache.get(key)
        if not _valid_state(previous, stamped=True):
            previous = None
        stamp = max(_now_ms(), previous["updated_ms"] + 1 if previous else 0)
        state = {**update, "updated_ms": stamp}
        corrected = False
        if (
            previous
            and state["phase"] == "travel"
            and sum(state["arrived"]) == 1
            and previous["ids"] == state["ids"]
            and previous["index"] == state["index"]
        ):
            if previous["phase"] == "round":
                # Another player already completed this leg. An explicit
                # restart is distinct because it sends zero arrivals.
                return previous, True
            if previous["phase"] == "travel" and all(
                a or b for a, b in zip(previous["arrived"], state["arrived"])
            ):
                state.update(
                    phase="round",
                    seconds=cache_rotations.ROUND_SECONDS,
                    arrived=[False, False],
                )
                corrected = True
        cache.set(key, state, timeout=STATE_TTL_SECONDS)
        return state, corrected


class CacheSimulationConsumer(BaseCrushWebsocketConsumer):
    @database_sync_to_async
    def _allowed(self):
        user = self.scope.get("user")
        return (
            user is not None
            and user.is_authenticated
            and not cache_access.production_scope()
            and cache_access.enabled()
            and cache_rehearsal.cache_rehearsal_enabled()
            and not ios_cache_suppressed_scope(self.scope)
            and CrushCoach.objects.filter(
                user=user, user__is_active=True, is_active=True
            ).exists()
        )

    async def _authorize(self):
        try:
            if await self._allowed():
                return True
        except Exception as exc:
            logger.warning("Simulation authorization failed: %s", type(exc).__name__)
        await self.close(code=4403)
        return False

    async def connect(self):
        if not await self._authorize():
            return
        user_id = self.scope["user"].pk
        self.simulation_group = f"cache_simulation.coach.{user_id}"
        self.cache_key = f"crush-cache:simulation:v1:coach:{user_id}"
        self.recent_updates = deque()
        if not await self._safe_group_add(self.simulation_group):
            await self.close(code=1011)
            return
        try:
            state = await asyncio.wait_for(
                cache.aget(self.cache_key), self.GROUP_OP_TIMEOUT_SECONDS
            )
        except Exception as exc:
            logger.warning("Simulation resume failed: %s", type(exc).__name__)
            await self.close(code=1011)
            return
        if not _valid_state(state, stamped=True):
            state = None
        self.last_update = state["updated_ms"] if state else 0
        await self.accept()
        await self.send_json(
            {
                "type": "ready",
                "state": state,
                "server_ms": _now_ms(),
            }
        )

    async def disconnect(self, close_code):
        await self._safe_group_discard(getattr(self, "simulation_group", None))

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if not text_data or len(text_data) > MAX_MESSAGE_CHARS:
            return
        try:
            content = json.loads(text_data)
        except (ValueError, RecursionError):
            return
        await self.receive_json(content)

    async def receive_json(self, content, **kwargs):
        if (
            not isinstance(content, dict)
            or content.keys() != {"type", "state"}
            or content["type"] != "update"
            or not _valid_state(content["state"])
        ):
            return
        # A sliding window bounds authorization reads and fan-out per socket.
        now = time.monotonic()
        while self.recent_updates and self.recent_updates[0] <= now - 1:
            self.recent_updates.popleft()
        if len(self.recent_updates) >= MAX_UPDATES_PER_SECOND:
            return
        self.recent_updates.append(now)
        if not await self._authorize():
            return
        try:
            async with asyncio.timeout(self.GROUP_OP_TIMEOUT_SECONDS):
                state, corrected = await _store_state(self.cache_key, content["state"])
                self.last_update = state["updated_ms"]
                await self.channel_layer.group_send(
                    self.simulation_group,
                    {
                        "type": "simulation.state",
                        "sender": self.channel_name,
                        "state": state,
                    },
                )
                if corrected:
                    await self._send_state(state)
        except Exception as exc:
            logger.warning("Simulation update failed: %s", type(exc).__name__)
            await self.close(code=1011)

    async def _send_state(self, state):
        await self.send_json({"type": "state", "state": state, "server_ms": _now_ms()})

    async def simulation_state(self, event):
        if event.get("sender") == self.channel_name:
            return
        state = event.get("state")
        # Redis can deliver two workers' broadcasts in either order. Never let
        # a late single arrival replace a round that has already started.
        if (
            _valid_state(state, stamped=True)
            and state["updated_ms"] > self.last_update
            and await self._authorize()
        ):
            self.last_update = state["updated_ms"]
            await self._send_state(state)
