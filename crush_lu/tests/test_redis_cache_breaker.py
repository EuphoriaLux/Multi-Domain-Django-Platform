"""The cache must fail fast when Redis is unreachable.

On 14 December 2026 the Basic-tier Redis was unreachable for 27 minutes. The
cache runs with IGNORE_EXCEPTIONS, yet every cache call waited redis-py's 5 s
connect timeout before giving up, so pages took 40 seconds to 3 minutes.
CircuitBreakerConnectionPool skips Redis for a short window after a failed
connection; these tests pin that and the production wiring.
"""

import json
import logging
import os
import subprocess
import sys
import textwrap
from unittest import mock

import pytest
from django_redis.cache import RedisCache
from django_redis.pool import ConnectionFactory
from redis.connection import ConnectionPool
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from azureproject import redis_pool
from azureproject.redis_pool import CircuitBreakerConnectionPool, RedisSkipped
from azureproject.settings import (
    REDIS_CACHE_SOCKET_CONNECT_TIMEOUT,
    REDIS_CACHE_SOCKET_TIMEOUT,
    redis_cache_options,
)

# Port 1 on loopback refuses locally. Windows may retry for about two seconds
# before reporting WSAECONNREFUSED, so the test must allow that refusal to arrive.
UNREACHABLE = "redis://127.0.0.1:1/{db}"


def _connect_timeout():
    return RedisTimeoutError("Timeout connecting to server")


@pytest.fixture
def pool():
    return CircuitBreakerConnectionPool.from_url(
        UNREACHABLE.format(db=0),
        socket_connect_timeout=4 if sys.platform == "win32" else 1,
    )


@pytest.fixture
def clock():
    """Drive the breaker's clock by hand."""
    now = {"t": 1000.0}
    with mock.patch.object(redis_pool.time, "monotonic", lambda: now["t"]):
        yield now


class TestCircuitBreakerConnectionPool:
    def test_a_failed_connection_makes_the_next_calls_skip_redis(self, pool, caplog):
        with mock.patch.object(
            ConnectionPool, "ensure_connection", side_effect=_connect_timeout()
        ) as connect, caplog.at_level(logging.WARNING, logger=redis_pool.__name__):
            with pytest.raises(RedisTimeoutError):
                pool.get_connection()
            for _ in range(5):
                with pytest.raises(RedisSkipped):
                    pool.get_connection()

        assert connect.call_count == 1
        assert pool.breaker_open()
        warnings = [r for r in caplog.records if r.name == redis_pool.__name__]
        assert len(warnings) == 1
        assert "Redis cache unreachable (TimeoutError)" in warnings[0].getMessage()
        # The class name only: redis-py's messages can carry the host name.
        assert "127.0.0.1" not in warnings[0].getMessage()

    def test_redis_is_tried_again_once_the_window_has_passed(self, pool, clock):
        with mock.patch.object(
            ConnectionPool, "ensure_connection", side_effect=_connect_timeout()
        ) as connect:
            with pytest.raises(RedisTimeoutError):
                pool.get_connection()

            clock["t"] += CircuitBreakerConnectionPool.break_seconds - 1
            with pytest.raises(RedisSkipped):
                pool.get_connection()
            assert connect.call_count == 1

            clock["t"] += 2
            with pytest.raises(RedisTimeoutError):
                pool.get_connection()
            assert connect.call_count == 2

        # The new failure starts a new window.
        assert pool.breaker_open()

    def test_redis_back_closes_the_breaker(self, pool, clock):
        with mock.patch.object(
            ConnectionPool, "ensure_connection", side_effect=_connect_timeout()
        ):
            with pytest.raises(RedisTimeoutError):
                pool.get_connection()

        clock["t"] += CircuitBreakerConnectionPool.break_seconds + 1
        with mock.patch.object(ConnectionPool, "ensure_connection", return_value=None):
            connection = pool.get_connection()
            pool.release(connection)
            assert pool.get_connection() is connection

        assert not pool.breaker_open()

    def test_a_working_connection_never_opens_the_breaker(self, pool):
        with mock.patch.object(ConnectionPool, "ensure_connection", return_value=None):
            connection = pool.get_connection()
        assert not pool.breaker_open()
        pool.release(connection)

    def test_a_real_refused_connection_opens_the_breaker(self, pool):
        """redis-py's own exception for a refused port is one the pool catches."""
        with pytest.raises(RedisConnectionError) as first:
            pool.get_connection()
        assert not isinstance(first.value, RedisSkipped)
        assert pool.breaker_open()
        with pytest.raises(RedisSkipped):
            pool.get_connection()

    def test_a_forked_worker_starts_with_the_breaker_closed(self, pool):
        with mock.patch.object(
            ConnectionPool, "ensure_connection", side_effect=_connect_timeout()
        ):
            with pytest.raises(RedisTimeoutError):
                pool.get_connection()
        assert pool.breaker_open()

        # _checkpid() calls reset() in a child process.
        pool.reset()
        assert not pool.breaker_open()


