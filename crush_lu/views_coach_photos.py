"""
Coach Photo Review views for Crush.lu.

Member-card deck for coaches: every photo of a member waiting for review is
decided on one card and submitted once (approve, request a replacement, or
flag a fake profile).
"""

import hashlib
import json
import logging
from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from crush_lu.decorators import coach_required
from crush_lu.models import CrushProfile
from crush_lu.photo_review_reasons import (
    PHOTO_REVISION_REASON_CHOICES,
    PHOTO_REVISION_REASONS,
)
from crush_lu.services.call_invites import current_invite, guided_invite_needs_review
from crush_lu.services.photo_framing import (
    DEFAULT_FOCUS,
    PhotoFramingError,
    clear_focus,
    get_focus,
    set_focus,
)
from crush_lu.services.photo_order import (
    PhotoOrderError,
    can_become_main,
    swap_photo_slots,
)
from crush_lu.services.photo_polish import (
    PhotoPolishError,
    approve_all_unflagged_photos,
    approve_and_make_main,
    polish_member_photo,
)
from crush_lu.services.photo_publication import PHOTO_FIELDS, get_published_key
from crush_lu.services.photo_review import (
    _photo_slot_labels,
    get_photo_review_queue,
    PhotoReviewError,
    submit_member_review,
    undo_last_photo_review,
)
from crush_lu.services.verification_claim import claim_state

logger = logging.getLogger(__name__)


@coach_required
@require_GET
def coach_photo_review_deck(request):
    """
    Render the coach swipe deck for fast photo review.
    Initial cards are injected directly into the template context for immediate render.
    """
    scope = request.GET.get("scope", "all")
    if scope not in ("all", "connect"):
        return HttpResponseBadRequest(_("Invalid review queue."))
    # Only the member app goes on by address; the page's script asks for more.
    cursor = request.GET.get("cursor", "")[:1024]
    try:
        cards, total_waiting = get_photo_review_queue(
            request.coach, cursor=cursor, scope=scope
        )
    except PhotoReviewError:
        cards, total_waiting = get_photo_review_queue(request.coach, scope=scope)
    context = {
        "coach": request.coach,
        "initial_cards": cards,
        "total_waiting": total_waiting,
        "scope": scope,
        "photo_review_reason_choices": [
            ("fake_profile", _("Fake or Suspicious Profile")),
            *PHOTO_REVISION_REASON_CHOICES,
        ],
    }
    return TemplateResponse(request, "crush_lu/coach_photo_review.html", context)


@coach_required
@require_POST
def coach_photo_review_decide(request):
    """
    Submit a member card: ``{"profile_id", "decisions": [{"photo_field",
    "photo_key", "decision", "reason", "notes"}, ...]}``, one entry per
    reviewed photo. A single-photo payload (``decision``, ``photo_key``,
    ``photo_field`` at the top level) is still accepted.
    Skipping is client-side only and never reaches this endpoint.
    Accepts JSON body or multipart/form-data.
    """
    try:
        if request.content_type == "application/json":
            data = json.loads(request.body.decode("utf-8"))
        else:
            data = request.POST

        if not isinstance(data, dict):
            raise ValueError
        profile_id = int(data.get("profile_id"))
        decisions = data.get("decisions")
        if decisions is None:
            for field in ("decision", "reason", "notes", "photo_key", "photo_field"):
                if not isinstance(data.get(field, ""), str):
                    raise ValueError
            decisions = [
                {
                    field: data.get(field, default)
                    for field, default in (
                        ("decision", ""),
                        ("reason", ""),
                        ("notes", ""),
                        ("photo_key", ""),
                        ("photo_field", "photo_1"),
                    )
                }
            ]
    except (ValueError, TypeError, json.JSONDecodeError):
        return JsonResponse(
            {"success": False, "error": _("Invalid request payload")}, status=400
        )

    try:
        result = submit_member_review(
            request.coach, profile_id, decisions, request=request
        )
        if len(decisions) == 1:
            # Single-photo callers read the decision back at the top level.
            result["decision"] = decisions[0]["decision"].strip().lower()
            result["new_status"] = next(iter(result["decisions"].values()))
        return JsonResponse(result)
    except PhotoReviewError as exc:
        return JsonResponse({"success": False, "error": exc.message}, status=exc.status)
    except Exception:
        logger.exception(
            "Error processing photo review decision for profile %s", profile_id
        )
        return JsonResponse(
            {
                "success": False,
                "error": _("Could not save the review. Please try again."),
            },
            status=500,
        )


