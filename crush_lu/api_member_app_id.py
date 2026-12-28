"""Crush ID and the member's own profile in the member app: ``/api/app/v1/id/``.

The website's Crush ID page and profile editor as data. What the status, the
checks and the next step say, who may edit which section and what a photo or a
choice must look like is decided by the functions behind those pages
(``views_crush_id``, ``views``, ``views_profile``).

Joining, the Connect profile, "My data" and the account are described by the
server, see ``api_member_app_screens``.
"""

import zlib
from itertools import groupby

from django.http import Http404, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .api_member_app import (
    _error,
    _open_page,
    _refused,
    member_app_api,
    member_get,
    member_post,
    signed_in,
)
from .api_member_app_connect import _badge_json, _photo_json
from .models import CrushProfile


def _date(moment):
    if moment is None:
        return ""
    return date_format(timezone.localtime(moment), "SHORT_DATE_FORMAT")


def _joined(*parts):
    return " · ".join(str(part) for part in parts if part)


def _action(label, path):
    return {"button": str(label), "path": path}


# --------------------------------------------------------------------------
# Crush ID
# --------------------------------------------------------------------------


def _check_json(row, next_step):
    """One row of ``crush_id/_verification_checks.html``."""
    events = reverse("crush_lu:event_list")
    text, action = "", None
    if row["key"] != "met":
        if row["complete"]:
            text = _joined(row["detail"], _date(row["date"]))
    elif row["complete"]:
        text = _("A Crush Coach met you at an event.")
        text = f"{text} {_date(row['date'])}".strip()
    elif not next_step or next_step[2] != events:
        # Otherwise the next step above already says so.
        text = _("Check in with a coach at a Crush.lu event to earn the gold badge.")
        action = _action(_("Browse events"), events)
    return {
        "key": row["key"],
        "title": row["title"],
        "complete": row["complete"],
        "text": text,
        "action": action,
    }


def _unlock_json(unlock):
    """The card "Unlock Crush Connect" (``crush_id/_unlock_connect.html``)."""
    if not unlock:
        return None
    titles = {
        "visible": _("Part 1 · Become visible in Connect"),
        "week": _("Part 2 · Open Connect Week"),
    }
    milestones = {
        "visible": (
            _("You're visible in Connect. Verified members can be suggested to you.")
            if unlock["visible"]
            else _("Milestone: you're visible in Connect")
        ),
        "week": _("Connect Week: up to 2 new profiles a day"),
    }
    reached = {"visible": unlock["visible"], "week": unlock["is_complete"]}
    trust = unlock["trust_status"]
    return {
        "done": unlock["completed_count"],
        "total": unlock["total_count"],
        "complete": unlock["is_complete"],
        "trust": trust
        and {"title": str(trust["label"]), "text": str(trust["explanation"])},
        "parts": [
            {
                "title": titles[part["name"]],
                "steps": [
                    {
                        "title": str(step["title"]),
                        "text": "" if step["complete"] else str(step["description"]),
                        "complete": step["complete"],
                        "action": (
                            _action(step["cta_label"], step["cta_url"])
                            if step["is_next"]
                            else None
                        ),
                    }
                    for step in part["steps"]
                ],
                "milestone": milestones[part["name"]],
                "reached": reached[part["name"]],
            }
            for part in unlock["parts"]
        ],
    }


def _editable(profile):
    """What the member may change in the app: "all", "photos" or None."""
    from .views import profile_edit_blocker

    if profile_edit_blocker(profile) is None and profile.is_approved:
        return "all"
    return "photos" if profile_edit_blocker(profile, "photos") is None else None


@member_get
def crush_id(request):
    from .views_crush_id import crush_id_state

    state = crush_id_state(request)
    profile, next_step = state["crush_profile"], state["next_step"]
    badge = state["public_badge"]
    method, coach = state["verification_method_label"], state["premium_coach_name"]
    return JsonResponse(
        {
            "verified": state["level"] >= 2,
            "title": state["status_title"],
            "verifiedBy": (
                _joined(
                    _("Verified by: %(method)s") % {"method": method},
                    _date(profile.approved_at),
                )
                if method
                else None
            ),
            "phoneConfirmed": profile.phone_verified if profile else None,
            "nextStep": next_step
            and {
                "title": next_step[0],
                "text": next_step[1],
                **_action(next_step[3], next_step[2]),
            },
            "checks": [_check_json(row, next_step) for row in state["checks"]],
            "founder": state["is_founder"],
            "premium": (
                {
                    "title": _("You are Premium"),
                    "text": _joined(
                        coach and _("Your personal coach: %(name)s") % {"name": coach},
                        _("Your coach is on your dashboard."),
                    ),
                    "path": reverse("crush_lu:dashboard"),
                }
                if state["is_premium"]
                else None
            ),
            # A coach is showing them possible matches right now.
            "livePath": (
                reverse("crush_lu:member_live") if state["live_presentation"] else None
            ),
            "connect": _unlock_json(state["connect_unlock"]),
            # What other members see.
            "badge": badge
            and {
                "shown": _badge_json(profile),
                "text": badge["text"],
                "action": _action(*badge["action"]) if badge["action"] else None,
            },
            "editable": _editable(profile),
            "profilePath": reverse("crush_lu:edit_profile"),
            "connectProfilePath": (
                reverse("crush_lu:crush_connect_profile_edit")
                if state["connect_onboarded"]
                else None
            ),
            "dataPath": reverse("crush_lu:crush_id_data"),
            "accountPath": reverse("crush_lu:crush_id_account"),
        }
    )


