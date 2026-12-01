"""Shared fixtures for the ``crush_lu`` test package.

Everything here applies to modules under ``crush_lu/tests/`` only — see the
scoping guard in ``pytest_collection_modifyitems`` below.
"""

import pytest

# Name of the real campaign that migration 0301 seeds (1-13 Dec 2026).
_SEEDED_SWIPE_CAMPAIGN = "December 2026: swipe your past events"


@pytest.fixture(autouse=True)
def _drop_seeded_swipe_campaign(request):
    """Remove the swipe campaign that migration 0301 writes into the test DB.

    From 1 Dec 2026 that campaign is running, which reopens every old event
    for swiping and changed the outcome of window tests overnight. Tests that
    need a campaign create their own. Only DB tests are touched, so pure-unit
    modules still never set up a database.
    """
    marker = request.node.get_closest_marker("django_db")
    if marker is None or marker.kwargs.get("transaction"):
        yield
        return
    request.getfixturevalue("db")
    from crush_lu.models import SwipeCampaign

    SwipeCampaign.objects.filter(name=_SEEDED_SWIPE_CAMPAIGN).delete()
    yield


@pytest.fixture(scope="session", autouse=True)
def _import_lobby_views_before_any_patch():
    """Import the Event Lobby views once per worker, before any test patches.

    ``crush_lu.views_event_lobby`` binds its ``services.event_lobby`` helpers
    by name (``from .services.event_lobby import handle_checkin, …``). Left to
    load lazily, it is first imported by whichever test first loads a URLconf
    that includes ``crush_lu.urls``. When that test is inside
    ``mocker.patch("crush_lu.services.event_lobby.handle_checkin", …)``, the
    views keep the mock for the rest of the worker, and every later lobby
    page test on it fails with the patched ``RuntimeError("lobby exploded")``
    (``test_event_lobby.py::TestCheckinNeverDependsOnLobby``). Which test that
    is depends on xdist scheduling and ``pytest-randomly``, so it flaked.

    It is the only module that binds ``services.event_lobby`` functions at
    import time; the others import them inside the function, so a patch at
    the definition site reaches them. A fixture, not a top-level import, so
    the import still runs after the root ``conftest.py``'s
    ``pytest_configure`` has adjusted the settings. It only imports: no DB
    access, so it does not pull ``django_db_setup`` into pure-unit modules
    (see the hook below).
    """
    import crush_lu.views_event_lobby  # noqa: F401


def pytest_collection_modifyitems(session, config, items):
    """Attach the migration-catalogue restore fixture to any crush_lu module
    that flushes the DB.

    A module "flushes" when any of its collected items carries
    ``django_db(transaction=True)`` — as a whole-module ``pytestmark`` (the
    three playwright-gated modules: ``test_visual_regression.py``,
    ``test_mobile_ui.py``, ``test_coach_review_profile_playwright.py``) or as
    a single test's own marker (``test_crush_member_flow.py::
    test_concurrent_declarations_never_exceed_limit``, which needs real
    concurrency and can't run inside the rollback-wrapped default).
    ``TransactionTestCase``-style teardown truncates every table, which takes
    the data-migration-seeded catalogues (Interest, Trait, SparkPrompt,
    ConnectQuestion, …) with it. Django's own test runner sidesteps this by
    running ``TransactionTestCase``s last; pytest has no such ordering, so
    under ``-n auto --dist worksteal`` whichever module lands after a
    flushing one on the same worker inherits an empty catalogue — and with
    ``--reuse-db`` the damage outlives the run.

    This is a collection hook, not a blanket ``autouse`` fixture, on purpose:
    an autouse fixture at this scope would pull ``django_db_setup`` (and so
    real DB creation) into *every* module under ``crush_lu/tests/``,
    including pure-unit ones like ``test_asgi_static.py`` — exactly what the
    root ``conftest.py``'s own ``django_db_setup`` override goes out of its
    way to keep lazy (see its docstring). Tagging only the modules that
    actually flush keeps that invariant intact, and covers a newly added
    ``transaction=True`` test anywhere in the package without a manual
    per-file edit — which is the trigger #716 was filed to catch.

    Runs regardless of ``-m``/``-k`` deselection order: an item tagged here
    that later gets deselected (e.g. a playwright test under the default
    ``-m "not playwright"``) never executes, so its fixture never activates
    either way.
    """
    by_module = {}
    for item in items:
        module = getattr(item, "module", None)
        if module is None or not module.__name__.startswith("crush_lu.tests"):
            continue
        by_module.setdefault(module, []).append(item)

    for module_items in by_module.values():
        flushes = any(
            marker.kwargs.get("transaction")
            for item in module_items
            for marker in item.iter_markers("django_db")
        )
        if not flushes:
            continue
        for item in module_items:
            # add_marker(usefixtures(...)) alone is too late here: an item's
            # fixture closure is already computed by collection time, and
            # adding the marker doesn't retroactively recompute it. Edit
            # fixturenames directly (the marker stays too, for introspection).
            #
            # Insert at the FRONT, never append: pytest fills fixtures in
            # fixturenames order, and that list is already scope-sorted, so
            # an appended name is set up after every function-scoped fixture
            # of the module's first test. The snapshot then captured the
            # users/profiles those fixtures had just created, and the replay
            # broke their foreign keys once the flush removed the parents
            # (t_2eb7f76b). Its own dependencies (``django_db_setup``,
            # ``django_db_blocker``) still resolve on demand from position 0.
            # The ``not in`` guard matters: parametrized items share a list.
            item.add_marker(pytest.mark.usefixtures("_restore_migration_seeded_rows"))
            if "_restore_migration_seeded_rows" not in item.fixturenames:
                item.fixturenames.insert(0, "_restore_migration_seeded_rows")


