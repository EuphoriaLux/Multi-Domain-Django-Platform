"""Committed changes wake the group. Private game data stays on HTTP."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import async_to_sync

from crush_lu import views_crush_cache
from crush_lu.consumers import CacheHuntConsumer
from crush_lu.services import cache_rotations as rotations
from crush_lu.tests.test_cache_rotations import (
    live,  # noqa: F401
    members,
    position,
    url,
    walk,  # noqa: F401
)

pytestmark = pytest.mark.django_db


def test_arrivals_broadcast_one_committed_clock_and_only_once(
    live, client, monkeypatch, django_capture_on_commit_callbacks  # noqa: F811
):
    send = Mock()
    monkeypatch.setattr(views_crush_cache, "_broadcast_cache", send)
    first = live.ordered_stations().first()
    players = members(live)
    for index in (0, 4):
        client.force_login(players[index].registration.user)
        with django_capture_on_commit_callbacks(execute=True):
            assert position(client, live, first).json()["arrived"]
            # Even a repeated callback from another tab never restarts the clock.
            assert position(client, live, first).json()["arrived"]
            assert not any(c.args[1] == "cache.rotation" for c in send.call_args_list)
        events = [c.args for c in send.call_args_list if c.args[1] == "cache.rotation"]
        deadlines = rotations.notification_deadlines(live)
        assert events == [
            (live.pk, "cache.rotation", {"reason": "arrival", "deadlines": deadlines})
        ]
        if index == 0:
            assert not deadlines
        send.reset_mock()
    start = max(first.attempts.values_list("arrived_at", flat=True))
    assert deadlines == [start.timestamp() + n for n in (300, 360, 660)]
    monkeypatch.setattr(rotations, "now", lambda: start + timedelta(seconds=302))
    assert rotations.notification_deadlines(live) == deadlines[1:]
    monkeypatch.setattr(rotations, "now", lambda: start + timedelta(seconds=661))
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(url(live, "rotation_sync")).json()["station"] == 2
        assert client.post(url(live, "rotation_sync")).json()["station"] == 2
        send.assert_not_called()
    events = [c.args for c in send.call_args_list if c.args[1] == "cache.rotation"]
    assert events == [(live.pk, "cache.rotation", {"reason": "market"})]
    assert not rotations.notification_deadlines(live)


def test_failed_broadcast_does_not_break_http(
    live, client, monkeypatch, django_capture_on_commit_callbacks  # noqa: F811
):
    monkeypatch.setattr(
        views_crush_cache, "get_channel_layer", Mock(side_effect=ConnectionError)
    )
    first = live.ordered_stations().first()
    players = members(live)
    for index in (0, 4):
        client.force_login(players[index].registration.user)
        with django_capture_on_commit_callbacks(execute=True):
            assert position(client, live, first).json()["arrived"]
    result = client.post(url(live, "rotation_sync")).json()
    assert result["phase"] == "round" and result["partner"]["seat"] == "F"


def test_clock_is_private_and_cancelled_when_finished_or_disconnected():
    async def exercise():
        consumer = CacheHuntConsumer()
        consumer.send_json = AsyncMock()
        event = {
            "data": {"reason": "arrival", "deadlines": [1, 2**32], "partner": "ignored"}
        }
        await consumer.cache_rotation(event)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert [c.args[0] for c in consumer.send_json.await_args_list] == [
            {"type": "rotation", "data": {"reason": reason}}
            for reason in ("arrival", "boundary")
        ]
        first = consumer._clock_task
        await consumer.cache_status({"data": {"status": "finished"}})
        await asyncio.sleep(0)
        assert first.cancelled()
        await consumer.cache_rotation(event)
        second = consumer._clock_task
        await consumer.disconnect(1000)
        await asyncio.sleep(0)
        assert second.cancelled()
        assert consumer._clock_task is None

    async_to_sync(exercise)()
