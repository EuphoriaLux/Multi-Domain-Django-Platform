"""Production's shared PostgreSQL connections (azureproject/db_pool.py).

The settings are checked everywhere; how the pool behaves needs a real server
and runs in the CI "PostgreSQL race tests" job.
"""

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import threading
from unittest import mock

import pytest
from django.core.management import call_command
from django.db import connection, connections

from azureproject.db_pool import (
    DEFAULT_MAX_SIZE,
    HelperThreadExecutor,
    database_options,
)

_DUMP_SETTINGS = textwrap.dedent("""
    import importlib, json, logging, logging.config, sys
    settings = importlib.import_module("azureproject.production")
    logging.config.dictConfig(settings.LOGGING)
    sys.stdout.write("@@SETTINGS@@" + json.dumps({
        "databases": settings.DATABASES,
        "pool_log_level": logging.getLogger("psycopg.pool").getEffectiveLevel(),
    }))
    """)

# production.py refuses to import without these; nothing connects to them.
_FAKE_ENV = {
    "SECRET_KEY": "db-pool-test",
    "WEBSITE_HOSTNAME": "db-pool.test",
    "POSTGRESQLCONNSTR_pythonappConnection": (
        "dbname=test host=localhost user=test password=test"
    ),
    "ANALYTICS_DB_USER": "crush_analytics_ro",
    "ANALYTICS_DB_PASSWORD": "test",
}


