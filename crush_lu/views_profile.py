"""
Profile creation views with step-by-step saving
"""

from django.shortcuts import render, redirect
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import JsonResponse, HttpResponseBadRequest
from django.views.decorators.http import require_http_methods
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.db import IntegrityError, transaction
import json
import logging
import traceback

from django.middleware.csrf import get_token

from .models import CrushProfile, CrushCoach, ProfileSubmission
from .decorators import crush_login_required
from .coach_notifications import broadcast_new_submission_to_channel
from .utils.image_processing import process_uploaded_image
from .services.coach_call_expectation import coach_call_expected
from .services.phone_ownership import PHONE_IN_USE_MESSAGE, other_holders
from .luxid import get_luxid_connect_url
from . import onboarding

logger = logging.getLogger(__name__)


def _rejected_profile_json_response(profile):
    """403 JSON for a rejected profile, else None.

    A rejected profile is terminal: only a coach re-verifying in person
    overturns it. Post-pivot members have no ProfileSubmission row, so
    verification_status itself is the only record and every self-service
    write path must check it (issue #1188).
    """
    if profile.verification_status != "rejected":
        return None
    return JsonResponse(
        {
            "success": False,
            "error": _(
                "Your profile has been rejected and cannot be resubmitted. Please contact support@crush.lu."
            ),
        },
        status=403,
    )


def _phone_in_use_response(profile, data, date_of_birth_str):
    """400 JSON for a phone number another account holds (wizard step 1).

    Keeps what the member typed as a draft, like the other step 1 refusals,
    and names the field so the wizard marks it.
    """
    if not profile.draft_data:
        profile.draft_data = {}
    profile.draft_data["step1"] = {
        "phone_number": data.get("phone_number", ""),
        "date_of_birth": date_of_birth_str or "",
        "gender": data.get("gender", ""),
        "location": data.get("location", ""),
    }
    profile.save(update_fields=["draft_data"])
    message = str(PHONE_IN_USE_MESSAGE)
    return JsonResponse(
        {
            "success": False,
            "error": message,
            "errors": {"phone_number": message},
            "error_code": "phone_already_in_use",
        },
        status=400,
    )


@crush_login_required
@require_http_methods(["POST"])
def save_profile_step1(request):
    """Save Step 1 (Basic Info) via AJAX - Creates profile with phone number"""
    try:
        data = json.loads(request.body)

        # Get or create profile
        profile, created = CrushProfile.objects.get_or_create(user=request.user)

        # Check if user is an active coach trying to CREATE a new profile
        # Coaches with existing profiles can still edit them
        if created:
            try:
                CrushCoach.objects.get(user=request.user, is_active=True)
                # Delete the just-created profile and block
                profile.delete()
                return JsonResponse(
                    {
                        "success": False,
                        "error": _("Coaches cannot create dating profiles."),
                    },
                    status=403,
                )
            except CrushCoach.DoesNotExist:
                pass

        blocked = _rejected_profile_json_response(profile)
        if blocked:
            return blocked

        # Gender and date of birth are locked once the profile is approved:
        # CrushProfileForm and the step 1 form disable both fields then, and
        # this endpoint is the wizard's own write path for the same data. A
        # verified member could otherwise post a new gender or birth date
        # here, or leave the date out and blank it, after a coach or LuxID
        # confirmed them. A value that was never set can still be filled in.
        dob_locked = bool(profile.is_approved and profile.date_of_birth)
        gender_locked = bool(profile.is_approved and profile.gender)

        # Validate date of birth and parse to date object
        date_of_birth_str = data.get("date_of_birth")
        # No date sent keeps the stored one: a submitted profile must not
        # lose its birth date (the age checks all skip a missing date).
        date_of_birth = profile.date_of_birth
        if dob_locked:
            date_of_birth_str = str(profile.date_of_birth)
        elif date_of_birth_str:
            from datetime import datetime

            try:
                date_of_birth = datetime.strptime(date_of_birth_str, "%Y-%m-%d").date()

                # Calculate age
                today = timezone.now().date()
                age = (
                    today.year
                    - date_of_birth.year
                    - (
                        (today.month, today.day)
                        < (date_of_birth.month, date_of_birth.day)
                    )
                )

                # Validate age range
                if age < 18:
                    # Preserve data in draft even though validation failed
                    if not profile.draft_data:
                        profile.draft_data = {}
                    profile.draft_data["step1"] = {
                        "phone_number": data.get("phone_number", ""),
                        "date_of_birth": date_of_birth_str,
                        "gender": data.get("gender", ""),
                        "location": data.get("location", ""),
                    }
                    profile.save(update_fields=["draft_data"])

                    return JsonResponse(
                        {
                            "success": False,
                            "error": _(
                                "You must be at least 18 years old to join Crush.lu"
                            ),
                        },
                        status=400,
                    )

                if age > 99:
                    # Preserve data in draft
                    if not profile.draft_data:
                        profile.draft_data = {}
                    profile.draft_data["step1"] = {
                        "phone_number": data.get("phone_number", ""),
                        "date_of_birth": date_of_birth_str,
                        "gender": data.get("gender", ""),
                        "location": data.get("location", ""),
                    }
                    profile.save(update_fields=["draft_data"])

                    return JsonResponse(
                        {
                            "success": False,
                            "error": _("Please enter a valid date of birth"),
                        },
                        status=400,
                    )

            except ValueError:
                # Preserve data in draft even with invalid date format
                if not profile.draft_data:
                    profile.draft_data = {}
                profile.draft_data["step1"] = {
                    "phone_number": data.get("phone_number", ""),
                    "date_of_birth": date_of_birth_str,
                    "gender": data.get("gender", ""),
                    "location": data.get("location", ""),
                }
                profile.save(update_fields=["draft_data"])

                return JsonResponse(
                    {
                        "success": False,
                        "error": _("Invalid date format. Please use YYYY-MM-DD"),
                    },
                    status=400,
                )

        # Validate required fields: gender and location
        from .forms import CrushProfileForm

        errors = {}

        # Validate gender
        gender = (data.get("gender") or "").strip()
        if gender_locked:
            gender = profile.gender
        elif not gender:
            errors["gender"] = _("Please select your gender")
        else:
            valid_genders = [choice[0] for choice in CrushProfile.GENDER_CHOICES]
            if gender not in valid_genders:
                errors["gender"] = _("Invalid gender selection")

        # Location is optional (fast-track event verification) — validate the
        # choice only when one was provided.
        location = data.get("location", "").strip()
        if location:
            valid_locations = [
                choice[0] for choice in CrushProfileForm.LOCATION_CHOICES if choice[0]
            ]
            if location not in valid_locations:
                errors["location"] = _("Invalid location selection")

        # Event languages moved into step 1 (required). Older cached wizard JS
        # does not send the key; then step 3 keeps validating them as before.
        event_languages = None
        if "event_languages" in data:
            valid_languages = {
                code for code, _label in CrushProfile.EVENT_LANGUAGE_CHOICES
            }
            raw_languages = data.get("event_languages") or []
            if not isinstance(raw_languages, list):
                raw_languages = []
            event_languages = [
                code for code in dict.fromkeys(raw_languages) if code in valid_languages
            ]
            if not event_languages:
                errors["event_languages"] = _(
                    "Please select at least one event language."
                )

        # Return validation errors if any
        if errors:
            # CRITICAL FIX: Preserve invalid data in draft for recovery
            if not profile.draft_data:
                profile.draft_data = {}
            profile.draft_data["step1"] = {
                "phone_number": data.get("phone_number", ""),
                "date_of_birth": date_of_birth_str or "",
                "gender": gender,
                "location": location,
            }
            profile.save(update_fields=["draft_data"])

            return JsonResponse(
                {
                    "success": False,
                    "error": (
                        errors["event_languages"]
                        if list(errors) == ["event_languages"]
                        else _("Please fill in all required fields")
                    ),
                    "errors": errors,
                },
                status=400,
            )

        # Update basic info
        new_phone_number = data.get("phone_number", "").strip()

        # A verified phone cannot be changed here: CrushProfile.save()
        # restores the verified phone fields on every update (phone-
        # protection block), so "resetting verification" would be silently
        # undone anyway. Keep the stored number so the log and the saved
        # state agree; re-verification goes through the OTP/LuxID flows.
        if profile.phone_verified and new_phone_number != profile.phone_number:
            logger.info(
                f"Ignoring phone change for user {request.user.id}: "
                "number is verified and locked"
            )
            new_phone_number = profile.phone_number

        # A number another account holds cannot be typed onto this profile:
        # the unique constraint refuses it, and the member used to get a
        # bare "An error occurred" for it. Typing proves nothing, so the
        # number stays where it is; a code (SMS, WhatsApp) or LuxID moves it
        # to the member who proves it (services.phone_ownership).
        if (
            new_phone_number
            and not profile.phone_verified
            and new_phone_number != profile.phone_number
            and other_holders(new_phone_number, exclude_pk=profile.pk)
        ):
            return _phone_in_use_response(profile, data, date_of_birth_str)

        profile.phone_number = new_phone_number
        profile.date_of_birth = date_of_birth
        profile.gender = gender
        profile.location = data.get("location", "")
        if event_languages:
            profile.event_languages = event_languages

        # Mark as incomplete until submitted — wizard_step property derives exact step
        # A pending/verified user editing via ?edit=1 must not be yanked back
        # into incomplete — that drops them from the verification funnel. The
        # legacy step marker stays "submitted" for them too: the "finish your
        # profile" reminders select on it.
        if profile.verification_status not in ("pending", "verified"):
            profile.completion_status = (
                "step1"  # legacy field; remove after migration cleanup
            )
            profile.verification_status = "incomplete"

        # Clear step1 draft data on successful save (data now officially saved)
        if profile.draft_data and "step1" in profile.draft_data:
            del profile.draft_data["step1"]

        try:
            # Savepoint: the lost race for a number rolls back this save only.
            with transaction.atomic():
                profile.save()
        except IntegrityError:
            # Another profile stored the same number since the check above.
            profile.refresh_from_db()
            return _phone_in_use_response(profile, data, date_of_birth_str)

        # Note: Welcome email was already sent after signup
        # No need to send another email here
        logger.info(f"✅ Step 1 saved for {request.user.email}")

        return JsonResponse(
            {
                "success": True,
                "message": "Basic info saved! Continue to complete your profile.",
                "profile_id": profile.id,
                "csrfToken": get_token(request),
            }
        )

    except Exception as e:
        logger.error("Error saving profile step 1: %s", type(e).__name__)
        return JsonResponse(
            {
                "success": False,
                "error": _(
                    "An error occurred while saving your profile. Please try again."
                ),
            },
            status=500,
        )