@coach_required
@require_POST
def coach_photo_review_undo(request):
    """Undo the last photo review decision made by this coach."""
    try:
        data = (
            (json.loads(request.body) if request.body else {})
            if request.content_type == "application/json"
            else request.POST
        )
        if not isinstance(data, dict):
            raise ValueError
        log_id = int(data["log_id"]) if "log_id" in data else None
    except (ValueError, TypeError):
        return JsonResponse(
            {"success": False, "error": _("Invalid request payload")}, status=400
        )
    try:
        result = undo_last_photo_review(request.coach, log_id=log_id, request=request)
        status_code = 200 if result.get("success") else 400
        return JsonResponse(result, status=status_code)
    except PhotoReviewError as exc:
        return JsonResponse({"success": False, "error": exc.message}, status=exc.status)
    except Exception:
        logger.exception("Error undoing photo review for coach %s", request.coach.id)
        return JsonResponse(
            {
                "success": False,
                "error": _("Could not undo the review. Please try again."),
            },
            status=500,
        )


@coach_required
@require_GET
def coach_photo_review_more(request):
    """Load the next batch of cards for endless swipe review."""
    cursor = request.GET.get("cursor", "")
    scope = request.GET.get("scope", "all")
    if scope not in ("all", "connect"):
        return JsonResponse({"error": _("Invalid review queue.")}, status=400)
    if len(cursor) > 1024:
        return JsonResponse({"error": _("Invalid request payload")}, status=400)
    try:
        cards, total_waiting = get_photo_review_queue(
            request.coach, cursor=cursor, scope=scope
        )
    except PhotoReviewError as exc:
        return JsonResponse({"error": exc.message}, status=exc.status)
    return JsonResponse({"cards": cards, "total_waiting": total_waiting})


def _photo_cache_url(user_id: int, photo_field: str, photo_key: str) -> str:
    base = reverse(
        "crush_lu:serve_profile_photo",
        kwargs={"user_id": user_id, "photo_field": photo_field},
    )
    digest = hashlib.sha256(photo_key.encode("utf-8")).hexdigest()[:10]
    return f"{base}?v={digest}"


def build_member_photo_slots(profile: CrushProfile) -> list[dict]:
    """Build normalized per-slot photo metadata shared by Studio and Workspace."""
    labels = _photo_slot_labels()
    keys = {field: getattr(profile, field).name or "" for field in PHOTO_FIELDS}
    slots = []
    for index, photo_field in enumerate(PHOTO_FIELDS):
        photo = getattr(profile, photo_field)
        if not photo or not photo.name:
            continue
        focus = get_focus(profile, photo.name)
        fx, fy = focus or DEFAULT_FOCUS
        published = get_published_key(profile, photo_field)
        review_status = profile.get_photo_field_review_status(photo_field)
        previous = PHOTO_FIELDS[index - 1] if index else ""
        slots.append(
            {
                "field": photo_field,
                "label": labels[photo_field],
                "url": _photo_cache_url(profile.user_id, photo_field, photo.name),
                "photo_key": photo.name,
                "focus_x": fx,
                "focus_y": fy,
                "has_focus": bool(focus),
                "focus_style": f"object-position: {fx}% {fy}%" if focus else "",
                "review_status": review_status,
                "is_approved": review_status == "approved",
                "is_pending": review_status == "pending",
                "is_main": photo_field == "photo_1",
                # Members still see an earlier approved photo in this slot.
                "is_replacement": bool(published and published != photo.name),
                "can_become_main": can_become_main(profile, photo_field),
                "previous_field": previous,
                "previous_key": keys.get(previous, ""),
            }
        )
    return slots


