"""
Azure Function App for Crush.lu Hybrid Coach Review + Pre-Screening sweeps.

Two timer triggers drive the admin endpoints in `crush_lu/api_admin_hybrid.py`:

- PreScreeningInvites: every 10 minutes, POSTs to
  /api/admin/pre-screening-invites/ so the send_pre_screening_invites
  management command drives the 1h-invite / 4h-push / 24h-reminder cadence.
- HybridSLASweep: hourly, POSTs to /api/admin/hybrid-coach-sla-sweep/ so
  submissions whose Coach SLA has breached get the self-booking fallback
  offered (and the fallback email enqueued).

Both endpoints return 202 immediately and run the work in a background task
on the Django side, so the Function just has to fire the HTTP request and
log the outcome.

Environment Variables Required:
    **OPS — every URL below must be set manually on the Function App.** An unset
    var now **raises**, so the invocation is marked *Failed* and shows up in the
    failure count. It used to log an error and return, which reported *Success*
    while the work silently never happened: on 2026-07-30 four of these were
    found missing in production (campaign dispatch, crush lead reminders,
    profile reminders, GDPR retention) — three of them absent from this very
    list, which is how they escaped notice. **Add a new timer's variable here in
    the same commit that adds the timer**; `crush_lu/tests/test_function_app_env_drift.py`
    fails the build if you forget, and also checks the provisioning scripts and
    that each URL resolves to a real Django route.

    - DJANGO_PRE_SCREENING_INVITES_URL: e.g. https://crush.lu/api/admin/pre-screening-invites/
    - DJANGO_HYBRID_SLA_SWEEP_URL: e.g. https://crush.lu/api/admin/hybrid-coach-sla-sweep/
    - DJANGO_WEEKLY_KPIS_URL: e.g. https://crush.lu/api/admin/weekly-kpis/
    - DJANGO_ROTATE_CONNECT_QUESTIONS_URL: e.g. https://crush.lu/api/admin/rotate-connect-questions/
    - DJANGO_CAMPAIGN_DISPATCH_URL: e.g. https://crush.lu/api/admin/campaigns/dispatch/
    - DJANGO_CRUSH_LEAD_REMINDERS_URL: e.g. https://crush.lu/api/admin/crush-lead-reminders/
    - DJANGO_PROFILE_REMINDERS_URL: e.g. https://crush.lu/api/admin/profile-reminders/
    - DJANGO_GDPR_RETENTION_URL: e.g. https://crush.lu/api/admin/gdpr-retention/
    - DJANGO_EVENT_REMINDERS_URL: e.g. https://crush.lu/api/admin/event-reminders/
    - DJANGO_EVENT_RECAPS_URL: e.g. https://crush.lu/api/admin/event-recaps/
    - DJANGO_EVENT_FEEDBACK_URL: e.g. https://crush.lu/api/admin/event-feedback/
    - DJANGO_ECHO_SYNC_URL: e.g. https://crush.lu/api/admin/echo-sync/
    - DJANGO_MAXLOOKING_DELETIONS_URL: e.g. https://test.crush.lu/api/admin/maxlooking-deletions/
      (dormant until configured by hand on the intended Function App)
    - DJANGO_SUMUP_RECONCILIATION_URL: e.g. https://crush.lu/api/admin/sumup-reconciliation/
      (the one exception to "unset raises": SumUpReconciliation ships dormant,
      so while this is unset it logs a WARNING and returns. Deliberately NOT in
      provision.sh / provision.ps1 — set it BY HAND, and only after the slot
      swap that puts the route on production; set earlier, the timer 404s:
        az functionapp config appsettings set -g django-app-rg
          -n crush-hybrid-maintenance --settings
          DJANGO_SUMUP_RECONCILIATION_URL=https://crush.lu/api/admin/sumup-reconciliation/)
    - DJANGO_PREMIUM_LAPSE_SWEEP_URL: e.g. https://crush.lu/api/admin/premium-lapse-sweep/
      (ships dormant like SumUpReconciliation, and for the same reason: set it
      BY HAND after the slot swap that puts the route on production:
        az functionapp config appsettings set -g django-app-rg
          -n crush-hybrid-maintenance --settings
          DJANGO_PREMIUM_LAPSE_SWEEP_URL=https://crush.lu/api/admin/premium-lapse-sweep/)
    - DJANGO_SWIPE_CAMPAIGN_URL: e.g. https://crush.lu/api/admin/swipe-campaign/dispatch/
      (ships dormant like PremiumLapseSweep: set it BY HAND after the slot
      swap that puts the route on production:
        az functionapp config appsettings set -g django-app-rg
          -n crush-hybrid-maintenance --settings
          DJANGO_SWIPE_CAMPAIGN_URL=https://crush.lu/api/admin/swipe-campaign/dispatch/)
    - DJANGO_ABANDONED_CHECKOUT_SWEEP_URL: e.g. https://crush.lu/api/admin/abandoned-checkout-sweep/
      (ships dormant like PremiumLapseSweep, for the same reason: set it BY HAND
      after the slot swap that puts the route on production:
        az functionapp config appsettings set -g django-app-rg
          -n crush-hybrid-maintenance --settings
          DJANGO_ABANDONED_CHECKOUT_SWEEP_URL=https://crush.lu/api/admin/abandoned-checkout-sweep/)
    - DJANGO_BOOKING_NOTICE_DISPATCH_URL: e.g. https://crush.lu/api/admin/booking-notices/dispatch/
      (ships dormant like PremiumLapseSweep, for the same reason: set it BY HAND
      after the slot swap that puts the route on production:
        az functionapp config appsettings set -g django-app-rg
          -n crush-hybrid-maintenance --settings
          DJANGO_BOOKING_NOTICE_DISPATCH_URL=https://crush.lu/api/admin/booking-notices/dispatch/)
    - DJANGO_GBP_SYNC_URL: e.g. https://crush.lu/api/admin/gbp-sync/
      (ships dormant like PremiumLapseSweep, for the same reason: set it BY HAND
      after the slot swap that puts the route on production:
        az functionapp config appsettings set -g django-app-rg
          -n crush-hybrid-maintenance --settings
          DJANGO_GBP_SYNC_URL=https://crush.lu/api/admin/gbp-sync/)
    - DJANGO_EVENTBRITE_SYNC_URL: e.g. https://crush.lu/api/admin/eventbrite-sync/
      (ships dormant like PremiumLapseSweep, for the same reason: set it BY HAND
      after the slot swap that puts the route on production:
        az functionapp config appsettings set -g django-app-rg
          -n crush-hybrid-maintenance --settings
          DJANGO_EVENTBRITE_SYNC_URL=https://crush.lu/api/admin/eventbrite-sync/)
    - ADMIN_API_KEY: Bearer token shared with the Django ADMIN_API_KEY setting
    - HYBRID_MAINTENANCE_ENABLED: Should be 'true' in production; anything
      else skips both triggers (safe-default: functions are deployed disabled
      until the flag is flipped).

Deployment:
    - Automated via GitHub Actions (.github/workflows/deploy-hybrid-maintenance-function.yml)
    - Azure resource name: crush-hybrid-maintenance (django-app-rg, westeurope)
"""