@crush_login_required
@require_http_methods(["POST"])
def save_profile_step2(request):
    """Save Step 2 (Event Identity) via AJAX.

    2026 redesign (spec §6.2): the free-text bio/interests write path is retired.
    Step 2 now captures the structured Event Identity fields — interests from the
    curated taxonomy, "Ask me about…" chips, the event vibe, and the qualities /
    defects "vibe" chips — validated through ``CrushProfileEventIdentityForm``.
    Any ``bio`` / ``interests`` keys in the payload are ignored and never written.
    """
    from django.http import QueryDict
    from .forms import CrushProfileEventIdentityForm

    try:
        data = json.loads(request.body)

        profile = CrushProfile.objects.get(user=request.user)

        blocked = _rejected_profile_json_response(profile)
        if blocked:
            return blocked

        # SECURITY: Enforce phone verification before allowing Step 2
        if not profile.phone_verified:
            return JsonResponse(
                {
                    "success": False,
                    "error": _(
                        "Phone verification required. Please verify your phone number before continuing."
                    ),
                    "phone_verification_required": True,
                },
                status=403,
            )

        # Build form data from the structured payload. event_languages is
        # collected at step 3, so preserve whatever is already saved rather than
        # clearing it here.
        form_data = QueryDict(mutable=True)

        interests_new = data.get("interests_new") or []
        if not isinstance(interests_new, list):
            interests_new = [interests_new]
        form_data.setlist("interests_new", [str(x) for x in interests_new])

        ask_me_about = data.get("ask_me_about") or []
        if not isinstance(ask_me_about, list):
            ask_me_about = [ask_me_about]
        form_data.setlist("ask_me_about", [str(x) for x in ask_me_about])

        form_data["event_vibe"] = data.get("event_vibe", "") or ""
        form_data["qualities_ids"] = data.get("qualities_ids", "") or ""
        form_data["defects_ids"] = data.get("defects_ids", "") or ""
        form_data.setlist("event_languages", list(profile.event_languages or []))

        form = CrushProfileEventIdentityForm(form_data, instance=profile)
        if not form.is_valid():
            return JsonResponse(
                {
                    "success": False,
                    "error": _("Please correct the highlighted fields and try again."),
                    "errors": {
                        field: [str(e) for e in errors]
                        for field, errors in form.errors.items()
                    },
                },
                status=400,
            )

        # A pending/verified user editing via ?edit=1 must not be yanked back
        # into incomplete — that drops them from the verification funnel, and
        # the legacy step marker would put them back in the "finish your
        # profile" reminders.
        if profile.verification_status not in ("pending", "verified"):
            profile.completion_status = (
                "step2"  # legacy field; remove after migration cleanup
            )
            profile.verification_status = "incomplete"

        # Clear step2 draft data on successful save (no UI-only fields remain
        # after the free-text category checkboxes were removed).
        if profile.draft_data and "step2" in profile.draft_data:
            del profile.draft_data["step2"]

        form.save()

        return JsonResponse(
            {
                "success": True,
                "message": "Event Identity saved!",
                "csrfToken": get_token(request),
            }
        )

    except CrushProfile.DoesNotExist:
        return JsonResponse(
            {"success": False, "error": _("Please complete Step 1 first")}, status=400
        )
    except Exception as e:
        logger.error("Error saving profile step 2: %s", type(e).__name__)
        return JsonResponse(
            {
                "success": False,
                "error": _(
                    "An error occurred while saving your profile. Please try again."
                ),
            },
            status=500,
        )


