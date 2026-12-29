"""PostgreSQL connection settings for production: a shared pool per process.

Under ASGI every request runs in its own thread, so Django cannot keep a
connection open from one request to the next (``CONN_MAX_AGE`` has to stay 0)
and each page paid for a new TLS connection and login before its first query:
70 to 100 ms on production in December 2026. psycopg 3 lets Django take an
already open connection from a pool and hand it back when the request ends.

Sizing. The pool is per process and production runs four Gunicorn workers, so
the ceiling is four times ``DB_POOL_MAX_SIZE``, plus the staging slot, which
uses the same server. A request that finds every connection of its worker busy
waits up to ``POOL_TIMEOUT`` seconds for one.

``DB_POOL_MAX_SIZE=0`` as an app setting turns the pool off and restores one
connection per request, without a deploy.

Code that touches the ORM outside a request (a ``threading.Thread``) must call
``connections.close_all()`` when it is done. Without a pool a forgotten
connection died with its thread; with one it stays checked out for good.

The event loop's own helper threads are covered by ``HelperThreadExecutor``.
Django builds every 404, 403 and 500 page there, and those pages ask the
database.
"""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor

DEFAULT_MAX_SIZE = 10
# Kept open while idle, so two parallel requests per worker never wait.
MIN_SIZE = 2
# Seconds a request waits for a free connection, or for the database to come
# back, before it fails.
POOL_TIMEOUT = 10
# Seconds the pool retries in the background before giving up a slot. The
# retries back off exponentially, so the psycopg default of five minutes could
# leave the site down for minutes after the database is back; after a give-up
# the next request simply opens a connection again.
RECONNECT_TIMEOUT = 10


def pool_max_size():
    raw = os.getenv("DB_POOL_MAX_SIZE", "")
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_MAX_SIZE


def database_options():
    """``DATABASES["default"]["OPTIONS"]`` for production."""
    options = {
        "connect_timeout": 5,
        # An idle connection that the network dropped without a word would
        # otherwise hang the health check on checkout until TCP gives up,
        # which takes about 15 minutes.
        "keepalives_idle": 60,
        "keepalives_interval": 10,
        "keepalives_count": 3,
        "tcp_user_timeout": 10_000,  # milliseconds
    }
    max_size = pool_max_size()
    if max_size:
        options["pool"] = {
            "min_size": min(MIN_SIZE, max_size),
            "max_size": max_size,
            "timeout": POOL_TIMEOUT,
            "reconnect_timeout": RECONNECT_TIMEOUT,
        }
    return options


class HelperThreadExecutor(ThreadPoolExecutor):
    """The event loop's helper threads, handing back their connection.

    ``sync_to_async(..., thread_sensitive=False)`` runs here, and Django uses
    it to turn an exception into an error page. ``request_finished`` fires in
    the request's own thread, so it never sees a connection taken here: a
    handful of missing pages emptied a worker's pool for good.
    """

    def submit(self, fn, /, *args, **kwargs):
        from django.db import close_old_connections

        def run():
            try:
                return fn(*args, **kwargs)
            finally:
                close_old_connections()

        return super().submit(run)


def install_helper_threads():
    """Use ``HelperThreadExecutor`` in the running event loop."""
    asyncio.get_running_loop().set_default_executor(
        HelperThreadExecutor(thread_name_prefix="helper")
    )