# --------------------------------------------------------------------------
# My profile
# --------------------------------------------------------------------------


def own_photo_json(request, profile, slot):
    """``partials/photo_card.html``: the photo, and what a coach said about it."""
    from .templatetags.crush_media import member_photo_review

    field = f"photo_{slot}"
    photo = _photo_json(request, profile, field)
    if photo:
        # A new photo has the same address, so the app would show the old one.
        name = getattr(profile, field).name
        photo["url"] += f"?v={zlib.crc32(name.encode()):08x}"
    review = member_photo_review({"request": request}, slot) if photo else None
    if review and review["state"] == "needs_replacement":
        review = {
            "replace": True,
            "title": _("Needs replacement: %(reason)s")
            % {"reason": review["reason_label"]},
            "text": str(review["advice"]),
            "note": (
                _("Other members still see your previous approved photo.")
                if review["held"]
                else _("Other members do not see this photo.")
            ),
        }
    elif review:
        review = {
            "replace": False,
            "title": _("In review"),
            "text": (
                _(
                    "Other members keep seeing your previous approved photo until a "
                    "coach approves this one."
                )
                if review["held"]
                else _("Other members will see this photo once a coach approves it.")
            ),
            "note": "",
        }
    return {"slot": slot, "photo": photo, "review": review}


def _options(choices):
    return [{"value": value, "label": str(label)} for value, label in choices if value]


def _group(label, choices):
    return {"label": str(label), "options": _options(choices)}


def identity_json(profile):
    """``partials/edit_event_identity.html``: the choices and what is chosen."""
    from .forms import CrushProfileEventIdentityForm as Form
    from .models import Trait
    from .views import _group_traits_by_category, _profile_autosave_values

    def traits(trait_type):
        return [
            _group(group["label"], [(t.pk, t.label) for t in group["traits"]])
            for group in _group_traits_by_category(
                list(Trait.objects.filter(trait_type=trait_type))
            )
        ]

    chosen = _profile_autosave_values(profile)
    interests = Form(instance=profile).fields["interests_new"].queryset
    return {
        "qualities": chosen["qualities_ids"],
        "defects": chosen["defects_ids"],
        "interests": chosen["interests_new"],
        "askMeAbout": chosen["ask_me_about"],
        "vibe": chosen["event_vibe"],
        "languages": chosen["event_languages"],
        "choices": {
            "qualities": traits("quality"),
            "defects": traits("defect"),
            "interests": [
                _group(label, [(item.pk, item.label) for item in items])
                for label, items in groupby(
                    interests, key=lambda item: item.get_category_display()
                )
            ],
            "vibes": _options(CrushProfile.EVENT_VIBE_CHOICES),
            "languages": _options(CrushProfile.EVENT_LANGUAGE_CHOICES),
        },
        "limits": {
            "traits": Form.MAX_TRAITS_PER_CATEGORY,
            "interests": Form.MAX_INTERESTS,
            "askMeAbout": Form.MAX_ASK_ME_ABOUT,
        },
    }


def _contact_json(profile):
    from .forms import CrushProfileForm

    choices = CrushProfileForm.LOCATION_CHOICES
    return {
        "phone": profile.phone_number or "",
        "phoneConfirmed": profile.phone_verified,
        "birthDate": (
            date_format(profile.date_of_birth, "SHORT_DATE_FORMAT")
            if profile.date_of_birth
            else ""
        ),
        "gender": str(profile.get_gender_display()) if profile.gender else "",
        "region": profile.location or "",
        "regions": [
            _group(label, [c for c in choices if c[0].startswith(prefix)])
            for prefix, label in (
                ("canton-", _("Luxembourg Cantons")),
                ("border-", _("Border Regions")),
            )
        ],
        "path": reverse("crush_lu:onboarding_phone"),
    }


def _own_profile(request, section):
    """``(profile, None)``, or ``(None, answer)`` with the page that comes
    first, as the website redirects."""
    from .views import profile_edit_blocker

    profile = CrushProfile.objects.filter(user=request.user).first()
    blocker = profile_edit_blocker(profile, section)
    if blocker is None and section != "photos" and not profile.is_approved:
        blocker = "crush_lu:create_profile", ""
    if blocker:
        url_name, message = blocker
        return None, _open_page(reverse(url_name), message)
    return profile, None


