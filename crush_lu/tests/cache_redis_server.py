"""Opt-in local ASGI server for end-to-end Crush Cache tests with real Redis."""

import asyncio
import os
import socket
import time
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest


@pytest.fixture
def redis_server(request, settings):
    """Serve the pytest database over HTTP and WebSockets on one loopback port."""
    port = os.environ.get("CRUSH_CACHE_TEST_REDIS_PORT")
    if not port:
        pytest.skip("Set CRUSH_CACHE_TEST_REDIS_PORT to a local test Redis port")
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        pytest.fail("CRUSH_CACHE_TEST_REDIS_PORT must be a port number from 1 to 65535")
    if settings.DATABASES["default"]["ENGINE"] != "django.db.backends.sqlite3":
        pytest.fail("The local Crush Cache server requires the SQLite test database")
    request.getfixturevalue("transactional_db")

    import uvicorn
    from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler
    from redis import Redis

    from azureproject.settings import channel_layer_hosts

    host = "127.0.0.1"
    prefix = f"cache-test-{uuid4().hex}"
    redis_url = f"redis://{host}:{int(port)}/0"
    # Never point the regular Django cache or browser sessions at the broker.
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": prefix,
        }
    }
    settings.CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": channel_layer_hosts(redis_url), "prefix": prefix},
        }
    }
    from azureproject.asgi import application

    http_lock = asyncio.Lock()

    async def app(scope, receive, send):
        # Serialize HTTP writers on SQLite. WebSockets must stay independent
        # while HTTP requests publish updates to their Redis groups.
        if scope["type"] == "http":
            async with http_lock:
                return await application(scope, receive, send)
        return await application(scope, receive, send)

    with Redis.from_url(
        redis_url, socket_connect_timeout=2, socket_timeout=3
    ) as broker, socket.socket() as sock:
        broker.ping()
        sock.bind((host, 0))
        url = f"http://{host}:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                ASGIStaticFilesHandler(app),
                host=host,
                workers=1,
                lifespan="off",
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=5,
            )
        )
        errors = []

        def run():
            try:
                # channels-redis registers its own loop.close hook. Let each
                # event loop close its own pool after pending tasks drain.
                asyncio.run(server.serve(sockets=[sock]))
            except BaseException as exc:
                errors.append(exc)

        thread = Thread(target=run, name="crush-cache-asgi", daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while (
                not server.started and thread.is_alive() and time.monotonic() < deadline
            ):
                thread.join(0.02)
            if not server.started:
                pytest.fail("The local ASGI server did not start")
            yield SimpleNamespace(url=url, redis_url=redis_url, prefix=prefix)
        finally:
            server.should_exit = True
            thread.join(12)
            if thread.is_alive():
                pytest.fail("The local ASGI server did not stop")
            # Only remove keys owned by this test, even on a shared dev broker.
            for key in broker.scan_iter(match=prefix + "*"):
                broker.delete(key)
            if errors:
                raise RuntimeError("The local ASGI server failed") from errors[0]
