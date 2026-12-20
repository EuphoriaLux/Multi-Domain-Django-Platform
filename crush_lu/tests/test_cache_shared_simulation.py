"""Exercise the shared rehearsal over the application's routed ASGI socket."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from channels.routing import URLRouter
from django.contrib.auth.models import AnonymousUser

from crush_lu.routing import websocket_urlpatterns
from crush_lu.tests.test_cache_rehearsal import _make_coach, _make_user

pytestmark = pytest.mark.django_db

ROUND = {
    "ids": "ABCDEFGH",
    "index": 0,
    "phase": "round",
    "seconds": 300,
    "playing": False,
    "arrived": [False, False],
    "solved": False,
}


@pytest.fixture
def coach(settings, monkeypatch):
    monkeypatch.setenv("DJANGO_ENV", "staging")
    settings.DEBUG = False
    settings.CRUSH_CACHE_ENABLED = True
    settings.IOS_NATIVE_CACHE_ENABLED = False
    settings.CHANNEL_LAYERS = {
        "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}
    }
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": f"shared-simulation-{uuid4().hex}",
        }
    }
    # Keep pytest-django's open transaction across Channels' sync/async hops.
    monkeypatch.setattr("channels.db.close_old_connections", lambda: None)
    return _make_coach("simulation-host")


@asynccontextmanager
async def _socket(user, *, ios=False):
    tab = ApplicationCommunicator(
        URLRouter(websocket_urlpatterns),
        {
            "type": "websocket",
            "path": "/ws/cache/simulation/",
            "user": user,
            "session": {"crush_ios_app": ios},
            "headers": [],
            "query_string": b"",
        },
    )
    await tab.send_input({"type": "websocket.connect"})
    try:
        yield tab
    finally:
        await tab.send_input({"type": "websocket.disconnect", "code": 1000})
        await tab.wait()


async def _receive(tab, kind):
    frame = await tab.receive_output()
    assert frame["type"] == "websocket.send"
    message = json.loads(frame["text"])
    assert message["type"] == kind
    assert abs(message["server_ms"] - time.time() * 1000) < 10_000
    return message["state"]


@asynccontextmanager
async def _tab(user, *, expected=None):
    async with _socket(user) as tab:
        assert (await tab.receive_output())["type"] == "websocket.accept"
        assert await _receive(tab, "ready") == expected
        yield tab


async def _send(tab, state, kind="update"):
    await tab.send_input(
        {
            "type": "websocket.receive",
            "text": json.dumps({"type": kind, "state": state}),
        }
    )


def test_two_tabs_exchange_updates_and_resume_without_crossing_coaches(coach):
    other = _make_coach("other-simulation-host")

    async def run():
        async with (
            _tab(coach) as first,
            _tab(coach) as second,
            _tab(other) as unrelated,
        ):
            await _send(first, ROUND)
            shared = await _receive(second, "state")
            assert abs(shared["updated_ms"] - time.time() * 1000) < 10_000
            assert shared == {**ROUND, "updated_ms": shared["updated_ms"]}
            assert await first.receive_nothing()

            # A different tab can take over, including a change of attendance.
            next_round = {**ROUND, "ids": "ACDEFGH", "index": 1, "seconds": 218}
            await _send(second, next_round)
            latest = await _receive(first, "state")
            assert latest["updated_ms"] >= shared["updated_ms"]
            assert latest == {**next_round, "updated_ms": latest["updated_ms"]}
            assert await second.receive_nothing()
            assert await unrelated.receive_nothing()

        # All tabs closed. Only this coach should recover the most recent state.
        async with _tab(coach, expected=latest), _tab(other):
            pass

    async_to_sync(run)()


def test_simultaneous_team_arrivals_start_one_shared_round(coach):
    travel = {**ROUND, "phase": "travel", "seconds": 120}

    async def until_round(tab, previous_ms):
        # The first arrival may be relayed before the server merges the two.
        # The player who sent it doesn't need an echo of that unchanged state.
        state = await _receive(tab, "state")
        if state["phase"] == "travel":
            assert state["arrived"] in ([True, False], [False, True])
            assert state["updated_ms"] > previous_ms
            previous_ms = state["updated_ms"]
            state = await _receive(tab, "state")
        assert state == {**ROUND, "updated_ms": state["updated_ms"]}
        assert state["updated_ms"] > previous_ms
        return state

    async def run():
        async with (
            _tab(coach) as dashboard,
            _tab(coach) as sapin,
            _tab(coach) as etoile,
        ):
            await _send(dashboard, travel)
            reset, other = await asyncio.gather(
                _receive(sapin, "state"), _receive(etoile, "state")
            )
            assert reset == other == {**travel, "updated_ms": reset["updated_ms"]}

            # Both players act on the same reset before seeing the other arrival.
            await asyncio.gather(
                _send(sapin, {**travel, "arrived": [True, False]}),
                _send(etoile, {**travel, "arrived": [False, True]}),
            )
            latest, first, second = await asyncio.gather(
                until_round(dashboard, reset["updated_ms"]),
                until_round(sapin, reset["updated_ms"]),
                until_round(etoile, reset["updated_ms"]),
            )
            assert latest == first == second

        async with _tab(coach, expected=latest):
            pass

    async_to_sync(run)()


@pytest.mark.parametrize(
    "reason", ["anonymous", "member", "inactive_coach", "production", "disabled", "ios"]
)
def test_simulation_socket_enforces_coach_and_environment_gates(
    coach, settings, monkeypatch, reason
):
    user = coach
    if reason == "anonymous":
        user = AnonymousUser()
    elif reason == "member":
        user = _make_user("simulation-member")
    elif reason == "inactive_coach":
        coach.crushcoach.is_active = False
        coach.crushcoach.save(update_fields=["is_active"])
    elif reason == "production":
        monkeypatch.setenv("DJANGO_ENV", "production")
    elif reason == "disabled":
        settings.CRUSH_CACHE_ENABLED = False

    async def run():
        async with _socket(user, ios=reason == "ios") as tab:
            assert (await tab.receive_output())["type"] == "websocket.close"

    async_to_sync(run)()


@pytest.mark.parametrize(
    "kind,changes",
    [
        ("state", {}),
        ("update", {"ids": "ABCDE"}),
        ("update", {"ids": "ABCDEFGA"}),
        ("update", {"ids": "ABCDEF", "index": 5}),
        ("update", {"phase": "finished"}),
    ],
)
def test_invalid_updates_are_neither_shared_nor_saved(coach, kind, changes):
    async def run():
        async with _tab(coach) as observer:
            async with _tab(coach) as sender:
                await _send(sender, {**ROUND, **changes}, kind)
            assert await observer.receive_nothing()
        async with _tab(coach):
            pass

    async_to_sync(run)()