import logging
import os
from datetime import datetime

import azure.functions as func
import requests

app = func.FunctionApp()


def _call_admin_endpoint(
    name: str,
    url_env_var: str,
    timeout: int = 60,
    dormant_if_unset: bool = False,
):
    """Shared body: POST to a Django admin endpoint with bearer auth.

    Raises so Azure Functions marks the invocation as Failed on any
    network / auth / server error — **and on missing configuration too.**

    Missing config used to early-return with a logged error, on the reasoning
    that it is not a retryable runtime fault. That reasoning optimises the
    wrong axis: the point of raising is not retry, it is *visibility*. An
    early return marks the invocation Success, so on 2026-07-30 CampaignDispatch
    was found to have logged **2705 consecutive green invocations while its URL
    was unset**, doing nothing at all. A Failed invocation is the only signal
    that reaches the failure count an alert can watch.

    ``HYBRID_MAINTENANCE_ENABLED`` stays a quiet return, because that one is a
    deliberate off-switch rather than a misconfiguration.

    ``dormant_if_unset=True`` is the narrow exception for a timer that ships
    *before* its URL may be set — a merge here deploys to production at once,
    while the Django route only reaches production at the next slot swap.
    Raising in that gap would fail the invocation every day and trip the
    timer-failure alert for a timer nobody has switched on yet. The skip is
    logged at WARNING and names the variable, so it is never mistaken for a
    run. Only for timers whose Django endpoint is itself feature-flagged off.

    The URL's own host is sent in the Host header (requests' default).
    DomainURLRoutingMiddleware treats `test.crush.lu` as an alias of
    `crush.lu` (see `azureproject/domains.py`), so both production and
    staging targets route through `urls_crush.py` correctly. Forcing a
    literal `Host: crush.lu` would break staging because `crush.lu` is
    not bound to the staging slot — Azure App Service returns 404
    before Django sees the request.
    """
    url = os.environ.get(url_env_var)
    api_key = os.environ.get("ADMIN_API_KEY")
    enabled = os.environ.get("HYBRID_MAINTENANCE_ENABLED", "").lower() == "true"

    if not enabled:
        logging.info("%s: HYBRID_MAINTENANCE_ENABLED is not true — skipping", name)
        return
    if not url and dormant_if_unset:
        logging.warning(
            "%s: DORMANT — %s is not set on this Function App, so no request "
            "was sent and no work was done. Set it to activate this timer.",
            name,
            url_env_var,
        )
        return
    # Enabled but unconfigured is a deployment defect, not a benign skip.
    if not url:
        raise RuntimeError(
            f"{name}: {url_env_var} is not configured on this Function App "
            f"(HYBRID_MAINTENANCE_ENABLED is true, so this timer is expected "
            f"to do work). Set it with: az functionapp config appsettings set "
            f"-g django-app-rg -n crush-hybrid-maintenance --settings "
            f"{url_env_var}=https://crush.lu/api/admin/..."
        )
    if not api_key:
        raise RuntimeError(
            f"{name}: ADMIN_API_KEY is not configured on this Function App "
            f"(HYBRID_MAINTENANCE_ENABLED is true). It must match the Django "
            f"ADMIN_API_KEY setting on the target slot."
        )

    try:
        response = requests.post(
            url,
            json={},
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            timeout=timeout,
        )
        response.raise_for_status()

        if response.status_code == 202:
            logging.info("%s: triggered successfully (202 Accepted)", name)
        else:
            # Endpoints return 202 on success, 200 on skipped (flag off).
            try:
                body = response.json()
            except ValueError:
                body = {"raw": response.text[:200]}
            if isinstance(body, dict) and body.get("skipped"):
                # WARNING, not error: a Django-side feature gate being off is a
                # legitimate state. But it is indistinguishable from a healthy
                # run at INFO — three timers were found answering
                # 200 {"skipped": true} for a week while looking perfectly
                # green. The reason string is the whole point: it names the
                # exact flag, so "deliberately dormant" can be told apart from
                # "switched off by accident" without reading any source.
                logging.warning(
                    "%s: endpoint reported SKIPPED — no work done. reason=%s",
                    name,
                    body.get("reason", body),
                )
            else:
                logging.info("%s: %s body=%s", name, response.status_code, body)
        # Returned for callers that need to read the body (SumUpReconciliation);
        # every other timer ignores it. None when a gate above skipped the call.
        return response

    except requests.exceptions.Timeout:
        logging.error("%s: request timed out", name)
        raise
    except requests.exceptions.RequestException as exc:
        logging.error("%s: request failed — %s", name, exc)
        raise


