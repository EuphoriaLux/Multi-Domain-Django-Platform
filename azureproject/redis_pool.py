"""Connection pool for the Django cache that stops waiting on an unreachable Redis.

The cache runs with ``IGNORE_EXCEPTIONS``, so a Redis outage is meant to turn
into cache misses. On 14 December 2026 it did not: the Basic-tier cache was
unreachable for 27 minutes, every cache call waited for redis-py's connect
timeout (5 s by default) before giving up, and a page makes dozens of cache
calls, so pages took 40 seconds to 3 minutes.

After a connection to Redis fails, this pool refuses new connections at once
for ``BREAK_SECONDS``. During that window every cache call misses in
microseconds instead of timing out one by one, and the first call after it
tries Redis again. The window is per process, like the pool itself.

Only a failure to *establish* a connection opens the breaker. An idle pooled
connection that Azure closed is reconnected by redis-py inside
``ensure_connection`` and counts only if that reconnect fails as well, and a
command that stalls on an open connection is bounded by ``SOCKET_TIMEOUT``.
Writes skipped while the breaker is open are writes that would have failed
anyway, apart from the moment Redis comes back, which is why the window is
short.
"""

import logging
import threading
import time

from redis.connection import ConnectionPool
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

logger = logging.getLogger(__name__)

BREAK_SECONDS = 30


class RedisSkipped(RedisConnectionError):
    """Raised without touching the network while the breaker is open.

    A ``ConnectionError`` subclass, so django-redis turns it into the same
    ``ConnectionInterrupted`` that ``IGNORE_EXCEPTIONS`` already swallows.
    """


class CircuitBreakerConnectionPool(ConnectionPool):
    break_seconds = BREAK_SECONDS

    def reset(self):
        # ConnectionPool.__init__ calls reset(), and _checkpid() calls it again
        # in a forked worker, so a child never inherits an open breaker or a
        # lock held at fork time.
        super().reset()
        self._skip_until = 0.0
        self._breaker_lock = threading.Lock()

    def breaker_open(self):
        return time.monotonic() < self._skip_until

    def get_connection(self, *args, **kwargs):
        if self.breaker_open():
            raise RedisSkipped("Redis skipped for a moment after a failed connection")
        try:
            return super().get_connection(*args, **kwargs)
        except (RedisConnectionError, RedisTimeoutError, OSError) as exc:
            self._open_breaker(exc)
            raise

    def _open_breaker(self, exc):
        with self._breaker_lock:
            now = time.monotonic()
            already_open = now < self._skip_until
            self._skip_until = now + self.break_seconds
        if not already_open:
            # Exception class only: its message can carry the host name.
            logger.warning(
                "Redis cache unreachable (%s): skipping it for %s s",
                type(exc).__name__,
                self.break_seconds,
            )