@crush_login_required
@require_http_methods(["POST"])
def save_profile_preferences(request):
    """Save Step 4 (Ideal Crush Preferences) via AJAX.

    Captures preferred_genders (list of gender codes) + preferred_age_min /
    preferred_age_max. These also live on the /crush-preferences/ post-
    approval page; this endpoint just brings them forward so they're set
    before the coach reviews the profile.
    """
    try:
        data = json.loads(request.body)

        profile = CrushProfile.objects.get(user=request.user)

        # Validate age range bounds.
        try:
            age_min = int(data.get("preferred_age_min") or 18)
            age_max = int(data.get("preferred_age_max") or 99)
        except (TypeError, ValueError):
            return JsonResponse(
                {"success": False, "error": _("Age range must be numbers.")},
                status=400,
            )
        if age_min < 18 or age_max > 99 or age_min > age_max:
            return JsonResponse(
                {
                    "success": False,
                    "error": _("Age range must be between 18 and 99, with min ≤ max."),
                    "errors": {
                        "preferred_age_min": _("Invalid age range"),
                        "preferred_age_max": _("Invalid age range"),
                    },
                },
                status=400,
            )

        genders = data.get("preferred_genders") or []
        if not isinstance(genders, list):
            genders = []
        # Keep only values that map to a real gender choice on the model.
        valid_codes = {code for code, _label in CrushProfile.GENDER_CHOICES}
        genders = [g for g in genders if g in valid_codes]

        profile.preferred_genders = genders
        profile.preferred_age_min = age_min
        profile.preferred_age_max = age_max
        profile.save(
            update_fields=[
                "preferred_genders",
                "preferred_age_min",
                "preferred_age_max",
            ]
        )

        return JsonResponse(
            {
                "success": True,
                "message": "Preferences saved!",
                "csrfToken": get_token(request),
            }
        )

    except CrushProfile.DoesNotExist:
        return JsonResponse(
            {"success": False, "error": _("Please complete earlier steps first")},
            status=400,
        )
    except Exception as e:
        logger.error("Error saving profile preferences: %s", type(e).__name__)
        return JsonResponse(
            {
                "success": False,
                "error": _("An error occurred while saving your preferences."),
            },
            status=500,
        )


@crush_login_required
@require_http_methods(["POST"])
def upload_photo_draft(request):
    """
    Upload a single photo immediately (auto-save).

    This endpoint uploads a photo to Azure Blob Storage and saves the URL
    to the draft, allowing photo persistence across page refreshes.

    Request: multipart/form-data with 'photo' file and 'photo_number' (1-3)

    Response: {success: true, photo_url: '...', photo_number: 1}
    """
    try:
        photo_number = request.POST.get("photo_number")
        if not photo_number or photo_number not in ["1", "2", "3"]:
            return JsonResponse(
                {
                    "success": False,
                    "error": _("Invalid photo_number. Must be 1, 2, or 3."),
                },
                status=400,
            )

        photo_file = request.FILES.get("photo")
        if not photo_file:
            return JsonResponse(
                {"success": False, "error": _("No photo file provided")}, status=400
            )

        # Get or create profile
        profile, created = CrushProfile.objects.get_or_create(user=request.user)

        from .services.photo_publication import photo_upload_refusal

        refusal = photo_upload_refusal(profile, f"photo_{photo_number}")
        if refusal:
            return JsonResponse({"success": False, "error": refusal}, status=429)

        # Process image: fix orientation, strip EXIF metadata, resize.
        # Rejects oversized files before decoding (see MAX_UPLOAD_BYTES).
        try:
            photo_file = process_uploaded_image(photo_file)
        except ValidationError as e:
            return JsonResponse(
                {"success": False, "error": " ".join(e.messages)}, status=400
            )

        # Save photo to the appropriate field
        photo_field = f"photo_{photo_number}"
        setattr(profile, photo_field, photo_file)
        profile.save(update_fields=[photo_field])

        # The access-checked photo endpoint, not the storage URL. On Azure
        # that is a SAS link that expires within the hour, and the wizard
        # restores this draft URL as the preview when the member comes back.
        photo_url = reverse(
            "crush_lu:serve_profile_photo",
            kwargs={"user_id": request.user.id, "photo_field": photo_field},
        )

        # Store photo URL in draft for recovery
        if not profile.draft_data:
            profile.draft_data = {}
        if "step3" not in profile.draft_data:
            profile.draft_data["step3"] = {}

        profile.draft_data["step3"][f"photo_{photo_number}_url"] = photo_url
        profile.save(update_fields=["draft_data"])

        return JsonResponse(
            {
                "success": True,
                "photo_url": photo_url,
                "photo_number": int(photo_number),
                "message": f"Photo {photo_number} uploaded successfully",
            }
        )

    except CrushProfile.DoesNotExist:
        return JsonResponse(
            {"success": False, "error": _("Profile not found")}, status=404
        )
    except Exception as e:
        logger.error(f"Error saving profile step: {e}")
        logger.error(traceback.format_exc())
        return JsonResponse(
            {
                "success": False,
                "error": _("An error occurred while saving your profile"),
            },
            status=500,
        )