def _safe_photo_redirect(request, user_id: int):
    next_url = (request.POST.get("next") or "").strip()
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    base = reverse("crush_lu:coach_member_photos", kwargs={"user_id": user_id})
    if request.POST.get("from") == "verify" or request.GET.get("from") == "verify":
        return redirect(f"{base}?from=verify")
    return redirect(base)


@coach_required
@require_GET
def coach_member_photos(request, user_id):
    """Coach page to set the point of each photo that every crop keeps.

    Frames the live upload: the file the coach sees. Any active coach may
    frame any member, as on the member overview.
    Spec: ai-memory-hub/specs/2026-10-13-crush-photo-framing.md
    """
    profile = get_object_or_404(
        CrushProfile.objects.select_related("user").prefetch_related(
            "published_photos",
            "photo_framings",
            "photo_review_states",
            "qualities",
            "defects",
            "sought_qualities",
        ),
        user_id=user_id,
    )
    slots = build_member_photo_slots(profile)
    keys = {field: getattr(profile, field).name or "" for field in PHOTO_FIELDS}
    is_unverified = profile.verification_status != "verified"
    from_verify = request.GET.get("from") == "verify"
    return TemplateResponse(
        request,
        "crush_lu/coach_member_photos.html",
        {
            "member": profile.user,
            "profile": profile,
            "slots": slots,
            "main_slot": slots[0] if slots else None,
            "main_key": keys["photo_1"],
            # A new main photo drops the in-person badge, which names a file.
            "main_is_verified": profile.is_photo_verified,
            "from_verify": from_verify,
            "is_unverified": is_unverified,
            "pending_slot_count": sum(1 for s in slots if s["is_pending"]),
            "verify_workspace_url": reverse(
                "crush_lu:coach_verify_workspace", kwargs={"profile_id": profile.pk}
            ),
            "qualities": list(profile.qualities.all()),
            "defects": list(profile.defects.all()),
            "sought_qualities": list(profile.sought_qualities.all()),
        },
    )


def _wants_json(request) -> bool:
    accept = request.headers.get("Accept") or ""
    return (
        "application/json" in accept
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )


def _photo_state_payload(profile_id: int, *, message: str = "") -> dict:
    profile = (
        CrushProfile.objects.select_related("user")
        .prefetch_related("published_photos", "photo_framings", "photo_review_states")
        .get(pk=profile_id)
    )
    slots = build_member_photo_slots(profile)
    return {
        "success": True,
        "message": str(message),
        "slots": slots,
        "slots_by_field": {s["field"]: s for s in slots},
        "main_slot": slots[0] if slots else None,
        "main_key": getattr(profile.photo_1, "name", "") or "",
        "main_is_verified": profile.is_photo_verified,
        "pending_slot_count": sum(1 for s in slots if s["is_pending"]),
        "all_photos_approved": bool(slots) and all(s["is_approved"] for s in slots),
        "photo_review_status_display": str(profile.get_photo_review_status_display()),
    }


def _photo_error_response(request, user_id: int, exc):
    if _wants_json(request):
        return JsonResponse(
            {"success": False, "error": str(exc.message)},
            status=getattr(exc, "status", 400),
        )
    messages.error(request, exc.message)
    return _safe_photo_redirect(request, user_id)


def _photo_success_response(request, profile_id: int, user_id: int, message: str):
    if _wants_json(request):
        return JsonResponse(_photo_state_payload(profile_id, message=message))
    messages.success(request, message)
    return _safe_photo_redirect(request, user_id)


