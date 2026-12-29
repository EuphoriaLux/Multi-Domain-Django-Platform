"""Deliver queued funnel conversions (services/funnel_events.py, audit A17).

Claimed here, in a tag on full pages and on the registration success partial,
and never in a context processor: those run on every render, including HTMX
partials that would consume the queue and print nothing. The claimed events
are deleted by ``FunnelDeliveryMiddleware`` once the response is built, so a
page that fails after this tag rendered keeps them for the next page.

Each conversion goes to GA4 and, where it has a Meta counterpart, to the Meta
Pixel, from the same queued entry: Meta now hears about a purchase only when
the payment is PAID (not when the registration page renders), and about a
sign-up when the account exists. ``META_EVENTS`` is the mapping.
"""

import json

from django import template
from django.middleware.csp import get_nonce
from django.utils.safestring import mark_safe

from azureproject.templatetags.analytics import (
    _json_default,
    _on_private_url,
    _tracking_suppressed,
    fb_track_js,
)
from crush_lu.services import funnel_events as funnel

register = template.Library()


def _js(value):
    """JSON for inline script: no ``</script>`` can close the tag early."""
    return (
        json.dumps(value, default=_json_default)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


# GA4 funnel event -> Meta standard event. Conversions with no Meta meaning
# (login, refund, attendance, ...) stay GA4-only. Refunds are not sent: Meta has
# no refund event, and a Purchase is only ever sent for money actually PAID.
META_EVENTS = {
    "sign_up": "CompleteRegistration",
    "event_application": "SubmitApplication",
    "join_waitlist": "Lead",
    "event_registration": "Schedule",
    "purchase": "Purchase",
}


def _meta_event(entry):
    """``(name, params, event_id)`` for the Meta Pixel, or None.

    ``event_id`` is what a future Conversions API sender must reuse so Meta
    counts the browser and the server copy once: the transaction reference for
    a purchase, the outbox entry ID otherwise.
    """
    name = META_EVENTS.get(entry["name"])
    if name is None:
        return None
    params = entry.get("params", {})
    meta = {}
    if name == "Purchase":
        item = (params.get("items") or [{}])[0]
        if item.get("item_category") not in ("event", "premium"):
            # Donations and the founders' campaign are support, not a sale.
            name = "Donate"
        meta = {
            "value": params.get("value", 0),
            "currency": params.get("currency", "EUR"),
        }
        if item.get("item_id"):
            meta.update(content_ids=[item["item_id"]], content_type="product")
        reference = params.get("transaction_id") or entry.get("eid", "")
        event_id = f"{name.lower()}:{reference}"
    else:
        if params.get("event_id"):
            meta = {
                "content_ids": [f"event-{params['event_id']}"],
                "content_type": "product",
            }
        if name == "CompleteRegistration":
            meta = {"status": True}
        event_id = f"{entry['name']}:{entry.get('eid', '')}"
    return name, meta, event_id


# Each event fires at most once per browser even if this page is shown again
# from the service-worker cache: the event ID is remembered in localStorage.
# Where storage is unavailable the event still fires (the server already sent
# it only once).
_GUARDED = (
    "<script{nonce}>(function(){{var k={key};"
    "try{{if(localStorage.getItem(k))return;localStorage.setItem(k,'1')}}"
    "catch(e){{}}"
    "{body}}})();</script>"
)
_GA4 = "if(typeof gtag==='function')gtag('event',{name},{params});"


@register.simple_tag(takes_context=True)
def funnel_events(context):
    """Emit every conversion queued for the current member, once.

    The same gates as the ``ga4_event`` / ``fb_event`` tags: nothing on iOS,
    GA4 only with a GA4 property (Consent Mode in the page's gtag setup), Meta
    only with a Pixel ID and marketing consent, and the CSP nonce.
    """
    request = context.get("request")
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return ""
    # No Pixel on these pages: keep the events for the member's next page.
    if _on_private_url(context):
        return ""
    entries = funnel.claim(request, user.pk)
    if not entries or _tracking_suppressed(context):
        return ""
    has_ga4 = bool(context.get("GOOGLE_ANALYTICS_GTAG_PROPERTY_ID"))
    has_pixel = bool(context.get("FACEBOOK_PIXEL_ID"))
    if not (has_ga4 or has_pixel):
        return ""
    nonce = get_nonce(request) if request else None
    nonce_attr = f' nonce="{nonce}"' if nonce is not None else ""
    scripts = []
    for entry in entries:
        body = ""
        if has_ga4:
            body += _GA4.format(
                name=_js(entry["name"]), params=_js(entry.get("params", {}))
            )
        meta = _meta_event(entry) if has_pixel else None
        if meta is not None:
            name, params, event_id = meta
            body += fb_track_js(
                request, _js(["track", name, params, {"eventID": event_id}])
            )
        if body:
            scripts.append(
                _GUARDED.format(
                    nonce=nonce_attr,
                    key=_js(f"crush-fe:{entry.get('eid', '')}"),
                    body=body,
                )
            )
    return mark_safe("".join(scripts))