@app.function_name(name="PreScreeningInvites")
@app.timer_trigger(
    schedule="0 */10 * * * *",  # Every 10 minutes
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def pre_screening_invites(timer: func.TimerRequest) -> None:
    """Drive the pre-screening invite/reminder/push sweeps.

    The Django command dedupes per submission via cache keys, so running
    every 10 minutes is safe — at-most-once per submission per flow.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("PreScreeningInvites: timer past due at %s", ts)
    logging.info("PreScreeningInvites: starting at %s", ts)
    _call_admin_endpoint("PreScreeningInvites", "DJANGO_PRE_SCREENING_INVITES_URL")


@app.function_name(name="HybridSLASweep")
@app.timer_trigger(
    schedule="0 15 * * * *",  # Hourly at :15 (offset from invites)
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def hybrid_sla_sweep(timer: func.TimerRequest) -> None:
    """Offer self-booking fallback to submissions whose SLA has breached."""
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("HybridSLASweep: timer past due at %s", ts)
    logging.info("HybridSLASweep: starting at %s", ts)
    _call_admin_endpoint("HybridSLASweep", "DJANGO_HYBRID_SLA_SWEEP_URL")


@app.function_name(name="WeeklyKPIs")
@app.timer_trigger(
    schedule="0 0 7 * * 1",  # Mondays at 07:00 UTC (NCRONTAB: sec min hour day month dow)
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def weekly_kpis(timer: func.TimerRequest) -> None:
    """Compute + persist the last full week's KPIs and email the digest.

    The Django command ``update_or_create``s the snapshot, so a retried or
    catch-up invocation just refreshes the same week's row.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("WeeklyKPIs: timer past due at %s", ts)
    logging.info("WeeklyKPIs: starting at %s", ts)
    _call_admin_endpoint("WeeklyKPIs", "DJANGO_WEEKLY_KPIS_URL")


@app.function_name(name="RotateConnectQuestions")
@app.timer_trigger(
    schedule="0 30 6 * * 1",  # Mondays at 06:30 UTC (offset from WeeklyKPIs at 07:00)
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def rotate_connect_questions(timer: func.TimerRequest) -> None:
    """Ensure the new ISO week's Crush Connect question set exists.

    The Django command builds the set once per week (deterministic weighted
    pick), so a retried or catch-up invocation is a no-op.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("RotateConnectQuestions: timer past due at %s", ts)
    logging.info("RotateConnectQuestions: starting at %s", ts)
    _call_admin_endpoint(
        "RotateConnectQuestions", "DJANGO_ROTATE_CONNECT_QUESTIONS_URL"
    )


@app.function_name(name="CampaignDispatch")
@app.timer_trigger(
    schedule="0 2/5 * * * *",  # Every 5 minutes at :02 (offset from invites at :00/:10)
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def campaign_dispatch(timer: func.TimerRequest) -> None:
    """Drive one bounded dispatch tick for multi-channel campaigns.

    The Django endpoint promotes due scheduled campaigns and sends bounded
    per-channel batches with per-recipient resumability, guarded by a
    heartbeat claim — so overlapping or retried invocations never
    double-send. Gated Django-side by CAMPAIGN_DISPATCH_ENABLED (returns
    200 skipped when off) on top of this app's HYBRID_MAINTENANCE_ENABLED.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("CampaignDispatch: timer past due at %s", ts)
    logging.info("CampaignDispatch: starting at %s", ts)
    # Dispatch runs synchronously with an ~80s wall-clock budget on the
    # Django side — give the HTTP call headroom beyond that (but stay under
    # gunicorn's 120s) so a slow batch doesn't get marked as a failure here.
    _call_admin_endpoint(
        "CampaignDispatch", "DJANGO_CAMPAIGN_DISPATCH_URL", timeout=110
    )


@app.function_name(name="ProfileReminders")
@app.timer_trigger(
    schedule="0 0 8 * * *",  # Daily at 08:00 UTC
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def profile_reminders(timer: func.TimerRequest) -> None:
    """Send the 24h/72h/7d profile-completion reminder emails.

    Idempotent per user per reminder type: a ProfileReminder row (unique on
    (user, reminder_type)) records each send, so a retried or catch-up
    invocation never re-sends the same reminder.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("ProfileReminders: timer past due at %s", ts)
    logging.info("ProfileReminders: starting at %s", ts)
    _call_admin_endpoint("ProfileReminders", "DJANGO_PROFILE_REMINDERS_URL")


@app.function_name(name="GdprRetention")
@app.timer_trigger(
    schedule="0 30 5 * * 0",  # Sundays at 05:30 UTC (off-peak, clear of Monday jobs)
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def gdpr_retention(timer: func.TimerRequest) -> None:
    """Weekly GDPR data-minimization retention sweep.

    The Django endpoint runs gdpr_retention_cleanup with --apply; retention
    windows come from settings.GDPR_RETENTION on the Django side. Deletions
    are bounded to rows past their window per category.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("GdprRetention: timer past due at %s", ts)
    logging.info("GdprRetention: starting at %s", ts)
    _call_admin_endpoint("GdprRetention", "DJANGO_GDPR_RETENTION_URL")


@app.function_name(name="CrushLeadReminders")
@app.timer_trigger(
    schedule="0 45 * * * *",  # Hourly at :45 (clear of invites :00/:10 and SLA :15)
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def crush_lead_reminders(timer: func.TimerRequest) -> None:
    """Remind coaches about untouched "My Crush!" leads at the 24h mark.

    A member who declares a crush is promised a coach call within 48h, so
    this fires halfway through while there is still a day to make it.

    Hourly rather than daily: the SLA is measured per lead from its own
    declaration time, so a daily pass would leave a lead up to 23h late.

    Idempotent per lead: reminder_sent_at is both the filter and the record
    on the Django side, so a retried or catch-up invocation never
    double-reminds.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("CrushLeadReminders: timer past due at %s", ts)
    logging.info("CrushLeadReminders: starting at %s", ts)
    _call_admin_endpoint("CrushLeadReminders", "DJANGO_CRUSH_LEAD_REMINDERS_URL")


@app.function_name(name="EventReminders")
@app.timer_trigger(
    # Hourly at :35, 09:00–20:00 UTC only. Clear of invites (:x0), SLA (:15),
    # recaps (:25), campaigns (:x2/:x7) and lead reminders (:45).
    schedule="0 35 9-20 * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def event_reminders(timer: func.TimerRequest) -> None:
    """Send the day-before reminder to confirmed registrants.

    Until 2026-07-30 this had no scheduler at all, so no event ever sent a
    reminder unless someone ran the command by hand. The 2026-07-29 mixer
    went out with none and saw a 14% no-show rate — 19% among men, who
    cancelled no more often than women but simply failed to appear.

    **Why a daytime window rather than one daily run.** A single 09:00 fire
    has no recovery: `use_monitor` records schedule occurrences but adds no
    failure-retry policy, so a timeout or transient 5xx means the next attempt
    is 24 hours later — by which point `--days 1` is selecting a different
    calendar date and every event the failed run covered has silently lost its
    reminder for good.

    Repeating hourly through the day makes the schedule self-healing: the
    first successful pass sends and stamps `reminder_sent_at`, every later
    pass filters those registrations out in SQL and does nothing. Bounded to
    09:00–20:00 so a member never receives "your event is tomorrow" at 01:35,
    which is what a plain hourly schedule would do the moment the date rolls.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("EventReminders: timer past due at %s", ts)
    logging.info("EventReminders: starting at %s", ts)
    _call_admin_endpoint("EventReminders", "DJANGO_EVENT_REMINDERS_URL", timeout=110)


@app.function_name(name="EventRecaps")
@app.timer_trigger(
    schedule="0 25 * * * *",  # Hourly at :25 (clear of invites :x0, SLA :15, campaigns :x2/:x7)
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def event_recaps(timer: func.TimerRequest) -> None:
    """Send the 24h post-event recap to attendees.

    Hourly, deliberately. The command targets only events whose ``end_time``
    sits between ``now - 36h`` and ``now - 24h`` — a 12-hour window. A daily
    timer can land outside it depending on what time the event ended, and
    would then skip that event permanently; the recap surface it links to is
    itself only open for 48h, so there is no second chance.

    Idempotent via ``EventRegistration.recap_sent_at``, which absorbs the
    extra hourly invocations at no cost.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("EventRecaps: timer past due at %s", ts)
    logging.info("EventRecaps: starting at %s", ts)
    _call_admin_endpoint("EventRecaps", "DJANGO_EVENT_RECAPS_URL", timeout=110)


@app.function_name(name="EventFeedback")
@app.timer_trigger(
    # Hourly at :55, 09:00–20:00 UTC. Clear of invites (:x0), campaigns
    # (:x2/:x7), lead reminders (:45), recaps (:25) and reminders (:35).
    schedule="0 55 9-20 * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def event_feedback(timer: func.TimerRequest) -> None:
    """Send the post-event feedback survey to attendees.

    A daily run looked sufficient — the command's lookback is 48h, so one
    missed day seems survivable. It isn't: an attendee whose event was already
    more than 24h old during a failed run falls past the 48h window before the
    next attempt, and misses the request permanently. There is no retry policy
    to catch that.

    So the same daytime-window shape as EventReminders: repeated hourly so a
    failure recovers within the hour, bounded to civilised hours, and made
    free by the per-row ``feedback_request_sent_at`` marker which takes
    already-served registrations out of the query.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("EventFeedback: timer past due at %s", ts)
    logging.info("EventFeedback: starting at %s", ts)
    _call_admin_endpoint("EventFeedback", "DJANGO_EVENT_FEEDBACK_URL", timeout=110)


@app.function_name(name="EchoLuSync")
@app.timer_trigger(
    # Hourly at :05. Clear of invites (:x0), SLA (:15), recaps (:25),
    # reminders (:35), lead reminders (:45), feedback (:55) and campaigns
    # (:x2/:x7).
    schedule="0 5 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def echo_lu_sync(timer: func.TimerRequest) -> None:
    """Reconcile published Crush.lu events with echo.lu.

    Hourly rather than daily because the sweep is what takes finished and
    cancelled events *off* the national portal, and a listing that outlives
    its event by up to a day is the failure everyone sees. It is also the
    retry path for writes the live receiver could not complete during an
    echo.lu outage.

    Cheap to repeat: the command hashes the payload it would send and skips
    every event whose listing already matches, so a steady-state run makes no
    API calls at all.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("EchoLuSync: timer past due at %s", ts)
    logging.info("EchoLuSync: starting at %s", ts)
    _call_admin_endpoint("EchoLuSync", "DJANGO_ECHO_SYNC_URL", timeout=110)


@app.function_name(name="GbpSync")
@app.timer_trigger(
    # Hourly at :08. Clear of invites (:x0), echo :05, the 10-minute
    # abandoned-checkout sweep (:x9), SLA :15 and the other hourly jobs. The
    # :07 campaign tick's 110 s tail can overlap; both are short, independent
    # HTTP calls to Django.
    schedule="0 8 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def gbp_sync(timer: func.TimerRequest) -> None:
    """Mirror upcoming crush.lu events as Google Business Profile event posts.

    Creates a post for each new public event, updates it when the event
    changes, and deletes it when the event is cancelled, unpublished or made
    private. Cheap to repeat: unchanged events cost no Google API call. Ships
    dormant until DJANGO_GBP_SYNC_URL is set after the slot swap; the Django
    side is additionally off until GOOGLE_BUSINESS_PROFILE_ENABLED is set.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("GbpSync: timer past due at %s", ts)
    logging.info("GbpSync: starting at %s", ts)
    _call_admin_endpoint(
        "GbpSync", "DJANGO_GBP_SYNC_URL", timeout=110, dormant_if_unset=True
    )


@app.function_name(name="EventbriteSync")
@app.timer_trigger(
    # Hourly at :18. Clear of invites (:x0), echo :05, GBP :08, the 10-minute
    # abandoned-checkout sweep (:x9), SLA :15 and the :17 campaign tick's
    # start; that tick's 110 s tail can overlap, and both are short,
    # independent HTTP calls to Django.
    schedule="0 18 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def eventbrite_sync(timer: func.TimerRequest) -> None:
    """Close linked Eventbrite listings when the crush.lu event is full or closed.

    Bookings and cancellations already push live; this hourly pass catches a
    registration deadline passing (nothing saves a row then), bulk updates that
    skip signals, and retries a push that failed. Cheap to repeat: a listing
    whose state already matches costs no Eventbrite call. Ships dormant until
    DJANGO_EVENTBRITE_SYNC_URL is set after the slot swap; the Django side is
    additionally off until EVENTBRITE_SYNC_ENABLED and EVENTBRITE_API_TOKEN are
    set on production.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("EventbriteSync: timer past due at %s", ts)
    logging.info("EventbriteSync: starting at %s", ts)
    _call_admin_endpoint(
        "EventbriteSync",
        "DJANGO_EVENTBRITE_SYNC_URL",
        timeout=110,
        dormant_if_unset=True,
    )


@app.function_name(name="SumUpReconciliation")
@app.timer_trigger(
    # Hourly at :34 (was daily at 02:34). MAX_WRITES_PER_RUN stays 1, so one
    # write per day could not drain a batch of dashboard refunds before rows
    # aged out of the 30-day window; hourly gives the sweep 24 chances a day
    # instead of 1, at the same per-run cost.
    #
    # Collision analysis, redone for every hour (the old comment was hour-02
    # specific and stopped being true the moment this stopped running only at
    # 02:00): invites tick every 10 min (:x0, 60 s timeout, so a :30 start
    # ends by :31 — clear); campaigns tick every 5 min offset by 2 (:x2/:x7,
    # 110 s timeout each); echo :05, SLA :15, recaps :25 (110 s), lead
    # reminders :45 — all 110 s or 60 s timeouts, none of which reaches :34.
    # :34 sits 10 s clear of the :32 campaign tick's worst-case tail (starts
    # :32:00, 110 s timeout, ends by :33:50) and this call's own 110 s
    # timeout (starts :34:00, ends by :35:50) finishes 1 min 10 s before the
    # next campaign tick starts at :37:00 — so neither direction overlaps.
    #
    # The one residual: EventReminders and EventFeedback also use 110 s
    # timeouts at :35 and :55, but only across 09:00-20:00 UTC. :34's tail
    # (ending :35:50) overlaps EventReminders' first ~50 s every one of those
    # hours. Accepted: both are independent, bounded HTTP calls to the
    # Django app, and neither holds a row lock for longer than its own
    # request; :54 has the identical overlap with EventFeedback at :55 —
    # there is no minute in the hour that clears every 110 s-timeout job AND
    # this one's own tail.
    #
    # Also now runs every hour, including inside the finops app's separate
    # 04:00-06:40 retail-price window that the daily 02:34 schedule used to
    # avoid entirely — unavoidable once this fires hourly. Accepted: this
    # sweep's own footprint per run stays bounded to its 100 s Django-side
    # budget and MAX_WRITES_PER_RUN=1 regardless of what hour it lands in.
    schedule="0 34 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def sumup_reconciliation(timer: func.TimerRequest) -> None:
    """Sync Django to refunds taken in the SumUp dashboard or on a terminal.

    SumUp sends no webhook for those refunds, so the Django endpoint polls
    recent PAID payments (30-day window) and reconciles full refunds; partial
    refunds are counted and left for a human. It never issues a refund.

    Three gates, each logged: HYBRID_MAINTENANCE_ENABLED here (INFO skip),
    DJANGO_SUMUP_RECONCILIATION_URL here (WARNING "DORMANT" while unset), and
    SUMUP_RECONCILIATION_ENABLED on the Django side (200 skipped → WARNING
    "SKIPPED"). A real run answers 202 with checked/reconciled/partial/errors/
    unchecked counters. Idempotent: only PAID rows are selected and each write
    re-checks the row under a lock.

    Unlike the other timers, a 202 is not taken as success on its own: the
    sweep catches every SumUp failure per row, so a total SumUp outage still
    answers 202. ``errors > 0`` therefore FAILS this invocation, which is what
    trips the timer-failure alert. ``partial`` and ``unchecked`` need a human
    but are not failures, so they log at WARNING. Only the counts are logged.

    Hourly re-alerting: a row this sweep WRITES (a full refund reconciled,
    whether cleanly or as ``needs_review``) flips its PaymentTransaction from
    PAID to REFUNDED in the same call, so the query that selects rows to
    check (``status=PAID``) never selects it again — it alerts once, not
    once an hour. A row left ``needs_review`` WITHOUT a write (an unresolved
    sibling payment, an active checkout-creation claim) stays PAID and is
    re-selected — and, with an hourly cadence and a 30-day window that mostly
    empties in one pass, re-flagged on every run until staff resolve it, i.e.
    up to 24x/day rather than the old 1x/day. That is unchanged in kind
    (the daily timer already re-flagged it every day) and is the intended
    behaviour, not a bug: an unresolved row is supposed to keep alerting
    until someone looks at it.

    Contract: ai-memory-hub/policies/sumup-tier2-refund-automation-contract.md
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("SumUpReconciliation: timer past due at %s", ts)
    logging.info("SumUpReconciliation: starting at %s", ts)
    # The Django side plans its sweep against a 100 s deadline that reserves
    # the worst case of its SumUp reads and post-commit emails
    # (crush_lu/api_admin_sumup.py). That is a plan, not a bound: a SumUp call
    # slower than its timeouts assume, or a slow wallet tail after a write, can
    # run past 110 s. The timeout then fails this invocation, which alerts; the
    # Django view still finishes and stores its cursor.
    response = _call_admin_endpoint(
        "SumUpReconciliation",
        "DJANGO_SUMUP_RECONCILIATION_URL",
        timeout=110,
        dormant_if_unset=True,
    )
    _check_sumup_reconciliation_counters(response)


@app.function_name(name="PremiumLapseSweep")
@app.timer_trigger(
    # Hourly at :14. Clear of invites (:x0), and of campaigns (:x2/:x7): the
    # :12 tick's 110 s tail ends by :13:50 and this call's own 60 s timeout
    # ends by :15, before the :17 tick. Touches SLA (:15) at most at its start;
    # both are short, independent HTTP calls.
    schedule="0 14 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def premium_lapse_sweep(timer: func.TimerRequest) -> None:
    """End Premium memberships whose paid period, plus grace, is over.

    Entitlement is already read lazily on the Django side, so this only moves
    the row to cancelled and releases the coach. Hourly so a lapsed member's
    coach is freed within the hour; cheap when nothing is due (one query).
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("PremiumLapseSweep: timer past due at %s", ts)
    logging.info("PremiumLapseSweep: starting at %s", ts)
    _call_admin_endpoint(
        "PremiumLapseSweep",
        "DJANGO_PREMIUM_LAPSE_SWEEP_URL",
        dormant_if_unset=True,
    )


@app.function_name(name="SwipeCampaignMessages")
@app.timer_trigger(
    # Hourly at :40. Clear of event reminders (:35), lead reminders (:45) and
    # campaigns (:x2/:x7): the :37 tick's tail ends by :38:50, and this call's
    # 110 s timeout ends by :41:50, before the :42 tick.
    schedule="0 40 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def swipe_campaign_messages(timer: func.TimerRequest) -> None:
    """Send the due messages of the running past-event swipe campaign.

    One bounded batch per call (75 s budget on the Django side); the next
    hour continues. Does nothing unless a campaign is switched on and inside
    its window, so it is safe to leave running all year.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("SwipeCampaignMessages: timer past due at %s", ts)
    logging.info("SwipeCampaignMessages: starting at %s", ts)
    _call_admin_endpoint(
        "SwipeCampaignMessages",
        "DJANGO_SWIPE_CAMPAIGN_URL",
        timeout=110,
        dormant_if_unset=True,
    )


@app.function_name(name="MaxLookingDeletions")
@app.timer_trigger(
    schedule="30 */5 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def maxlooking_deletions(timer: func.TimerRequest) -> None:
    """Retry due private photo removals, including interrupted uploads."""
    if timer.past_due:
        logging.warning("MaxLookingDeletions: timer past due")
    _call_admin_endpoint(
        "MaxLookingDeletions",
        "DJANGO_MAXLOOKING_DELETIONS_URL",
        timeout=110,
        dormant_if_unset=True,
    )


@app.function_name(name="AbandonedCheckoutSweep")
@app.timer_trigger(
    # Every 10 minutes at :x9. Clear of invites (:x0), campaigns (:x2/:x7,
    # whose 110 s tail ends by :x8:50 / :x3:50), echo :05, the lapse sweep :14,
    # SLA :15, recaps :25, SumUp :34, reminders :35, lead reminders :45 and
    # feedback :55. The :39 run's 60 s timeout ends as the swipe campaign
    # (:40) starts; both are short, independent HTTP calls.
    schedule="0 9/10 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def abandoned_checkout_sweep(timer: func.TimerRequest) -> None:
    """Remind, then release, unpaid event seats whose Mollie checkout was left.

    A member who opens the payment page and leaves keeps a "pending" seat.
    About 15 minutes after the checkout they get one "finish your payment"
    email; about 30 minutes after it (and 15 after the email) the seat goes
    back to the pool and the waitlist. Every 10 minutes so the seat is freed
    close to that mark; cheap when nothing is due (one query). Ships dormant
    until DJANGO_ABANDONED_CHECKOUT_SWEEP_URL is set after the slot swap.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("AbandonedCheckoutSweep: timer past due at %s", ts)
    logging.info("AbandonedCheckoutSweep: starting at %s", ts)
    _call_admin_endpoint(
        "AbandonedCheckoutSweep",
        "DJANGO_ABANDONED_CHECKOUT_SWEEP_URL",
        dormant_if_unset=True,
    )


@app.function_name(name="BookingNoticeDispatch")
@app.timer_trigger(
    # Every 2 minutes at second 30. The other jobs start at second 0, so it
    # never starts together with one; overlap with a long run is harmless
    # (separate HTTP calls, rows claimed with skip_locked and a lease).
    schedule="30 */2 * * * *",
    arg_name="timer",
    run_on_startup=False,
    use_monitor=True,
)
def booking_notice_dispatch(timer: func.TimerRequest) -> None:
    """Deliver due booking emails and pushes from the durable outbox.

    Registration, payment, promotion and cancellation notices are written as
    rows with the booking change and delivered here, with backoff and a
    terminal failed state. One cheap query when nothing is due. Ships dormant
    until DJANGO_BOOKING_NOTICE_DISPATCH_URL is set after the slot swap.
    """
    ts = datetime.utcnow().isoformat()
    if timer.past_due:
        logging.warning("BookingNoticeDispatch: timer past due at %s", ts)
    logging.info("BookingNoticeDispatch: starting at %s", ts)
    _call_admin_endpoint(
        "BookingNoticeDispatch",
        "DJANGO_BOOKING_NOTICE_DISPATCH_URL",
        # A slow provider can hold the last send past the 40 s budget.
        timeout=110,
        dormant_if_unset=True,
    )


_SUMUP_FLAG = "SUMUP_RECONCILIATION_ENABLED"

_SUMUP_COUNTERS = (
    "in_window",
    "checked",
    "reconciled",
    "needs_review",
    "partial",
    "errors",
    "unchecked",
)


def _check_sumup_reconciliation_counters(response) -> None:
    """Fail the invocation when the sweep reported errors.

    Logs the counters only — never the rest of the body.
    """
    if response is None:
        return  # a gate on this side skipped the call; already logged
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code != 202:
        # The only other success the endpoint sends is its flag-off skip,
        # exactly {"skipped": true, "reason": "SUMUP_RECONCILIATION_ENABLED is
        # off"} (crush_lu/api_admin_sumup.py). Other endpoints answer the same
        # shape for THEIR flag (api_admin_campaigns: CAMPAIGN_DISPATCH_ENABLED),
        # so the reason must name this one — a URL pointed at the wrong
        # endpoint must not read as a quiet skip. Anything else (a 204, an HTML
        # page from a proxy, a changed contract) fails too.
        if (
            isinstance(body, dict)
            and set(body) == {"skipped", "reason"}
            and body["skipped"] is True
            and isinstance(body["reason"], str)
            and _SUMUP_FLAG in body["reason"]
        ):
            return
        raise RuntimeError(
            f"SumUpReconciliation: unexpected {response.status_code} response "
            "— neither the 202 counters nor the flag-off skip"
        )
    if not isinstance(body, dict) or not all(
        isinstance(body.get(key), int) for key in _SUMUP_COUNTERS
    ):
        raise RuntimeError(
            "SumUpReconciliation: 202 without the expected counters "
            f"({', '.join(_SUMUP_COUNTERS)}) — cannot tell whether the sweep ran"
        )
    counts = {key: body[key] for key in _SUMUP_COUNTERS}
    summary = " ".join(f"{key}={value}" for key, value in counts.items())
    # needs_review is folded into errors on the Django side; both are
    # checked so the alert fires even if that ever changes.
    if counts["errors"] > 0 or counts["needs_review"] > 0:
        logging.error("SumUpReconciliation: sweep reported errors — %s", summary)
        # No list of what an error can be: the Django side counts several
        # kinds under one counter — among them a refund that WAS committed
        # and whose on_commit callback then raised — and the counters cannot
        # tell them apart. The web app's reconcile_sumup_payments command
        # logs the cause of each one, naming the payment or checkout.
        raise RuntimeError(
            f"SumUpReconciliation: {counts['errors']} row(s) reported as errors, "
            f"{counts['needs_review']} need manual review (per-row details in "
            f"the web app's reconcile_sumup_payments log) — {summary}"
        )
    if counts["unchecked"] > 0 or counts["partial"] > 0:
        logging.warning(
            "SumUpReconciliation: needs attention (unchecked rows wait for a "
            "later run; partial refunds need a human) — %s",
            summary,
        )
    else:
        logging.info("SumUpReconciliation: %s", summary)