@coach_required
@require_POST
def coach_member_photo_swap(request, user_id):
    """Swap two of a member's photo slots (``photo_field``/``photo_key`` with
    ``target_field``/``target_key``), most often to choose the main photo.
    Verified members are told; unverified candidates are NOT emailed mid-review."""
    profile = get_object_or_404(CrushProfile, user_id=user_id)
    try:
        swap = swap_photo_slots(
            request.coach,
            profile,
            request.POST.get("photo_field", ""),
            request.POST.get("target_field", ""),
            request.POST.get("photo_key", ""),
            request.POST.get("target_key", ""),
            request=request,
        )
    except PhotoOrderError as exc:
        return _photo_error_response(request, user_id, exc)
    if profile.verification_status == "verified":
        if swap.changed_main_photo:
            message = _("Main photo changed. %(name)s has been told.") % {
                "name": profile.display_name
            }
        else:
            message = _("Photo order changed. %(name)s has been told.") % {
                "name": profile.display_name
            }
    else:
        if swap.changed_main_photo:
            message = _(
                "Main photo updated (no email sent while verification is in progress)."
            )
        else:
            message = _(
                "Photo order updated (no email sent while verification is in progress)."
            )
    return _photo_success_response(request, profile.pk, user_id, message)


def _stale_photos():
    return PhotoReviewError(
        _("These photos changed since the page loaded. Reload and try again.")
    )


def _pending_decisions(profile, data):
    """Require the complete set of pending files the coach actually saw."""
    decisions = []
    for field in PHOTO_FIELDS:
        key = getattr(profile, field).name
        pending = key and profile.get_photo_field_review_status(field) == "pending"
        posted_key = data.get(f"{field}_key", "")
        decision = data.get(f"{field}_decision", "")
        if not pending and not posted_key and not decision:
            continue
        if not pending or posted_key != key:
            raise _stale_photos()
        reason = data.get(f"{field}_reason", "") if decision == "needs_revision" else ""
        if decision not in ("approved", "needs_revision") or (
            decision == "needs_revision" and reason not in PHOTO_REVISION_REASONS
        ):
            raise PhotoReviewError(
                _(
                    "Choose a decision for each photo and a reason for each replacement."
                ),
                400,
            )
        decisions.append(
            {
                "photo_field": field,
                "photo_key": posted_key,
                "decision": decision,
                "reason": reason,
            }
        )
    if not decisions:
        raise _stale_photos()
    return decisions


@coach_required
@require_POST
def coach_verify_photos(request, profile_id):
    """Save one review batch and send at most one replacement notice on commit."""
    workspace = reverse("crush_lu:coach_verify_workspace", args=[profile_id])
    try:
        with transaction.atomic():
            profile = get_object_or_404(
                CrushProfile.objects.select_for_update(), pk=profile_id
            )
            if profile.verification_status not in ("pending", "incomplete"):
                raise PhotoReviewError(_("Profile not available for review."), 403)
            claim = claim_state(request.coach, profile)
            if not claim.mine:
                raise PhotoReviewError(
                    _("Take this member before reviewing photos."), 403
                )
            decisions = _pending_decisions(profile, request.POST)
            submit_member_review(request.coach, profile.pk, decisions, request=request)
            profile.refresh_from_db()
            needs_review = guided_invite_needs_review(
                profile, current_invite(claim.submission)
            )
    except PhotoReviewError as exc:
        messages.error(request, exc.message)
        return redirect(f"{workspace}#photos")

    messages.success(request, _("Photo review saved."))
    return redirect(f"{workspace}#photos" if needs_review else f"{workspace}#schedule")