@crush_login_required
@require_http_methods(["POST"])
def delete_photo_draft(request):
    """
    Delete a wizard photo server-side (counterpart of upload_photo_draft).

    Wizard photos auto-upload to the profile the moment they're picked so
    they survive a refresh — which means the remove button must delete the
    stored photo too, otherwise it silently reappears on reload and would be
    submitted with the profile.

    Request: form-data with 'photo_number' (1-3)
    """
    photo_number = request.POST.get("photo_number")
    if photo_number not in ("1", "2", "3"):
        return JsonResponse(
            {"success": False, "error": _("Invalid photo_number. Must be 1, 2, or 3.")},
            status=400,
        )

    try:
        profile = CrushProfile.objects.get(user=request.user)
    except CrushProfile.DoesNotExist:
        return JsonResponse(
            {"success": False, "error": _("Profile not found")}, status=404
        )

    try:
        photo_field = f"photo_{photo_number}"
        # Clearing the field is enough: CrushProfile.save() deletes the old
        # blob whenever a photo field's name changes (including to None).
        setattr(profile, photo_field, None)

        # Drop the draft URL too, or photoUpload restores it on next load.
        if profile.draft_data and "step3" in profile.draft_data:
            profile.draft_data["step3"].pop(f"photo_{photo_number}_url", None)

        profile.save()
        logger.info(f"Wizard photo {photo_number} deleted for user {request.user.id}")
        return JsonResponse({"success": True, "photo_number": int(photo_number)})

    except Exception as e:
        logger.error(f"Error deleting wizard photo: {e}")
        logger.error(traceback.format_exc())
        return JsonResponse(
            {
                "success": False,
                "error": _("An error occurred while removing the photo"),
            },
            status=500,
        )


@crush_login_required
@require_http_methods(["POST"])
def save_profile_step3(request):
    """Save Step 3 (Photos & Privacy) via AJAX/Form"""
    try:
        profile = CrushProfile.objects.get(user=request.user)

        blocked = _rejected_profile_json_response(profile)
        if blocked:
            return blocked

        # Handle photos if uploaded (for backward compatibility with form submission).
        # Route through process_uploaded_image to enforce size limits, EXIF
        # stripping, and decompression-bomb protection (finding H1 — this path
        # previously saved raw request.FILES with zero validation).
        from .utils.image_processing import process_uploaded_image
        from django.core.exceptions import ValidationError as VE

        for slot_num in (1, 2, 3):
            photo_key = f"photo_{slot_num}"
            uploaded = request.FILES.get(photo_key)
            if not uploaded:
                continue
            try:
                processed = process_uploaded_image(uploaded, filename=uploaded.name)
                setattr(profile, photo_key, processed)
            except (VE, Exception) as exc:
                logger.warning(
                    "Photo validation failed in save_profile_step3 for %s: %s",
                    photo_key,
                    exc,
                )
                return JsonResponse(
                    {
                        "success": False,
                        "error": _(
                            "Invalid photo. Please upload a JPEG, PNG, WebP, or HEIC image under 10MB."
                        ),
                    },
                    status=400,
                )

        # Privacy settings
        profile.show_full_name = request.POST.get("show_full_name") == "on"
        profile.show_exact_age = request.POST.get("show_exact_age") == "on"

        # Event languages (multiple checkboxes stored as JSON array) - REQUIRED
        event_languages = request.POST.getlist("event_languages")
        if not event_languages and profile.draft_data and "step3" in profile.draft_data:
            # Not in POST, check if it's in the draft
            draft_event_languages = profile.draft_data["step3"].get("event_languages")
            if draft_event_languages and isinstance(draft_event_languages, list):
                event_languages = draft_event_languages

        if not event_languages and not profile.event_languages:
            return JsonResponse(
                {
                    "success": False,
                    "error": _(
                        "Please select at least one event language. You will only be able to sign up for events in your selected languages."
                    ),
                },
                status=400,
            )

        if event_languages:
            profile.event_languages = event_languages

        # Note: interest_category checkboxes are UI-only (not stored in model)
        # They're used for filtering/display purposes only

        # A pending/verified user editing via ?edit=1 must not be yanked back
        # into incomplete — that drops them from the verification funnel, and
        # the legacy step marker would put them back in the "finish your
        # profile" reminders.
        if profile.verification_status not in ("pending", "verified"):
            profile.completion_status = (
                "step3"  # legacy field; remove after migration cleanup
            )
            profile.verification_status = "incomplete"

        # Clear step3 draft data on successful save
        if profile.draft_data and "step3" in profile.draft_data:
            del profile.draft_data["step3"]

        profile.save()

        return JsonResponse(
            {
                "success": True,
                "message": "Photos and privacy settings saved!",
                "csrfToken": get_token(request),
            }
        )

    except CrushProfile.DoesNotExist:
        return JsonResponse(
            {"success": False, "error": _("Please complete Step 1 first")}, status=400
        )
    except Exception as e:
        logger.error("Error saving profile step 3: %s", type(e).__name__)
        return JsonResponse(
            {
                "success": False,
                "error": _(
                    "An error occurred while saving your profile. Please try again."
                ),
            },
            status=500,
        )


