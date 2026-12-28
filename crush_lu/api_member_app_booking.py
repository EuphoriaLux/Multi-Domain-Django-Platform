"""Booking in the member app: ``/api/app/v1/events/<id>/booking/`` and friends.

The website's booking form, status card and cancel page as data. Who may book,
what is asked, who gets a seat and what happens to the money is decided by the
functions behind those pages (``views_events``, ``views_booking_status``). The
texts are the ones the pages show, in the same translations;
``test_member_app_booking`` compares the two.

Paying happens on the page of the payment provider, as on the website.
"""

import json

from django.contrib.messages import SUCCESS
from django.http import JsonResponse, QueryDict
from django.shortcuts import get_object_or_404
from django.template.defaultfilters import floatformat
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format, localize
from django.utils.translation import gettext as _

from .api_member_app import (
    _event_json,
    _open_page,
    _refused,
    _visible_event,
    member_get,
    member_post,
)
from .decorators import ratelimit
from .models import EventRegistration
from .services import booking_status
from .services.event_payments import online_payments_paused


def _card(title, text="", tone="info", **more):
    return {"title": str(title), "text": str(text), "tone": tone, **more}


# --------------------------------------------------------------------------
# On the event page: my booking, or why I cannot book
# --------------------------------------------------------------------------


def _payment_status_json(status):
    """``components/booking_status_card.html``."""
    if status is None:
        return None
    if status.state == booking_status.REVIEW:
        return _card(
            _("We are checking your payment"),
            _(
                "Your payment does not match your booking, so our team is looking "
                "into it and will contact you. Please do not pay again."
            ),
            "warning",
            check=None,
        )
    if status.state == booking_status.REVIEW_DUPLICATE:
        return _card(
            _("You were charged twice"),
            _(
                "Your place is safe. Our team is taking care of the extra payment. "
                "You do not need to do anything."
            ),
            "warning",
            check=None,
        )
    if status.state == booking_status.PROCESSING:
        text = _(
            "If you have just paid, it can take a few minutes to arrive. Bank "
            "payments can take longer. Please do not pay twice."
        )
        if status.held_until and status.held_until > timezone.now():
            held = _("If you have not paid, we hold your place until about %(time)s.")
            until = timezone.localtime(status.held_until)
            text += "\n" + held % {"time": until.strftime("%H:%M")}
        return _card(
            _("No payment confirmation yet"), text, "info", check=_("Check again")
        )
    if status.state == booking_status.RELEASED_CREDIT:
        return _card(
            _("Your payment is now Crush Credit"),
            _(
                "It arrived after your place had been released, and the event was "
                "full. You can use the full amount for any event, or contact us for "
                "a refund."
            ),
            check=None,
        )
    return _card(
        _("Your place was released"),
        _(
            "We did not receive a payment in time. You have not been charged. You can "
            "register again below if places are left."
        ),
        check=None,
    )


def _booking_card(registration, event, tone):
    """The status card of ``event_detail.html``. None for an attended event:
    the page shows what to do there instead."""
    if registration.status == "attended":
        return None
    if tone == "payment_due":
        return _card(
            _("Payment due — €%(amount)s")
            % {"amount": localize(event.registration_fee)},
            (
                _("Your spot is reserved. Pay in cash at the door when you arrive.")
                if online_payments_paused()
                else _("Your spot is reserved. Complete payment below to confirm it.")
            ),
            "warning",
        )
    if tone == "not_selected":
        return _card(
            _("No place this time"),
            _(
                "The groups for this evening are complete and we could not offer you "
                "a place. Thank you for applying. We hope to see you at one of our "
                "next evenings."
            ),
        )
    if tone == "missed":
        return _card(
            _("No spot opened up"),
            _(
                "This event is over and no place became free for you. Thank you for "
                "your interest. We hope to see you at one of our next evenings."
            ),
        )
    if tone == "applied":
        return _card(
            _("Your application is in!"),
            (
                _(
                    "The organiser reviews mutual preferences and will invite you to "
                    "pay only if you are selected for a viable provisional group. "
                    "Selection is not guaranteed."
                )
                if event.registration_fee > 0
                else _(
                    "The organiser reviews mutual preferences and will confirm your "
                    "place only if a viable provisional group can be formed. "
                    "Selection is not guaranteed."
                )
            ),
        )
    if tone == "waitlist":
        return _card(
            _("You're on the waitlist"),
            (
                f"#{registration.get_waitlist_position()} · "
                + _("Places are offered in order on your group’s waitlist.")
                if event.cache_balanced_teams
                else _(
                    "We'll email you if a spot opens up. No payment is needed until "
                    "then."
                )
            ),
            "warning",
        )
    if tone == "payment_unavailable":
        return _card(
            _("This registration cannot be paid for in its current state."),
        )
    if tone == "confirmed":
        return _card(
            _("You're in!"),
            _("We've sent a confirmation email with all the event details."),
            "success",
        )
    if tone == "cancelled":
        return _card(_("This event has been cancelled."), tone="danger")
    return _card(
        _("You're registered for this event!"),
        _("Status: %(status)s") % {"status": registration.get_status_display()},
    )