@coach_required
@require_POST
def coach_member_photo_approve(request, user_id):
    """Silently approve one photo (and optionally make it main) or all pending
    photos during coach verification / framing."""
    profile = get_object_or_404(CrushProfile, user_id=user_id)
    mode = (request.POST.get("mode") or "").strip().lower()
    if mode == "all":
        if any(
            request.POST.get(f"{field}_key", "") != (getattr(profile, field).name or "")
            for field in PHOTO_FIELDS
        ):
            return _photo_error_response(request, user_id, _stale_photos())
        try:
            approved = approve_all_unflagged_photos(
                request.coach, profile, request=request
            )
        except PhotoPolishError as exc:
            return _photo_error_response(request, user_id, exc)
        if approved:
            msg = _("All pending photos approved (no email sent to member).")
            return _photo_success_response(request, profile.pk, user_id, msg)
        msg = _("All unflagged photos are already approved.")
        if _wants_json(request):
            return JsonResponse(_photo_state_payload(profile.pk, message=msg))
        messages.info(request, msg)
        return _safe_photo_redirect(request, user_id)

    photo_field = request.POST.get("photo_field", "")
    photo_key = request.POST.get("photo_key", "")
    make_main = request.POST.get("make_main") == "1"
    main_key = getattr(profile.photo_1, "name", "") or ""
    try:
        if make_main:
            approve_and_make_main(
                request.coach,
                profile.pk,
                photo_field,
                photo_key,
                main_key,
                request=request,
            )
            msg = _("Photo approved and set as main photo (no email sent).")
        else:
            submit_member_review(
                request.coach,
                profile.pk,
                [
                    {
                        "photo_field": photo_field,
                        "photo_key": photo_key,
                        "decision": "approved",
                    }
                ],
                request=request,
                suppress_member_notice=True,
            )
            msg = _("Photo approved (no email sent).")
    except (PhotoPolishError, PhotoReviewError) as exc:
        return _photo_error_response(request, user_id, exc)
    return _photo_success_response(request, profile.pk, user_id, msg)


@coach_required
@require_POST
def coach_member_photo_polish(request, user_id):
    """Rotate or auto-enhance a member photo without losing review/framing."""
    profile = get_object_or_404(CrushProfile, user_id=user_id)
    photo_field = request.POST.get("photo_field", "")
    photo_key = request.POST.get("photo_key", "")
    operation = request.POST.get("operation", "")
    try:
        polish_member_photo(request.coach, profile, photo_field, photo_key, operation)
    except PhotoPolishError as exc:
        return _photo_error_response(request, user_id, exc)
    labels = {
        "rotate_right": _("Photo rotated right."),
        "rotate_left": _("Photo rotated left."),
        "auto_enhance": _("Lighting and contrast enhanced."),
    }
    return _photo_success_response(
        request, profile.pk, user_id, labels.get(operation, _("Photo updated."))
    )


@coach_required
@require_POST
def coach_member_photo_focus(request, user_id):
    """Save or reset one photo's focus point: ``{"photo_field", "photo_key",
    "focus_x", "focus_y"}`` in percent, or ``{"photo_field", "photo_key",
    "reset": true}``. Refused (409) when the photo changed since the page
    loaded."""
    try:
        data = json.loads(request.body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        photo_field = data.get("photo_field", "")
        photo_key = data.get("photo_key", "")
        if not isinstance(photo_field, str) or not isinstance(photo_key, str):
            raise ValueError
    except (ValueError, UnicodeDecodeError):
        return JsonResponse(
            {"success": False, "error": _("Invalid request payload")}, status=400
        )
    profile = get_object_or_404(CrushProfile, user_id=user_id)
    try:
        if data.get("reset") is True:
            clear_focus(profile, photo_field, photo_key)
            focus_x, focus_y = DEFAULT_FOCUS
        else:
            focus_x, focus_y = set_focus(
                request.coach,
                profile,
                photo_field,
                photo_key,
                data.get("focus_x"),
                data.get("focus_y"),
            )
    except PhotoFramingError as exc:
        return JsonResponse({"success": False, "error": exc.message}, status=exc.status)
    logger.info(
        "Coach %s %s the focus of profile %s %s",
        request.coach.pk,
        "reset" if data.get("reset") is True else "set",
        profile.pk,
        photo_field,
    )
    return JsonResponse(
        {
            "success": True,
            "focus_x": focus_x,
            "focus_y": focus_y,
            "has_focus": data.get("reset") is not True,
        }
    )