@crush_login_required
@require_http_methods(["POST"])
def complete_profile_submission(request):
    """Final submission - Mark as completed and submit for review.

    This is the AJAX API endpoint (POST /api/profile/complete/).
    Mirrors the safety checks in create_profile() POST handler in views.py.

    Coach is NOT assigned here: every new or revised submission goes into the
    verification channel with coach=None. Coaches claim from there.
    """
    try:
        profile = CrushProfile.objects.get(user=request.user)

        # A rejected profile is terminal (issue #1188): reject before anything
        # can flip it back to pending. Redirect matches the submission guard.
        if profile.verification_status == "rejected":
            messages.error(
                request,
                _(
                    "Your profile has been rejected and cannot be resubmitted. Please contact support@crush.lu."
                ),
            )
            return redirect("crush_lu:profile_rejected")

        # Journey guard: the 7-step onboarding flow requires the user to have
        # passed steps 1-3 (welcome, phone verify, coach intro) before the
        # submission gate can be cleared. This hardens against direct POSTs
        # that bypass the UI flow.
        if not profile.phone_verified:
            logger.warning(
                f"Submission attempted without verified phone: {request.user.email}"
            )
            messages.error(request, _("Please verify your phone number first."))
            return redirect("crush_lu:onboarding_phone")
        if not profile.coach_intro_seen_at:
            logger.info(
                f"Submission attempted without coach intro ack: {request.user.email}"
            )
            return redirect("crush_lu:onboarding_coach_intro")

        # Mirror the email-verification gate in views.py:create_profile so a
        # client posting directly to this AJAX endpoint can't bypass the
        # "verified email before submission" policy. Social-login users are
        # exempt because the trusted providers in
        # SOCIALACCOUNT_EMAIL_VERIFIED_PROVIDERS already verify the email.
        # Fail-closed: any DB/import error here bubbles up rather than
        # silently letting an unverified user through.
        from allauth.account.models import EmailAddress

        email_ok = EmailAddress.objects.filter(
            user=request.user, verified=True
        ).exists()
        if not email_ok:
            logger.warning(
                f"Submission attempted without verified email: {request.user.email}"
            )
            messages.error(
                request,
                _(
                    "Please verify your email address before submitting your profile. "
                    "Check your inbox for the confirmation link, or resend it from your account settings."
                ),
            )
            return redirect("account_email")

        # Validate profile is complete before allowing submission
        missing_fields = profile.get_missing_fields()
        if missing_fields:
            logger.warning(
                f"Incomplete profile submission attempt by {request.user.email}: "
                f"missing {', '.join(f['field'] for f in missing_fields)}"
            )
            messages.error(
                request, _("Please complete all required fields before submitting.")
            )
            return redirect("crush_lu:create_profile")

        # Block resubmission if profile was rejected
        rejected_submission = ProfileSubmission.objects.filter(
            profile=profile, status="rejected"
        ).first()
        if rejected_submission:
            messages.error(
                request,
                _(
                    "Your profile has been rejected and cannot be resubmitted. Please contact support@crush.lu."
                ),
            )
            return redirect("crush_lu:profile_rejected")

        try:
            with transaction.atomic():
                # Recheck the rejection under the row lock (issue #1188): the
                # check above read a possibly stale instance, and the save
                # below would overwrite a concurrent rejection with "pending".
                current_status = (
                    CrushProfile.objects.select_for_update()
                    .filter(pk=profile.pk)
                    .values_list("verification_status", flat=True)
                    .first()
                )
                if current_status == "rejected":
                    messages.error(
                        request,
                        _(
                            "Your profile has been rejected and cannot be resubmitted. Please contact support@crush.lu."
                        ),
                    )
                    return redirect("crush_lu:profile_rejected")

                # Mark as submitted — now "pending" means waiting to get
                # verified at an event or via LuxID (no pre-event coach review).
                profile.completion_status = (
                    "submitted"  # legacy field; remove after migration cleanup
                )
                profile.verification_status = "pending"
                # Starts the verification reminders (services/verification_nudges.py).
                profile.submitted_for_verification_at = timezone.now()

                # Clear ALL draft data on successful submission
                profile.draft_data = {}
                profile.last_draft_saved = None
                profile.draft_expires_at = None

                profile.save()

                # Legacy decoupling: new submitters do NOT enter the coach-review
                # queue — no ProfileSubmission row, no coach broadcast, no
                # "under review" emails. We only keep the queue alive for users
                # who already have an in-flight submission from before the
                # verification pivot (a coach may be mid-review). Verification
                # now happens at an event (in person) or via LuxID.
                # An expired latest row means the pivot cleanup closed this
                # user's coach-review story — never requeue an older legacy
                # row for them; they verify self-serve (LuxID/event) instead.
                revision_submission = None
                if ProfileSubmission.latest_for_profile(profile) is not None:
                    revision_submission = (
                        ProfileSubmission.objects.select_for_update()
                        .filter(
                            profile=profile,
                            status__in=["revision", "recontact_coach"],
                        )
                        .first()
                    )

                legacy_submission = None
                if revision_submission:
                    legacy_submission = revision_submission
                    legacy_submission.status = "pending"
                    legacy_submission.coach = None  # back to the channel
                    legacy_submission.submitted_at = timezone.now()
                    # Reset SLA cycle — the next coach claim must restamp
                    # assigned_at/sla_deadline (the post-save signal only fires
                    # when assigned_at is null). Leaving a stale deadline would
                    # flag the fresh claim as already in breach.
                    legacy_submission.assigned_at = None
                    legacy_submission.sla_deadline = None
                    legacy_submission.escalated_at = None
                    legacy_submission.nudge_sent_at = None
                    legacy_submission.fallback_offered_at = None
                    legacy_submission.save()
                    logger.info(
                        f"Legacy revision submission re-queued for {request.user.email}"
                    )

        except Exception as e:
            logger.error(
                f"Transaction failed for {request.user.email}: {e}", exc_info=True
            )
            messages.error(
                request,
                _("An error occurred while submitting your profile. Please try again."),
            )
            return redirect("crush_lu:create_profile")

        # Re-broadcast only for legacy in-flight submissions so a coach already
        # working the channel sees the resubmission. New users are never queued.
        if legacy_submission is not None:
            try:
                broadcast_new_submission_to_channel(legacy_submission)
                logger.info(
                    f"Channel broadcast sent for legacy submission {legacy_submission.id}"
                )
            except Exception as e:
                logger.warning(f"Failed to broadcast channel notification: {e}")

        logger.info(
            f"journey_completed user={request.user.email} "
            f"intent_probe={profile.intent_probe or 'unset'}"
        )

        messages.success(
            request,
            _(
                "Profile complete! Now get verified — come to an event and a coach "
                "will verify you in person, or connect your LuxID."
            ),
        )
        return redirect("crush_lu:profile_submitted")

    except CrushProfile.DoesNotExist:
        messages.error(request, _("Please complete your profile first."))
        return redirect("crush_lu:create_profile")


@crush_login_required
def get_profile_progress(request):
    """Get current profile completion status"""
    try:
        profile = CrushProfile.objects.get(user=request.user)

        return JsonResponse(
            {
                "exists": True,
                "verification_status": profile.verification_status,
                "completion_status": profile.verification_status,  # backward compat alias
                "phone_number": profile.phone_number or "",
                "phone_verified": profile.phone_verified,
                "has_basic_info": bool(profile.phone_number and profile.date_of_birth),
                "has_about": bool(profile.bio and profile.interests),
                "has_photos": bool(
                    profile.photo_1 or profile.photo_2 or profile.photo_3
                ),
            }
        )
    except CrushProfile.DoesNotExist:
        return JsonResponse(
            {
                "exists": False,
                "verification_status": None,
                "completion_status": None,
                "phone_verified": False,
            }
        )


# =============================================================================
# SOCIAL PHOTO IMPORT API
# =============================================================================


@crush_login_required
@require_http_methods(["GET"])
def get_social_photos_api(request):
    """
    API endpoint to get all available social photos for current user.

    GET /api/profile/social-photos/

    Returns:
        {
            "photos": [
                {
                    "provider": "facebook",
                    "provider_display": "Facebook",
                    "photo_url": "https://...",
                    "available": true,
                    "account_id": 123
                },
                {
                    "provider": "microsoft",
                    "provider_display": "Microsoft",
                    "photo_url": null,
                    "available": false,
                    "account_id": 456,
                    "reason": "No photo set or token expired"
                }
            ]
        }
    """
    from .social_photos import get_all_social_photos

    try:
        photos = get_all_social_photos(request.user)
        return JsonResponse({"photos": photos})
    except Exception as e:
        logger.error(f"Error fetching social photos: {str(e)}", exc_info=True)
        return JsonResponse({"error": _("Error fetching social photos")}, status=500)