class TestDjangoCacheWithTheBreaker:
    """The cache API, through django-redis, with the options production uses."""

    @pytest.fixture
    def cache(self):
        location = UNREACHABLE.format(db=7)
        cache = RedisCache(
            location,
            {"OPTIONS": redis_cache_options(), "KEY_PREFIX": "breaker-test"},
        )
        yield cache
        # django-redis keeps its pools in a process-wide dict keyed by URL.
        ConnectionFactory._pools.pop(location, None)

    def test_options_wire_in_the_breaker_and_short_timeouts(self):
        options = redis_cache_options(CONNECTION_POOL_KWARGS={"max_connections": 50})
        assert options["CONNECTION_POOL_CLASS"] == (
            "azureproject.redis_pool.CircuitBreakerConnectionPool"
        )
        assert options["SOCKET_CONNECT_TIMEOUT"] == REDIS_CACHE_SOCKET_CONNECT_TIMEOUT
        assert options["SOCKET_TIMEOUT"] == REDIS_CACHE_SOCKET_TIMEOUT
        assert 0 < REDIS_CACHE_SOCKET_CONNECT_TIMEOUT < 5
        assert 0 < REDIS_CACHE_SOCKET_TIMEOUT < 5
        assert options["IGNORE_EXCEPTIONS"] is True
        assert options["CONNECTION_POOL_KWARGS"] == {"max_connections": 50}

    def test_cache_calls_miss_quietly_and_stop_trying_redis(self, cache):
        with mock.patch.object(
            ConnectionPool, "ensure_connection", side_effect=_connect_timeout()
        ) as connect:
            assert cache.get("member", "fallback") == "fallback"
            cache.set("member", "value")
            assert cache.add("lock", 1) in (False, None)
            assert cache.get_many(["a", "b"]) == {}
            cache.delete("member")

        assert connect.call_count == 1

    def test_the_cache_pool_is_the_breaker_pool(self, cache):
        pool = cache.client.get_client(write=True).connection_pool
        assert isinstance(pool, CircuitBreakerConnectionPool)
        kwargs = pool.connection_kwargs
        assert kwargs["socket_connect_timeout"] == REDIS_CACHE_SOCKET_CONNECT_TIMEOUT
        assert kwargs["socket_timeout"] == REDIS_CACHE_SOCKET_TIMEOUT


_DUMP_CACHE_OPTIONS = textwrap.dedent("""
    import importlib, json, sys
    settings = importlib.import_module("azureproject.production")
    sys.stdout.write("@@OPTIONS@@" + json.dumps(settings.CACHES["default"]["OPTIONS"]))
    """)

# production.py refuses to import without these; nothing connects to them.
_FAKE_ENV = {
    "SECRET_KEY": "redis-cache-breaker-test",
    "WEBSITE_HOSTNAME": "redis-cache-breaker.test",
    "POSTGRESQLCONNSTR_pythonappConnection": (
        "dbname=test host=localhost user=test password=test"
    ),
}


def test_production_cache_fails_fast():
    """production.py replaces CACHES wholesale, so check what it really builds.

    Imported in a subprocess like test_production_middleware_order: importing
    a second settings module in-process would configure Azure Monitor and
    logging for every test that follows.
    """
    result = subprocess.run(
        [sys.executable, "-c", _DUMP_CACHE_OPTIONS],
        env={**os.environ, **_FAKE_ENV},
        capture_output=True,
        text=True,
        timeout=120,
    )
    if "@@OPTIONS@@" not in result.stdout:
        pytest.fail(
            "could not import azureproject.production\n"
            f"exit={result.returncode}\nstdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )
    options = json.loads(result.stdout.split("@@OPTIONS@@", 1)[1])

    assert options["CONNECTION_POOL_CLASS"] == (
        "azureproject.redis_pool.CircuitBreakerConnectionPool"
    )
    assert options["SOCKET_CONNECT_TIMEOUT"] == REDIS_CACHE_SOCKET_CONNECT_TIMEOUT
    assert options["SOCKET_TIMEOUT"] == REDIS_CACHE_SOCKET_TIMEOUT
    assert options["IGNORE_EXCEPTIONS"] is True
    assert options["CONNECTION_POOL_KWARGS"] == {"max_connections": 50}
    assert options["CLIENT_CLASS"] == "django_redis.client.DefaultClient"