def payment_json(registration, event, status):
    """The ways to pay a held seat (``event_detail.html#event-payment-actions``),
    or None when there is nothing to pay or we already hold the money."""
    from .templatetags.registration_status_tags import registration_tone

    if (
        registration_tone(registration, event) != "payment_due"
        or getattr(status, "state", None) == booking_status.REVIEW
    ):
        return None
    from .services.credits import available_credit_cents

    fee = localize(event.registration_fee)
    at_door = online_payments_paused()
    return {
        "credit": (
            _("Pay with Crush Credit")
            if available_credit_cents(registration.user)
            >= int(event.registration_fee * 100)
            else None
        ),
        "card": None if at_door else f"{_('Pay with Card')} ({fee} EUR)",
        "atDoor": (
            _card(
                _("Pay €%(amount)s in cash at the door") % {"amount": fee},
                _(
                    "Online card payment is paused for now. Your seat is held: bring "
                    "your ticket and pay on arrival."
                ),
            )
            if at_door
            else None
        ),
    }


def cancel_label(registration, event):
    """The button that gives the seat back, or None when it is too late."""
    from .views_events import can_cancel_registration

    if not can_cancel_registration(registration, event):
        return None
    return (
        _("Withdraw Application")
        if registration.status == "applied"
        else _("Cancel Registration")
    )


def _seat_json(event, registration, status):
    """What the event page says and offers to a member with a booking."""
    from .services.attendance_check import awaits_attendance_answer
    from .templatetags.registration_status_tags import registration_tone
    from .views_events import shows_promoted_note

    tone = registration_tone(registration, event)
    payment = payment_json(registration, event, status)
    card = None
    if payment or tone != "payment_due":
        card = _booking_card(registration, event, tone)
    if (
        card
        and tone in ("payment_due", "confirmed")
        and shows_promoted_note(registration, event)
    ):
        moved_up = _("A place opened up, so you moved up from the waitlist.")
        card["text"] = f"{card['text']}\n{moved_up}"
    return {
        "card": card,
        "payment": payment,
        "attendance": (
            {
                "title": _("Are you still coming?"),
                "text": _(
                    "If you can't make it, releasing your seat lets someone on the "
                    "waitlist take your place. Thank you!"
                ),
                "yes": _("Yes, I'm coming"),
                "no": _("I can't come — release my seat"),
            }
            if awaits_attendance_answer(registration)
            else None
        ),
        "cancel": cancel_label(registration, event),
    }


def _way_out(refusal):
    """``(path, button)`` to what is missing, or None when nothing helps."""
    if refusal.target == "crush_lu:create_profile":
        return reverse(refusal.target), _("Finish your profile")
    if refusal.code == "language":
        path = reverse("crush_lu:edit_profile")
        return f"{path}?section=event_identity", _("Update Profile Languages")
    if refusal.code == "not_verified":
        return reverse("crush_lu:crush_id"), _("Get verified")
    return None


def _blocked_json(refusal):
    if refusal is None or refusal.code == "closed":
        return None
    path, button = _way_out(refusal) or (None, None)
    return {"text": str(refusal.message), "path": path, "button": button}


def booking_json(request, event, registration):
    """What ``event_detail`` adds for a signed-in member."""
    from .views_events import _event_booking_status, booking_gate

    status = _event_booking_status(request.user, event, registration)
    refusal = None
    if registration is None and event.is_registration_accepting:
        _profile, refusal = booking_gate(request, event)
    return {
        "paymentStatus": _payment_status_json(status),
        "seat": (_seat_json(event, registration, status) if registration else None),
        "blocked": _blocked_json(refusal),
    }