@crush_login_required
@require_http_methods(["POST"])
def import_social_photo(request):
    """
    API endpoint to import a social account photo to a profile slot.

    POST /api/profile/import-social-photo/
    Body: {
        "social_account_id": 123,
        "photo_slot": 1  // 1, 2, or 3
    }

    Returns:
        {"success": true, "photo_url": "https://..."}
        {"success": false, "error": "No photo available for this provider"}
    """
    from allauth.socialaccount.models import SocialAccount
    from .social_photos import download_and_save_social_photo

    try:
        data = json.loads(request.body)
        social_account_id = data.get("social_account_id")
        photo_slot = data.get("photo_slot")

        # Validate input
        if not social_account_id:
            return JsonResponse(
                {"success": False, "error": _("Missing social_account_id")}, status=400
            )

        if photo_slot not in [1, 2, 3]:
            return JsonResponse(
                {"success": False, "error": _("photo_slot must be 1, 2, or 3")},
                status=400,
            )

        # Get the social account and verify ownership
        try:
            social_account = SocialAccount.objects.get(
                id=social_account_id, user=request.user
            )
        except SocialAccount.DoesNotExist:
            return JsonResponse(
                {"success": False, "error": _("Social account not found")}, status=404
            )

        from .services.photo_publication import photo_upload_refusal

        refusal = photo_upload_refusal(
            CrushProfile.objects.filter(user=request.user).first(),
            f"photo_{photo_slot}",
        )
        if refusal:
            return JsonResponse({"success": False, "error": refusal}, status=429)

        # Download and save the photo
        result = download_and_save_social_photo(
            request.user, social_account, photo_slot
        )

        if result["success"]:
            # Render the updated photo card partial for seamless DOM replacement
            from .social_photos import get_all_social_photos

            profile = CrushProfile.objects.get(user=request.user)
            html = render_to_string(
                "crush_lu/partials/photo_card.html",
                {
                    "slot": photo_slot,
                    "photo": getattr(profile, f"photo_{photo_slot}"),
                    "is_main": photo_slot == 1,
                    "social_photos": get_all_social_photos(request.user),
                },
                request=request,
            )
            return JsonResponse(
                {
                    "success": True,
                    "photo_url": result["photo_url"],
                    "html": html,
                    "photo_slot": photo_slot,
                }
            )
        else:
            return JsonResponse(result, status=400)

    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": _("Invalid JSON")}, status=400)
    except Exception as e:
        logger.error(f"Error importing social photo: {str(e)}", exc_info=True)
        return JsonResponse(
            {"success": False, "error": _("Unexpected error. Please try again.")},
            status=500,
        )


@crush_login_required
@require_http_methods(["POST"])
def upload_profile_photo(request, slot):
    """
    HTMX endpoint for individual photo uploads.
    Returns the updated photo card partial for inline replacement.

    POST /api/profile/upload-photo/<slot>/
    Files: photo_<slot>
    """
    from .forms import CrushProfileForm
    from .social_photos import get_all_social_photos

    social_photos = get_all_social_photos(request.user)

    # Validate slot
    if slot not in [1, 2, 3]:
        return render(
            request,
            "crush_lu/partials/photo_card.html",
            {
                "slot": slot,
                "photo": None,
                "is_main": slot == 1,
                "error": _("Invalid photo slot"),
                "social_photos": social_photos,
            },
        )

    try:
        # Use get_or_create to support photo uploads during profile creation
        # (when profile doesn't exist yet)
        profile, created = CrushProfile.objects.get_or_create(user=request.user)
        if created:
            logger.info(
                f"Created new profile for user {request.user.id} during photo upload"
            )

        # Get uploaded file
        photo_file = request.FILES.get(f"photo_{slot}")
        if not photo_file:
            return render(
                request,
                "crush_lu/partials/photo_card.html",
                {
                    "slot": slot,
                    "photo": getattr(profile, f"photo_{slot}"),
                    "is_main": slot == 1,
                    "error": _("No file provided"),
                    "social_photos": social_photos,
                },
            )

        from .services.photo_publication import photo_upload_refusal

        refusal = photo_upload_refusal(profile, f"photo_{slot}")
        if refusal:
            return render(
                request,
                "crush_lu/partials/photo_card.html",
                {
                    "slot": slot,
                    "photo": getattr(profile, f"photo_{slot}"),
                    "is_main": slot == 1,
                    "error": refusal,
                    "social_photos": social_photos,
                },
            )

        # Validate photo using form validation
        temp_form = CrushProfileForm(
            data={}, files={f"photo_{slot}": photo_file}, instance=profile
        )

        # Check if the photo field is valid
        photo_field_name = f"photo_{slot}"
        if temp_form.fields.get(photo_field_name):
            try:
                from .utils.image_processing import process_uploaded_image

                processed_photo = process_uploaded_image(
                    photo_file, filename=photo_file.name
                )
                setattr(profile, photo_field_name, processed_photo)
                profile.save(update_fields=[photo_field_name])

                logger.info(f"Photo {slot} uploaded for user {request.user.id}")

                return render(
                    request,
                    "crush_lu/partials/photo_card.html",
                    {
                        "slot": slot,
                        "photo": getattr(profile, photo_field_name),
                        "is_main": slot == 1,
                        "just_uploaded": True,
                        "social_photos": social_photos,
                    },
                )
            except ValidationError as e:
                logger.warning(f"Photo validation failed: {e}")
                return render(
                    request,
                    "crush_lu/partials/photo_card.html",
                    {
                        "slot": slot,
                        "photo": getattr(profile, photo_field_name),
                        "is_main": slot == 1,
                        "error": (
                            " ".join(e.messages) if hasattr(e, "messages") else str(e)
                        ),
                        "social_photos": social_photos,
                    },
                )
            except Exception as e:
                logger.warning(f"Photo validation failed: {e}", exc_info=True)
                return render(
                    request,
                    "crush_lu/partials/photo_card.html",
                    {
                        "slot": slot,
                        "photo": getattr(profile, photo_field_name),
                        "is_main": slot == 1,
                        "error": _(
                            "Photo validation failed. Please try a different image."
                        ),
                        "social_photos": social_photos,
                    },
                )

        # No valid form field found for this slot -- reject the upload
        logger.error(f"No form field found for photo slot {slot}")
        return render(
            request,
            "crush_lu/partials/photo_card.html",
            {
                "slot": slot,
                "photo": getattr(profile, photo_field_name),
                "is_main": slot == 1,
                "error": _("Unable to process photo upload. Please try again."),
                "social_photos": social_photos,
            },
        )

    except Exception as e:
        logger.error(f"Error uploading photo {slot}: {str(e)}", exc_info=True)
        return render(
            request,
            "crush_lu/partials/photo_card.html",
            {
                "slot": slot,
                "photo": None,
                "is_main": slot == 1,
                "error": _("Upload failed. Please try again."),
                "social_photos": social_photos,
            },
        )