def _replay_snapshot(snapshot):
    """Save a ``serializers.serialize("json", ...)`` snapshot back, skipping orphans.

    The snapshot only holds ``crush_lu`` rows, but those rows can point at
    tables the flush also emptied and the snapshot never covered, chiefly
    ``auth.User`` (``CrushCoach.user``). Replaying such a row restores a child
    whose parent is gone, and the ``check_constraints()`` that follows raises
    an FK error at module teardown. A row whose non-``crush_lu`` FK target no
    longer exists, and every snapshot row that depends on a skipped one, is
    left out: nothing can rely on a row whose owner no longer exists.

    Must run inside ``constraint_checks_disabled()`` (see the fixture).
    Returns the ``(label, pk)`` pairs that were skipped.
    """
    from django.core import serializers

    pending = list(serializers.deserialize("json", snapshot, ignorenonexistent=True))
    present = {(w.object._meta.label, w.object.pk) for w in pending}
    skipped = set()

    def fk_targets(wrapped):
        obj = wrapped.object
        for field in obj._meta.concrete_fields:
            if not field.is_relation or field.many_to_many:
                continue
            value = getattr(obj, field.attname)
            if value is None:
                continue
            yield field.related_model, value
        # Many-to-many rows are recreated by ``wrapped.save()`` as junction
        # rows, so their targets must survive too (MeetupEvent.invited_users
        # and .coaches point at users/coaches a flush removed).
        for name, pks in (wrapped.m2m_data or {}).items():
            related = obj._meta.get_field(name).related_model
            for pk in pks:
                yield related, pk

    changed = True
    while changed:
        changed = False
        for wrapped in pending:
            key = (wrapped.object._meta.label, wrapped.object.pk)
            if key in skipped:
                continue
            for target_model, value in fk_targets(wrapped):
                target_key = (target_model._meta.label, value)
                if target_key in present:
                    orphan = target_key in skipped
                else:
                    orphan = not target_model._base_manager.filter(pk=value).exists()
                if orphan:
                    skipped.add(key)
                    changed = True
                    break

    for wrapped in pending:
        if (wrapped.object._meta.label, wrapped.object.pk) not in skipped:
            wrapped.save()
    return sorted(skipped)


@pytest.fixture(scope="module")
def _restore_migration_seeded_rows(django_db_setup, django_db_blocker):
    """Put the crush_lu data-migration catalogues back after this module
    flushes them.

    Module scope is what makes this work: a function-scoped fixture would be
    finalized *before* the flush it needs to undo. Snapshot the seeded rows
    on the way in, replay them on the way out. Attached to a module only via
    ``pytest_collection_modifyitems`` above, never requested directly.

    Four details here are load-bearing:
    - **module scope** — see above;
    - **set up before the test's own fixtures** — the hook above inserts it
      at the front of ``fixturenames``, so the snapshot is taken before any
      fixture (or ``TestCase`` transaction) has written rows. Appending it
      instead snapshots the first test's fixture data too, and the replay
      then fails on foreign keys (t_2eb7f76b);
    - **deferred constraint checks** on replay — ``Trait.opposite`` is
      self-referential, so no single insertion order satisfies every FK;
    - **sequence reset after replay** — replaying explicit pks leaves the
      sequences behind them, so the next insert would collide.

    Deliberately scoped to ``crush_lu`` models only: ``django.contrib.sites``
    is rebuilt by ``post_migrate`` and by the root ``conftest.py``, and
    replaying its rows fights the ``SITE_ID`` row over pks.

    Known gap (#716, accepted rather than fixed — P3, unreachable through a
    normal run today): seven modules assert on these same migration-seeded
    catalogues without seeding their own copy — ``test_matching.py``,
    ``test_crush_connect_gate.py``, ``test_crush_connect.py``,
    ``test_crush_connect_onboarding.py``, ``test_onboarding_step_sync_resume.py``,
    ``test_event_identity_ui.py``, ``test_profiles.py``. That only bites a
    serial run against a DB flushed *before the first test* — a state this
    fixture now prevents from arising in normal use, since nothing flushes
    without restoring anymore. One of the seven, ``test_crush_connect_onboarding.py``,
    already self-heals independently of this fixture (its ``_interest_pks``/
    ``_trait_pks`` helpers lazily create any missing rows); the other six
    still trust the DB to hold what the migrations put there.
    """
    from django.apps import apps as global_apps
    from django.core import serializers
    from django.core.management.color import no_style
    from django.db import connection as db_connection, transaction

    models = [
        model
        for model in global_apps.get_models()
        if model._meta.app_label == "crush_lu" and not model._meta.proxy
    ]
    with django_db_blocker.unblock():
        # A pristine test DB holds nothing but migration-seeded rows here:
        # every preceding test is a plain TestCase and rolled its own data
        # back, and this fixture runs before the current test's fixtures
        # (see the hook above).
        snapshot = serializers.serialize(
            "json",
            [obj for model in models for obj in model._base_manager.all()],
        )

    yield

    with django_db_blocker.unblock():
        # Constraint checks are deferred for the replay, exactly as Django's
        # own ``deserialize_db_from_string`` does it: ``Trait.opposite``
        # points at another Trait, so no single insertion order satisfies
        # every FK.
        with transaction.atomic(), db_connection.constraint_checks_disabled():
            _replay_snapshot(snapshot)
        db_connection.check_constraints()

        # Replaying explicit pks leaves the sequences behind them, so the
        # next insert would collide — reset them the way ``loaddata`` does.
        reset_sql = db_connection.ops.sequence_reset_sql(no_style(), models)
        if reset_sql:
            with db_connection.cursor() as cursor:
                for statement in reset_sql:
                    cursor.execute(statement)