# --------------------------------------------------------------------------
# The booking form
# --------------------------------------------------------------------------


def _answer_refusal(refusal):
    """A ``BookingRefusal`` as the app gets it."""
    text = refusal.message or _("Registration is closed for this event.")
    way_out = _way_out(refusal)
    return _open_page(way_out[0], text) if way_out else _refused(refusal.code, text)


def _field(form, name, kind, label="", **more):
    bound = form[name]
    value = bound.value()
    if kind == "choices":
        value = [str(item) for item in value or []]
    elif kind == "check":
        value = bool(value)
    else:
        value = "" if value is None else str(value)
    return {
        "name": name,
        "kind": kind,
        "label": str(label),
        "value": value,
        "error": " ".join(str(error) for error in bound.errors) or None,
        **more,
    }


def _choices(field):
    return [
        {"value": str(value), "label": str(label)}
        for value, label in field.choices
        if value
    ]


def _section(title, text, *fields):
    return {"title": str(title), "text": str(text), "fields": list(fields)}


def _menu_section(form, event):
    """``components/event_menu_choice.html``."""
    showcase = event.menu_showcase
    minimum, featured = showcase["minimum"], showcase["featured"]
    if minimum:
        text = _(
            "The %(name)s formula (%(price)s €) is the minimum to take part. Your "
            "drinks are paid on site directly to %(venue)s, not to Crush.lu."
        ) % {
            "name": minimum.name,
            "price": minimum.price_display,
            "venue": event.location,
        }
    else:
        text = _(
            "Your drinks are paid on site directly to %(venue)s, not to Crush.lu. "
            "Choose the formula you would like to taste."
        ) % {"venue": event.location}
    options = [
        {
            "value": str(option.pk),
            "label": option.name,
            "price": f"{option.price_display} €",
            "text": option.description,
            "badges": [
                badge
                for shown, badge in (
                    (option == featured, _("The ghost's favourite")),
                    (option == minimum, _("Required to take part")),
                )
                if shown
            ],
        }
        for option in form.fields["menu_option"].queryset
    ]
    return _section(
        form["menu_option"].label,
        text,
        _field(form, "menu_option", "choice", options=options),
    )


def _age_range_field(form, event):
    values = [form["preferred_age_min"].value(), form["preferred_age_max"].value()]
    errors = [*form["preferred_age_min"].errors, *form["preferred_age_max"].errors]
    lowest, highest = 18, 99
    try:
        low, high = (int(value) if value else None for value in values)
    except ValueError:
        low, high = None, None
    # Curated only: there this range is a hard, mutual filter on every date.
    note = (
        _(
            "You only have dates with people in this range who also want to meet "
            "someone your age. Left empty, every age at this evening suits you "
            "(%(min)s-%(max)s)."
        )
        % {"min": event.min_age, "max": event.max_age}
        if event.uses_curated_registration
        else ""
    )
    return {
        "name": "preferred_age",
        "kind": "range",
        "label": _("Preferred age range"),
        "value": [low or lowest, high or highest],
        "min": lowest,
        "max": highest,
        "help": note,
        "error": " ".join(str(error) for error in errors) or None,
    }


def _preferences_section(form, event):
    """``components/event_preference_fields.html``."""
    fields = [
        _field(
            form,
            "preferred_genders",
            "choices",
            form["preferred_genders"].label,
            options=_choices(form.fields["preferred_genders"]),
            help=_("Select all that apply. Leave empty if you're open to everyone."),
        )
    ]
    if form.gender_only:
        return _section(
            _("Your Social Mixer ticket"),
            _(
                "On the evening, your ticket lists the numbers of the guests you want "
                "to meet who also want to meet you. Your answer is never shown to "
                "other members."
            ),
            *fields,
        )
    fields += [
        _age_range_field(form, event),
        _field(
            form,
            "languages",
            "choices",
            form["languages"].label,
            options=_choices(form.fields["languages"]),
            help=_("Leave empty if any language works for you."),
        ),
    ]
    return _section(
        _("Your speed-dating preferences"),
        _(
            "Used only by the organiser team to compose the tables — never shown to "
            "other members."
        ),
        *fields,
    )