@pytest.fixture(scope="module")
def production():
    """What production.py really builds, read in a subprocess: importing a
    second settings module here would reconfigure logging for later tests."""
    env = {**os.environ, **_FAKE_ENV}
    env.pop("DB_POOL_MAX_SIZE", None)
    result = subprocess.run(
        [sys.executable, "-c", _DUMP_SETTINGS],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if "@@SETTINGS@@" not in result.stdout:
        pytest.fail(
            "could not import azureproject.production\n"
            f"exit={result.returncode}\nstderr:\n{result.stderr}"
        )
    return json.loads(result.stdout.split("@@SETTINGS@@", 1)[1])


class TestSettings:
    def test_production_shares_connections(self, production):
        default = production["databases"]["default"]
        assert default["OPTIONS"]["pool"]["max_size"] == DEFAULT_MAX_SIZE
        # Django refuses a pool together with persistent connections.
        assert default["CONN_MAX_AGE"] == 0
        assert default["CONN_HEALTH_CHECKS"] is True

    def test_the_analytics_login_stays_outside_the_pool(self, production):
        assert "pool" not in production["databases"]["analytics"]["OPTIONS"]

    def test_the_pool_does_not_log_every_request(self, production):
        assert production["pool_log_level"] >= 30

    def test_zero_turns_the_pool_off(self, monkeypatch):
        monkeypatch.setenv("DB_POOL_MAX_SIZE", "0")
        options = database_options()
        assert "pool" not in options
        assert options["connect_timeout"]

    @pytest.mark.parametrize(
        "raw, expected",
        [("", (2, 10)), ("ten", (2, 10)), ("1", (1, 1)), ("25", (2, 25))],
    )
    def test_size_from_the_app_setting(self, monkeypatch, raw, expected):
        monkeypatch.setenv("DB_POOL_MAX_SIZE", raw)
        pool = database_options()["pool"]
        assert (pool["min_size"], pool["max_size"]) == expected


def test_database_queries_reach_app_insights():
    """configure_azure_monitor() skips psycopg 3, so it is added by hand."""
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

    from azureproject.telemetry_config import instrument_database

    instrumentor = PsycopgInstrumentor()
    assert not instrumentor.is_instrumented_by_opentelemetry
    instrument_database()
    try:
        assert instrumentor.is_instrumented_by_opentelemetry
    finally:
        instrumentor.uninstrument()


class TestHelperThreads:
    """Django builds error pages in the event loop's helper threads."""

    @pytest.mark.parametrize("fails", [False, True])
    def test_a_job_ends_by_handing_back_its_connection(self, fails):
        closed_in = []

        def job():
            if fails:
                raise ValueError("job failed")
            return threading.get_ident()

        with (
            mock.patch(
                "django.db.close_old_connections",
                side_effect=lambda: closed_in.append(threading.get_ident()),
            ),
            HelperThreadExecutor(max_workers=1) as executor,
        ):
            future = executor.submit(job)
            if fails:
                with pytest.raises(ValueError):
                    future.result()
            else:
                assert closed_in == [future.result()]
        assert len(closed_in) == 1
        assert closed_in[0] != threading.get_ident()

    def test_the_server_uses_them_from_its_start(self):
        from azureproject.asgi import application

        async def start():
            messages = iter([{"type": "lifespan.startup"}])
            sent = []

            async def receive():
                return next(messages, {"type": "lifespan.shutdown"})

            async def send(message):
                sent.append(message["type"])

            await application({"type": "lifespan"}, receive, send)
            thread = await asyncio.to_thread(threading.current_thread)
            return sent, thread.name

        sent, thread_name = asyncio.run(start())
        assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
        assert thread_name.startswith("helper")


@pytest.fixture
def new_wrapper(db):
    """Build the per-thread connection object Django builds for each request,
    with production's options, against the test database."""
    from django.db.backends.postgresql.base import DatabaseWrapper

    alias = "pool_under_test"

    def build():
        return DatabaseWrapper(
            {
                **connection.settings_dict,
                "CONN_MAX_AGE": 0,
                "CONN_HEALTH_CHECKS": True,
                "OPTIONS": database_options(),
            },
            alias,
        )

    build().pool.open(wait=True)
    yield build
    build().close_pool()


def _request(wrapper):
    """One query, then what Django does when a request ends."""
    with wrapper.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        pid = cursor.fetchone()[0]
    wrapper.close_if_unusable_or_obsolete()
    return pid


@pytest.mark.postgres
@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="the pool needs PostgreSQL"
)
class TestPoolOnPostgres:
    def test_requests_in_new_threads_reuse_open_connections(self, new_wrapper):
        pids = []
        for _ in range(6):
            thread = threading.Thread(
                target=lambda: pids.append(_request(new_wrapper()))
            )
            thread.start()
            thread.join()

        stats = new_wrapper().pool.get_stats()
        assert len(pids) == 6
        assert len(set(pids)) <= stats["pool_min"]
        assert stats["connections_num"] == stats["pool_min"]
        assert stats["pool_available"] == stats["pool_size"]

    def test_a_connection_the_server_dropped_is_replaced(self, new_wrapper):
        pool = new_wrapper().pool
        dropped = {_request(new_wrapper()), _request(new_wrapper())}
        with connection.cursor() as cursor:
            for pid in dropped:
                cursor.execute("SELECT pg_terminate_backend(%s)", [pid])

        assert _request(new_wrapper()) not in dropped
        assert pool.get_stats()["pool_available"] >= 1

    def test_error_pages_do_not_wait_for_the_pool(self, new_wrapper):
        """A request keeps its connection while it waits for its error page. If
        that page needed the pool too, a burst of missing pages would lock it."""
        requests = [new_wrapper() for _ in range(DEFAULT_MAX_SIZE)]
        pool = requests[0].pool

        def error_page():
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                return cursor.fetchone()[0]

        try:
            for request in requests:
                request.ensure_connection()
            assert pool.get_stats()["pool_available"] == 0
            with (
                # "default" as in production: with the pool that is now empty.
                mock.patch.dict(
                    connections.settings["default"],
                    CONN_MAX_AGE=0,
                    OPTIONS=database_options(),
                ),
                mock.patch.dict(connection._connection_pools, default=pool),
                HelperThreadExecutor(max_workers=1) as executor,
            ):
                first = executor.submit(error_page).result(timeout=30)
                second = executor.submit(error_page).result(timeout=30)
        finally:
            for request in requests:
                request.close()

        # One thread, two connections: the first was closed after its job.
        assert first != second

    def test_analytics_role_command_works_with_psycopg_3(self, db, settings):
        """It reads catalog types and builds the password verifier through the
        driver, which SQLite cannot show. Rolled back with the test."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT datname FROM pg_database")
            settings.ANALYTICS_ALLOWED_OTHER_DATABASES = [
                name for (name,) in cursor.fetchall()
            ]
        output = mock.Mock()
        with (
            mock.patch("getpass.getpass", return_value="p" * 24),
            mock.patch("builtins.input", return_value=connection.settings_dict["NAME"]),
        ):
            call_command("setup_analytics_role", stdout=output)

        printed = "".join(call.args[0] for call in output.write.call_args_list)
        assert "infinity" in printed
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT rolpassword FROM pg_authid WHERE rolname = %s",
                ["crush_analytics_ro"],
            )
            assert cursor.fetchone()[0].startswith("SCRAM-SHA-256$")