def _profile_with_photos(request):
    """The same for changing photos, which are also part of joining."""
    profile = CrushProfile.objects.filter(user=request.user).first()
    if profile and profile.verification_status == "incomplete":
        return profile, None
    return _own_profile(request, "photos")


@member_get
def profile(request):
    """Everything the member can change. A member who is not verified yet only
    has photos."""
    profile, answer = _own_profile(request, "photos")
    if answer:
        return answer
    everything = _editable(profile) == "all"
    return JsonResponse(
        {
            "photos": [own_photo_json(request, profile, slot) for slot in (1, 2, 3)],
            "missing": [
                {
                    "label": str(item["label"]),
                    "section": (
                        "event_identity"
                        if item["field"] == "event_languages"
                        else "contact"
                    ),
                }
                for item in (profile.get_missing_fields() if everything else ())
            ],
            "identity": identity_json(profile) if everything else None,
            "contact": _contact_json(profile) if everything else None,
            "privacy": (
                {
                    "fullName": profile.show_full_name,
                    "exactAge": profile.show_exact_age,
                }
                if everything
                else None
            ),
        }
    )


# The app's names for the fields of the website's forms, by section.
_FIELDS = {
    "event_identity": {
        "qualities": "qualities_ids",
        "defects": "defects_ids",
        "interests": "interests_new",
        "askMeAbout": "ask_me_about",
        "vibe": "event_vibe",
        "languages": "event_languages",
    },
    "contact": {"region": "location"},
    "privacy": {"fullName": "show_full_name", "exactAge": "show_exact_age"},
}


def _form_value(field, value):
    # The page posts the traits as "1,2,3".
    if field in ("qualities_ids", "defects_ids") and isinstance(value, list):
        return ",".join(str(item) for item in value)
    return value


def _first_error(form, sent):
    """The error to show: about a field the member just changed, if any."""
    field = next((name for name in form.errors if name in sent), None)
    if field is None:
        field = next(iter(form.errors))
    error = str(form.errors[field][0])
    if field in sent or field not in form.fields:
        return error
    return f"{form[field].label}: {error}"


@member_post
def profile_save(request, data, section):
    from .views import save_profile_section

    if section not in _FIELDS:
        raise Http404
    profile, answer = _own_profile(request, section)
    if answer:
        return answer
    sent = {
        field: _form_value(field, data[key])
        for key, field in _FIELDS[section].items()
        if key in data
    }
    _saved, form = save_profile_section(profile, section, sent)
    if form.errors:
        return _refused("invalid", _first_error(form, sent))
    return JsonResponse({"ok": True})


@member_app_api
@signed_in
@require_POST
def photo_upload(request, slot):
    """The one route that takes a form: a picture does not fit into JSON."""
    from .views_profile import PHOTO_SLOTS, save_profile_photo

    if slot not in PHOTO_SLOTS:
        raise Http404
    photo = request.FILES.get("photo")
    if photo is None:
        return _error("invalid_request", 400)
    profile, answer = _profile_with_photos(request)
    if answer:
        return answer
    refusal = save_profile_photo(profile, slot, photo)
    if refusal:
        return _refused("photo_refused", refusal)
    return JsonResponse(own_photo_json(request, profile, slot))


@member_get
def social_photos(request):
    """The photos of the member's linked accounts, to choose one from."""
    from .social_photos import get_all_social_photos

    _profile, answer = _profile_with_photos(request)
    if answer:
        return answer
    return JsonResponse(
        {
            "photos": [
                {
                    "accountId": photo["account_id"],
                    "name": photo["provider_display"],
                    "url": photo["photo_url"],
                }
                for photo in get_all_social_photos(request.user)
                if photo["available"]
            ]
        }
    )


@member_post
def photo_import(request, data, slot):
    from .views_profile import PHOTO_SLOTS, take_social_photo

    if slot not in PHOTO_SLOTS:
        raise Http404
    profile, answer = _profile_with_photos(request)
    if answer:
        return answer
    account = data.get("accountId")
    if not isinstance(account, int):
        return _error("invalid_request", 400)
    result, _status = take_social_photo(request.user, account, slot)
    if not result["success"]:
        return _refused("photo_refused", result["error"])
    profile.refresh_from_db()
    return JsonResponse(own_photo_json(request, profile, slot))


@member_post
def photo_remove(request, data, slot):
    from .views_profile import PHOTO_SLOTS, remove_profile_photo

    if slot not in PHOTO_SLOTS:
        raise Http404
    profile, answer = _profile_with_photos(request)
    if answer:
        return answer
    remove_profile_photo(profile, slot)
    return JsonResponse(own_photo_json(request, profile, slot))