def _sections(event, forms):
    """The questions in the order of ``event_register.html``."""
    form = forms.form
    curated = event.uses_curated_registration
    if "menu_option" in form.fields:
        yield _menu_section(form, event)
    if "dietary_restrictions" in form.fields:
        yield _section(
            f"{_('Dietary Restrictions')} ({_('Optional')})",
            _(
                "This event includes food/drinks. Let us know about any dietary needs "
                "or allergies."
            ),
            _field(
                form,
                "dietary_restrictions",
                "text",
                hint=str(
                    form.fields["dietary_restrictions"].widget.attrs["placeholder"]
                ),
            ),
        )
    if "bringing_guest" in form.fields:
        yield _section(
            _("Guest Information"),
            "",
            _field(form, "bringing_guest", "check", _("I'm bringing a guest")),
            _field(
                form,
                "guest_name",
                "text",
                _("Guest's Name"),
                hint=str(form.fields["guest_name"].widget.attrs["placeholder"]),
                shownWith="bringing_guest",
            ),
        )
    if forms.requires_age_confirmation:
        yield _section(
            _("Age Verification"),
            (
                _("Please confirm your age to apply for this event.")
                if curated
                else _(
                    "Since your profile is not yet verified, please confirm your age "
                    "to register for this event."
                )
            ),
            _field(
                form,
                "age_confirmation",
                "check",
                _("I confirm that I am 18 years or older"),
            ),
        )
    if forms.requires_gender_selection:
        yield _section(
            form["gender"].label,
            "",
            _field(form, "gender", "choice", options=_choices(form.fields["gender"])),
        )
    if forms.preferences is not None:
        yield _preferences_section(forms.preferences, event)


def _form_json(request, event, profile, forms):
    from .views_events import _registration_outlook

    _pools, _pool, waitlisted, reason, _remaining = _registration_outlook(
        event, profile, gender=forms.chosen_gender
    )
    curated = event.uses_curated_registration
    fee = localize(event.registration_fee)
    paid = event.registration_fee > 0
    if curated:
        price = f"{_('Price if selected:')} €{fee}"
        intro = (
            _(
                "Applying is free and does not reserve a place. If a viable group is "
                "formed and you are selected, we will invite you to pay to confirm."
            )
            if paid
            else _(
                "Applying does not reserve a place. If a viable group is formed and "
                "you are selected, we will confirm your place separately."
            )
        )
    else:
        price, intro = f"{_('Event Fee:')} €{fee}", ""
    if curated:
        submit = _("Submit Application")
    elif waitlisted:
        submit = _("Join Waitlist")
    else:
        submit = _("Confirm Registration")
    return {
        "event": _event_json(request, event, full=waitlisted),
        "title": (_("Apply for This Event") if curated else _("Register for Event")),
        "price": price if paid else None,
        "priceNote": (
            _("No payment now; selected applicants are invited to pay.")
            if curated and paid
            else None
        ),
        "intro": intro,
        "warning": (
            _card(
                (
                    _("Your gender group is full")
                    if reason == "pool"
                    else _("Event is Full")
                ),
                _(
                    "You will be added to the waitlist. We'll notify you if a spot "
                    "opens up."
                ),
                "warning",
            )
            if waitlisted and not curated
            else None
        ),
        "sections": list(_sections(event, forms)),
        "error": " ".join(str(e) for e in forms.form.non_field_errors()) or None,
        "submit": submit,
    }


def _form_data(data):
    """The app's answers as a browser would post them."""
    form = QueryDict(mutable=True)
    for name, value in data.items():
        if name == "preferred_age":
            if isinstance(value, list) and len(value) == 2:
                form["preferred_age_min"], form["preferred_age_max"] = map(str, value)
        elif isinstance(value, list):
            form.setlist(name, [str(item) for item in value])
        elif value is True:
            form[name] = "on"
        elif value not in (None, False):
            form[name] = str(value)
    return form