@crush_login_required
@require_http_methods(["DELETE"])
def delete_profile_photo(request, slot):
    """
    HTMX endpoint for deleting a profile photo.
    Returns the updated photo card partial (empty state) for inline replacement.

    DELETE /api/profile/delete-photo/<slot>/
    """
    from .social_photos import get_all_social_photos

    social_photos = get_all_social_photos(request.user)

    # Validate slot
    if slot not in [1, 2, 3]:
        return render(
            request,
            "crush_lu/partials/photo_card.html",
            {
                "slot": slot,
                "photo": None,
                "is_main": slot == 1,
                "error": _("Invalid photo slot"),
                "social_photos": social_photos,
            },
        )

    try:
        profile = CrushProfile.objects.get(user=request.user)
        photo_field_name = f"photo_{slot}"
        photo_field = getattr(profile, photo_field_name)

        if photo_field:
            # Clear the field. CrushProfile.save() deletes the file, and keeps
            # one other members still see until the save has succeeded
            # (services/photo_publication.py), so never delete it here first.
            setattr(profile, photo_field_name, None)
            profile.save(update_fields=[photo_field_name])
            logger.info(f"Photo {slot} deleted for user {request.user.id}")

        return render(
            request,
            "crush_lu/partials/photo_card.html",
            {
                "slot": slot,
                "photo": None,
                "is_main": slot == 1,
                "social_photos": social_photos,
            },
        )

    except CrushProfile.DoesNotExist:
        return render(
            request,
            "crush_lu/partials/photo_card.html",
            {
                "slot": slot,
                "photo": None,
                "is_main": slot == 1,
                "social_photos": social_photos,
            },
        )
    except Exception as e:
        logger.error(f"Error deleting photo {slot}: {str(e)}", exc_info=True)
        return render(
            request,
            "crush_lu/partials/photo_card.html",
            {
                "slot": slot,
                "photo": None,
                "is_main": slot == 1,
                "error": _("Delete failed. Please try again."),
                "social_photos": social_photos,
            },
        )


@require_http_methods(["GET"])
def get_csrf_token(request):
    """Return a fresh CSRF token for long-lived forms.

    No login required — anonymous users need fresh tokens on login/signup pages.
    get_token() is safe for anonymous users (same as {% csrf_token %} in templates).

    The cookie is set explicitly on the response (belt-and-suspenders) because
    Safari/WebKit may not process Set-Cookie headers from responses that pass
    through a Service Worker via event.respondWith(fetch()).
    """
    from django.conf import settings

    token = get_token(request)
    response = JsonResponse({"csrfToken": token})
    response.set_cookie(
        settings.CSRF_COOKIE_NAME,
        token,
        max_age=settings.CSRF_COOKIE_AGE,
        domain=settings.CSRF_COOKIE_DOMAIN,
        path=settings.CSRF_COOKIE_PATH,
        secure=settings.CSRF_COOKIE_SECURE,
        httponly=settings.CSRF_COOKIE_HTTPONLY,
        samesite=settings.CSRF_COOKIE_SAMESITE,
    )
    return response


# ─── Onboarding /welcome/ (Step 1 of 7) ────────────────────────────────────


@crush_login_required
@require_http_methods(["GET"])
def welcome_view(request):
    """
    Post-signup welcome page. Shown once per user; gated by
    CrushProfile.welcome_seen_at.

    Sits at the top of the 7-step onboarding journey: intent probe, chapter
    preview with a total time summed from the steps, and 'what makes us
    different' tiles.
    """
    profile, _created = CrushProfile.objects.get_or_create(user=request.user)

    # Stamp welcome_seen_at on first view so the journey knows the user is
    # past step 1. Re-renders on subsequent visits are allowed — letting
    # users click the completed "Welcome" dot in the stepper to re-read the
    # intro or change their intent answer. We keep the original first-seen
    # timestamp so analytics on "time to first welcome" stay accurate.
    if not profile.welcome_seen_at:
        profile.welcome_seen_at = timezone.now()
        profile.save(update_fields=["welcome_seen_at"])

    context = {
        "first_name": request.user.first_name or request.user.username,
        "intent_options": onboarding.INTENT_PROBE_CHOICES,
        # Pass the already-selected intent so the radio and the response
        # card can be pre-populated when the user navigates back from a
        # later step via the completed step-1 dot in the stepper.
        "current_intent": profile.intent_probe,
        "chapters": [
            {
                "chapter": onboarding.JOURNEY_CHAPTERS[ch],
                "steps": [s for s in onboarding.JOURNEY_STEPS if s.chapter == ch],
                "total_min": sum(
                    s.min_duration for s in onboarding.JOURNEY_STEPS if s.chapter == ch
                ),
            }
            for ch in onboarding.JOURNEY_CHAPTERS
        ],
        # Header estimate, summed from the steps so it never drifts from them.
        "journey_total_min": sum(s.min_duration for s in onboarding.JOURNEY_STEPS),
    }
    context.update(onboarding.stepper_context(current=1))
    return render(request, "crush_lu/welcome.html", context)


@crush_login_required
@require_http_methods(["POST"])
def welcome_intent_api(request):
    """
    Persist the user's intent-probe answer and return a contextual response
    card as an HTML fragment that HTMX can swap into the page.

    Called by `welcome.html` via hx-post from the 4 intent-radio buttons.
    Keeps the page from reloading.
    """
    intent = request.POST.get("intent", "").strip()
    valid = {choice for choice, _label in onboarding.INTENT_PROBE_CHOICES}
    if intent not in valid:
        return HttpResponseBadRequest("invalid intent")

    profile, _created = CrushProfile.objects.get_or_create(user=request.user)
    profile.intent_probe = intent
    profile.save(update_fields=["intent_probe"])

    # Render the response card as plain HTML. Four distinct tones
    # (success / neutral / warn / neutral) drive copy variations; the
    # template carries all four and picks one by `{{ intent }}`.
    return render(
        request,
        "crush_lu/partials/welcome_intent_response.html",
        {
            "intent": intent,
            "first_name": request.user.first_name or request.user.username,
        },
    )


