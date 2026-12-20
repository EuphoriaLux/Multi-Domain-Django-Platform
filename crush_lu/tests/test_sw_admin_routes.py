"""
The service worker must keep the admin out of its queue and out of its cache.

Staging, 2026-08-11: saving MeetupEvent #29 in the coach panel answered 500 with

    IntegrityError: duplicate key value violates unique constraint
    "crush_lu_eventregistration_event_id_user_id_52c32bb9_uniq"
    DETAIL: Key (event_id, user_id)=(29, 86) already exists.

The change form's registration inline was inserted twice. Django's formset
validation catches a duplicate that is already committed, so the two writes had
to overlap — and the service worker had two ways to produce that overlap, both
because every exclusion list was written against `/admin/` while the coach panel
is mounted at `/crush-admin/` (azureproject/urls_crush.py):

  * admin POSTs went through BackgroundSyncPlugin, which replays a failed
    request verbatim for up to 24h — re-submitting the whole change form,
    inline rows included;
  * admin GETs were NetworkFirst, so a change form could be served from cache
    with stale inline ids and INITIAL_FORMS.

These run the real routing table through the Node probe rather than grepping the
source, for the reason given in test_mobile_auth_handoff_chain.py: a
source-string assertion passes just as happily when the route it checks is not
the route that matters.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest


def _run_sw_route_probe():
    """Shared harness with test_mobile_auth_handoff_chain.py; see sw_route_probe.js."""
    import crush_lu

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available to run the service-worker probe")

    package_dir = Path(crush_lu.__file__).parent
    probe = package_dir / "tests" / "sw_route_probe.js"
    sw = package_dir / "static" / "crush_lu" / "sw-workbox.js"

    result = subprocess.run(
        [node, str(probe), str(sw)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return {r["name"]: r for r in json.loads(result.stdout)["results"]}


def test_admin_post_is_never_queued_for_background_sync():
    probe = _run_sw_route_probe()["crush_admin_form_post"]
    assert not probe["claimed"], (
        f"the service worker claims POST {probe['url']} "
        f"(route={probe['matchedRoute']}). BackgroundSyncPlugin replays queued "
        "POSTs for up to 24h, so the admin change form — inline rows and all — "
        "gets submitted a second time and duplicates whatever it already wrote."
    )


def test_admin_pages_are_never_cached():
    probe = _run_sw_route_probe()["crush_admin_page_navigation"]
    assert probe["matchedRoute"] == "NetworkOnly", (
        f"admin navigations resolve to {probe['matchedRoute']}, not NetworkOnly. "
        "A change form served from cache carries stale inline ids, and re-posting "
        "those rows as new ones trips the (event, user) unique index."
    )


def test_notification_settings_are_never_cached():
    results = _run_sw_route_probe()
    for name in (
        "account_notifications_navigation",
        "android_notifications_navigation",
    ):
        probe = results[name]
        assert probe["matchedRoute"] == "NetworkOnly", (
            f"{probe['url']} resolved to {probe['matchedRoute']}. "
            "The push controls depend on the signed-in member and app shell."
        )


def _run_replay_probe():
    """The onSync half of the probe: what the queue actually re-fetches."""
    import crush_lu

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available to run the service-worker probe")

    package_dir = Path(crush_lu.__file__).parent
    result = subprocess.run(
        [
            node,
            str(package_dir / "tests" / "sw_route_probe.js"),
            str(package_dir / "static" / "crush_lu" / "sw-workbox.js"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    replay = json.loads(result.stdout)["replay"]
    assert replay["available"], "the probe could not reach the BackgroundSyncPlugin"
    return replay


def test_already_queued_admin_posts_are_dropped_not_replayed():
    """
    Codex review: excluding admin paths from the route only governs what ENTERS
    the queue. `crush-queue` is a named IndexedDB store that survives a worker
    update, and onSync drains whatever an older worker left in it — so an admin
    form queued before this change would still replay for up to 24h and
    reproduce the duplicate submission this PR exists to stop.
    """
    replay = _run_replay_probe()
    admin_posts = [url for url in replay["replayed"] if "/crush-admin/" in url]
    assert not admin_posts, (
        f"onSync re-fetched queued admin POSTs: {admin_posts}. Entries stored by "
        "an earlier worker version must be discarded, not replayed."
    )


def test_already_queued_consent_posts_are_dropped_not_replayed():
    replay = _run_replay_probe()
    assert not [url for url in replay["replayed"] if "/cookies/" in url]
    assert replay["drained"]


def test_dropped_entries_are_removed_from_the_queue():
    """Skipping an entry has to shift it OUT. Left in place it would be retried
    on every subsequent sync, forever."""
    assert _run_replay_probe()["drained"], (
        "the replay loop left entries in the queue; a skipped admin POST must be "
        "discarded, not deferred to the next sync"
    )


def test_ordinary_form_posts_keep_background_sync():
    """Guards the assertions above: if the POST router stopped matching anything
    at all, or the replay loop dropped everything, they would pass vacuously and
    offline form submission — the reason the queue exists — would be gone."""
    probe = _run_sw_route_probe()["ordinary_form_post"]
    assert probe["claimed"], (
        f"POST {probe['url']} is no longer claimed by the background-sync route; "
        "offline form submission has been lost."
    )
    replayed = _run_replay_probe()["replayed"]
    assert any("/events/" in url for url in replayed), (
        f"onSync replayed nothing for an ordinary queued POST (got {replayed}); "
        "the exclusion is now swallowing traffic it should retry."
    )


def test_cache_posts_are_never_queued_for_background_sync():
    results = _run_sw_route_probe()
    for probe_name in ("cache_position_post", "cache_answer_post"):
        probe = results[probe_name]
        assert not probe["claimed"], (
            f"the service worker claims POST {probe['url']} "
            f"(route={probe['matchedRoute']}). Replaying stale GPS/answer POSTs "
            "after poor signal would corrupt live hunt state."
        )


def test_cache_play_pages_are_never_cached():
    probe = _run_sw_route_probe()["cache_play_navigation"]
    assert probe["matchedRoute"] == "NetworkOnly", (
        f"Crush Cache play navigations resolve to {probe['matchedRoute']}, "
        "not NetworkOnly. Caching play HTML serves stale station state."
    )


def test_already_queued_cache_posts_are_dropped_not_replayed():
    replay = _run_replay_probe()
    assert not [url for url in replay["replayed"] if "/cache/" in url]
    assert replay["drained"]