def _done_json(registration, event):
    """``_event_registration_success.html``."""
    position = None
    if registration.status == "applied":
        title = _("Application Received!")
        text = _(
            "The organiser team composes the group before the event. We'll let you "
            "know whether you have a place — you don't need to pay anything yet."
        )
    elif registration.status == "waitlist":
        title = _("You're on the Waitlist!")
        position = registration.get_waitlist_position()
        text = (
            _("Places are offered in order on your group’s waitlist.")
            if event.cache_balanced_teams
            else _(
                "The event is currently full, but we'll notify you if a spot opens up."
            )
        )
        if event.registration_fee > 0 and not registration.payment_confirmed:
            text += " " + _("You pay nothing unless a place opens up for you.")
    elif registration.status == "pending":
        title = _("Your Spot Is Reserved!")
        text = (
            _(
                "Pay €%(amount)s in cash at the door when you arrive. We've emailed "
                "you the details."
            )
            % {"amount": localize(event.registration_fee)}
            if online_payments_paused()
            else _(
                "Complete your payment to confirm your registration. We've emailed "
                "you the details."
            )
        )
    else:
        title = _("You're Registered!")
        text = _("We've sent a confirmation email with all the event details.")
    return {
        "status": registration.status,
        "title": title,
        "text": text,
        "position": position,
        "menu": _menu_json(registration),
        "payment": payment_json(registration, event, None),
    }


def _menu_json(registration):
    """``components/menu_choice_summary.html``."""
    if not registration.menu_option_name:
        return None
    choice = registration.menu_option_name
    if registration.menu_option_price is not None:
        choice += f" — {floatformat(registration.menu_option_price, '-2')} €"
    return {
        "title": _("Your tasting formula"),
        "choice": choice,
        "text": _(
            "Paid on site directly to %(venue)s, separately from your Crush.lu "
            "registration."
        )
        % {"venue": registration.event.location},
    }


def booking(request, event_id):
    return (_book if request.method == "POST" else _show_form)(request, event_id)


@member_get
def _show_form(request, event_id):
    from .views_events import booking_forms, booking_gate

    event, _registration = _visible_event(request, event_id)
    profile, refusal = booking_gate(request, event)
    if refusal is not None:
        return _answer_refusal(refusal)
    forms = booking_forms(request.user, event, profile)
    return JsonResponse(_form_json(request, event, profile, forms))


@member_post
@ratelimit(key="user", rate="5/h", method="POST")
def _book(request, data, event_id):
    """Either ``form`` with what is wrong in it, or ``done``."""
    from .views_events import BookingRefusal, book_event, booking_forms, booking_gate

    event, _registration = _visible_event(request, event_id)
    profile, refusal = booking_gate(request, event)
    if refusal is not None:
        return _answer_refusal(refusal)
    forms = booking_forms(request.user, event, profile, data=_form_data(data))
    if not forms.are_valid():
        return JsonResponse(
            {"form": _form_json(request, event, profile, forms), "done": None}
        )
    booked = book_event(request, event, profile, forms)
    if isinstance(booked, BookingRefusal):
        return _answer_refusal(booked)
    registration, _message = booked
    return JsonResponse({"form": None, "done": _done_json(registration, event)})


# --------------------------------------------------------------------------
# With a booking: cancel, pay, answer
# --------------------------------------------------------------------------


def _own_booking(request, event_id):
    return get_object_or_404(
        EventRegistration.objects.select_related("event", "user"),
        event_id=event_id,
        event__is_published=True,
        user=request.user,
    )


def _outcome_text(outcome):
    """What happens to the money, as ``event_cancel.html`` says it."""
    if outcome.kind == outcome.CREDIT:
        amount = {"amount": floatformat(outcome.amount, 2)}
        if outcome.restores_credit:
            return (
                _(
                    "You'll get %(amount)s EUR back as Crush Credit. It returns to "
                    "your balance with its original expiry dates, so any part that "
                    "has already expired can't be used again."
                )
                % amount
            )
        return (
            _(
                "You'll get %(amount)s EUR back as Crush Credit, ready to use on any "
                "Crush.lu event."
            )
            % amount
        )
    if outcome.kind == outcome.LATE:
        if not outcome.resale_claimable:
            return _(
                "No refund: the event starts in less than %(hours)s hours. Your seat "
                "is released for someone else."
            ) % {"hours": outcome.late_window_hours}
        return _(
            "No refund: the event starts in less than %(hours)s hours. Your seat is "
            "released for someone else, and if someone takes it and pays before the "
            "event starts, you'll get %(share)s EUR back as Crush Credit."
        ) % {
            "hours": outcome.late_window_hours,
            "share": floatformat(outcome.resale_share, 2),
        }
    return _(
        "No payment was recorded for this registration, so no Crush Credit is due."
    )