# ─── Onboarding /onboarding/ (smart-resume entry) ──────────────────────────


@crush_login_required
@require_http_methods(["GET"])
def onboarding_entry(request):
    """
    Single entry point into the onboarding journey. Reads the user's state
    via `onboarding.get_current_step` and redirects to the correct step URL.

    Wired from signup and OAuth complete so users resume on the right step if
    they leave mid-flow.
    """
    profile = CrushProfile.objects.filter(user=request.user).first()
    step = onboarding.get_current_step(profile)
    return redirect(onboarding.url_name_for_step(step))


# ─── Onboarding Step 2: Phone verification ─────────────────────────────────


@crush_login_required
@require_http_methods(["GET"])
def phone_step(request):
    """
    Step 2 of the journey. Wraps the phone-verify flow in the journey
    stepper. Rendered on every visit so users who backtrack from a later
    step (via the completed step-2 dot) see their verified number and
    the Continue button instead of being bounced forward.

    We only enforce ordering in one direction — if welcome hasn't been
    seen yet, send the user back to step 1.
    """
    profile, _created = CrushProfile.objects.get_or_create(user=request.user)
    if not profile.welcome_seen_at:
        return redirect("crush_lu:welcome")

    # The template offers LuxID as the promoted verification option, but only
    # while no LuxID account is linked yet. Once linked, the signal normally
    # flips phone_verified — when it could NOT (LuxID released no usable
    # phone claim, untrusted prefix, or the number belongs to another
    # account), `luxid_linked_without_phone` drives an explanatory notice so
    # the user isn't left wondering why they're still on this step.
    native_qs, oidc_token_qs = CrushProfile.luxid_account_querysets(request.user.pk)
    has_luxid_account = native_qs.exists() or oidc_token_qs.exists()

    context = {
        "profile": profile,
        "has_luxid_account": has_luxid_account,
        "luxid_linked_without_phone": has_luxid_account and not profile.phone_verified,
        # POSTed by includes/luxid_connect_button.html, so the member skips
        # allauth's "Continue" confirmation page.
        "luxid_connect_url": reverse("luxid_login")
        + "?"
        + urlencode({"process": "connect", "next": request.path}),
    }
    # Bind the tab's pending challenge to this login without exposing a session key.
    from django.utils.crypto import salted_hmac

    if request.session.session_key:
        context["phone_scope"] = salted_hmac(
            "crush.phone.challenge",
            f"{request.user.pk}:{request.session.session_key}",
            algorithm="sha256",
        ).hexdigest()
    context.update(onboarding.stepper_context(current=2))
    return render(request, "crush_lu/onboarding/phone.html", context)


# ─── Onboarding Step 3: Coach intro ────────────────────────────────────────


@crush_login_required
@require_http_methods(["GET", "POST"])
def coach_intro_step(request):
    """
    Step 3 of the journey: tells a new member that a coach will call them
    (``coach_call_expected``), what happens on that call, and that LuxID makes
    it unnecessary. Members who can't expect the call (LuxID already linked, a
    coach already tried, signed up long ago) read about the coaches' role
    instead. Does NOT assign a coach: coaches take members from the call queue.

    First GET auto-stamps `coach_intro_seen_at` (mirroring welcome_view's
    pattern) so the Continue link is a plain GET — no extra form submission
    just to advance an informational step. POST is preserved for backward
    compatibility with any cached version of the template.
    """
    profile, _created = CrushProfile.objects.get_or_create(user=request.user)
    if not profile.phone_verified:
        return redirect("crush_lu:onboarding_phone")

    if request.method == "POST":
        if not profile.coach_intro_seen_at:
            profile.coach_intro_seen_at = timezone.now()
            profile.save(update_fields=["coach_intro_seen_at"])
        return redirect("crush_lu:create_profile")

    if not profile.coach_intro_seen_at:
        profile.coach_intro_seen_at = timezone.now()
        profile.save(update_fields=["coach_intro_seen_at"])

    coaches = (
        CrushCoach.objects.filter(is_active=True)
        .exclude(user__first_name="")
        .exclude(user__username__startswith="slot_test")
        .select_related("user")
        .order_by("user__first_name", "user__username")[:6]
    )
    call_expected = coach_call_expected(profile)
    luxid_connect_url = get_luxid_connect_url(request) if call_expected else None
    if luxid_connect_url:
        # Back to this step afterwards: it then says that LuxID is connected.
        separator = "&" if "?" in luxid_connect_url else "?"
        luxid_connect_url += separator + urlencode({"next": request.path})
    context = {
        "profile": profile,
        "coaches": coaches,
        "coach_call_expected": call_expected,
        "luxid_connected": not call_expected and profile.has_luxid_connected,
        "luxid_connect_url": luxid_connect_url,
    }
    context.update(onboarding.stepper_context(current=3))
    return render(request, "crush_lu/onboarding/coach_intro.html", context)


# ─── Onboarding Step 6: Meet your coach ────────────────────────────────────


@crush_login_required
@require_http_methods(["GET"])
def meet_coach_step(request):
    """
    Step 6 of the journey. Shown when the user's latest submission has been
    claimed by a coach (assigned_at set) but the screening call has not
    happened yet. Shows the coach bio so the user knows who is reviewing.
    """
    profile = CrushProfile.objects.filter(user=request.user).first()
    if profile is None or profile.verification_status not in ("pending", "verified"):
        return redirect("crush_lu:onboarding_entry")

    submission = ProfileSubmission.latest_for_profile(profile)
    if submission is None or submission.coach is None:
        return redirect("crush_lu:profile_submitted")

    context = {
        "profile": profile,
        "submission": submission,
        "coach": submission.coach,
    }
    context.update(onboarding.stepper_context(current=5))
    return render(request, "crush_lu/onboarding/meet_coach.html", context)


# ─── Legacy: Screening call ────────────────────────────────────────────────


@crush_login_required
@require_http_methods(["GET"])
def screening_call_step(request):
    """
    Legacy URL kept for old links and bookmarks. The screening-call step no
    longer exists (verification happens at an event or via LuxID), so this
    only routes: a verified member to the dashboard, a rejected submission to
    the one verdict page, everyone else to the get-verified page.
    """
    profile = CrushProfile.objects.filter(user=request.user).first()
    if profile is None:
        return redirect("crush_lu:onboarding_entry")

    if profile.verification_status == "verified":
        return redirect("crush_lu:dashboard")
    submission = ProfileSubmission.latest_for_profile(profile)
    if submission is not None and submission.status == "rejected":
        return redirect("crush_lu:profile_rejected")
    return redirect("crush_lu:profile_submitted")