def _policy_text(policy):
    """``partials/_cancellation_policy_note.html``."""
    if policy["late"]:
        return _(
            "The event starts in less than %(hours)s hours, so cancelling gives no "
            "refund, but you get %(share)s%% back as Crush Credit if someone takes "
            "your seat and pays before the event."
        ) % {"hours": policy["hours"], "share": policy["share_percent"]}
    deadline = timezone.localtime(policy["deadline"])
    return _(
        "Cancel before %(date)s at %(time)s for full Crush Credit. After that "
        "there's no refund, but you get %(share)s%% back as Crush Credit if someone "
        "takes your seat and pays before the event."
    ) % {
        "date": date_format(deadline, "DATE_FORMAT"),
        "time": date_format(deadline, "TIME_FORMAT"),
        "share": policy["share_percent"],
    }


def cancel(request, event_id):
    return (_cancel if request.method == "POST" else _show_cancel)(request, event_id)


@member_get
def _show_cancel(request, event_id):
    from .services.credits import cancellation_outcome, cancellation_policy
    from .views_events import cancel_refusal

    registration = _own_booking(request, event_id)
    event = registration.event
    refusal = cancel_refusal(event, registration)
    if refusal is not None:
        return _answer_refusal(refusal)
    outcome = cancellation_outcome(registration, moment=timezone.now())
    late_claim = outcome.kind == outcome.LATE and outcome.resale_claimable
    return JsonResponse(
        {
            "event": _event_json(request, event, registration),
            "title": _("Cancel Event Registration"),
            "moneyTitle": _("What happens to your payment"),
            "money": _outcome_text(outcome),
            "note": (
                _(
                    "Crush Credit can only be used when your balance covers the full "
                    "price of an event; smaller amounts are added to what you already "
                    "have."
                )
                if late_claim
                else None
            ),
            "policy": (
                {
                    "text": _policy_text(cancellation_policy(event)),
                    "button": _("Read the cancellation policy"),
                    "path": reverse("crush_lu:terms_of_service") + "#tos-events",
                }
                if outcome.kind == outcome.CREDIT
                else None
            ),
            "question": _(
                "Are you sure you want to cancel your registration for this event?"
            ),
            "yes": _("Yes, Cancel Registration"),
            "no": _("Keep my seat"),
            # Sent back with the answer: other terms by then are shown first.
            "outcome": outcome.kind,
        }
    )


@member_post
def _cancel(request, data, event_id):
    from .views_events import BookingRefusal, cancel_booking

    registration = _own_booking(request, event_id)
    done = cancel_booking(
        request, registration.event, registration, data.get("outcome")
    )
    if isinstance(done, BookingRefusal):
        return _answer_refusal(done)
    return JsonResponse({"message": " ".join(str(text) for text in done)})


@member_post
def pay(request, data, event_id):
    """Open a checkout as the website's pay button does.

    ``url`` is the page to pay on; None when Crush Credit has paid already.
    """
    from .views_payments import create_sumup_event_checkout

    registration = _own_booking(request, event_id)
    # It reads ``payment_method`` from the same body.
    answer = create_sumup_event_checkout(request, registration.pk)
    try:
        result = json.loads(answer.content)
    except ValueError:
        result = {}
    page = result.get("widget_url")
    if answer.status_code != 200 or not page:
        return _refused(
            "payment",
            result.get("error")
            or _("An error occurred launching payment. Please try again."),
        )
    if page == reverse("crush_lu:event_detail", args=[event_id]):
        # Nothing left to pay: the event page says what happened.
        page = None
    return JsonResponse(
        {
            "url": page and request.build_absolute_uri(page),
            "message": (
                _("Payment completed successfully!")
                if result.get("paid_with_credit")
                else None
            ),
        }
    )


@member_post
def check_payment(request, data, event_id):
    """Ask the payment provider now, after paying or on "Check again"."""
    from .views_booking_status import check_payment as check

    level, message = check(_own_booking(request, event_id)) or (None, None)
    return JsonResponse({"message": message and str(message), "paid": level == SUCCESS})


@member_post
def coming(request, data, event_id):
    """ "Yes, I'm coming"."""
    from .views_events import ATTENDANCE_THANKS, confirm_attendance

    answered = confirm_attendance(_own_booking(request, event_id))
    return JsonResponse({"message": str(ATTENDANCE_THANKS) if answered else None})
