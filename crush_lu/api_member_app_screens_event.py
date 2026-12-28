"""What the event page of the website says beyond the event screen of the member
app, see ``api_member_app_screens``."""

from datetime import timedelta
from datetime import timezone as dt_timezone
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop as _noop
from django.utils.translation import ngettext

from .api_member_app import _visible_event
from .api_member_app_home import coach_facts
from .api_member_app_screens import (
    act,
    after,
    buttons,
    card,
    chips,
    coach,
    fold,
    heading,
    link,
    links,
    page,
    panel,
    points,
    row,
    rows,
    screen,
    stage,
    stages,
    text,
    to,
)
from .models import CrushProfile


@screen("event_detail")
def event_more(request, data, event_id):
    from .services.event_lobby import CTA_PROMO_ONLY, lobby_cta
    from .views_booking_status import event_confirmation_resend
    from .views_events import (
        _curated_age_range,
        _curated_member_outlook,
        _registration_outlook,
    )

    event, registration = _visible_event(request, event_id)
    if data is not None:
        return after(
            request,
            event_confirmation_resend(request, event_id),
            "crush_lu:event_detail",
            event_id,
        )
    profile = CrushProfile.objects.filter(user=request.user).first()
    viewer = {"user": request.user, "profile": profile, "registration": registration}
    is_past = event.end_time < timezone.now()
    status = registration and registration.status
    age_range = _curated_age_range(event, **viewer)
    outlook = _curated_member_outlook(event, **viewer)
    return page(
        event.title,
        heading(event.title),
        event.is_live
        and card(
            _("This event is happening now"),
            (
                _("Show your ticket at the door to check in.")
                if status in ("confirmed", "attended", "pending")
                else ""
            ),
            "danger",
        ),
        outlook and _group(outlook["group"]),
        _formulas(event, status and registration.menu_option_id),
        not is_past and age_range and _ages(**age_range),
        *(
            []
            if is_past
            else (
                _groups(event, **outlook)
                if outlook
                else [_places(event, status, *_registration_outlook(event, profile))]
            )
        ),
        panel(
            _("Requirements"),
            (event.min_age > 18 or event.max_age < 99)
            and text(
                (
                    _("Open to ages %(min)s-%(max)s")
                    if age_range
                    else _("Ages %(min)s-%(max)s")
                )
                % {"min": event.min_age, "max": event.max_age}
            ),
            text(
                _("Registration deadline: %(deadline)s")
                % {
                    "deadline": date_format(
                        timezone.localtime(event.registration_deadline),
                        "DATETIME_FORMAT",
                    )
                },
                quiet=True,
            ),
        ),
        *_coaches(request, event),
        not is_past and event.enable_activity_voting and _voting(),
        not is_past and event.uses_table_rotation and _format(event),
        lobby_cta(request.user, event, registration=registration) == CTA_PROMO_ONLY
        and panel(
            _("The Event Lobby"),
            text(
                _(
                    "Crush Connect members get a live, members-only lobby at every event — quietly signal who you'd like to meet, and keep the people you both confirm afterwards."
                )
            ),
            buttons(
                to(
                    _("About Crush Connect"),
                    reverse("crush_lu:crush_connect_teaser"),
                    "second",
                )
            ),
        ),
        *(
            [
                fold(_("Add to Calendar"), *_calendars(request, event)),
                not is_past
                and not event.is_cancelled
                and buttons(
                    act(request, _("Email not there? Send it again"), "quiet"),
                ),
            ]
            if status == "confirmed"
            else []
        ),
    )


def _group(group):
    """``components/curated_member_group.html``"""
    if not group:
        return None
    is_locked = group["status"] == "locked"
    return panel(
        _("Your group is final.") if is_locked else _("Your group is provisional."),
        text(
            _(
                "You are in a group of %(size)s people; %(rounds)s rounds are planned; everyone gets at least %(minimum)s mini-dates."
            )
            % {
                "size": group["size"],
                "rounds": group["rounds"],
                "minimum": group["min_dates"],
            }
        ),
        text(
            (
                _(
                    "Groups stay together for the whole evening; this one is locked and will not change."
                )
                if is_locked
                else _(
                    "The group can still change until it is locked before the first round. Your tables appear here once it is final."
                )
            ),
            quiet=True,
        ),
        *([heading(_("Your tables"), small=True)] if group.get("tables") else []),
        *(text(_seat(**slot)) for slot in group.get("tables") or ()),
    )


def _seat(round, table=None, seat=None, **_more):
    if not table:
        return _("Round %(round)s: break") % {"round": round}
    return _("Round %(round)s: table %(table)s, seat %(seat)s") % {
        "round": round,
        "table": table,
        "seat": seat,
    }


def _formulas(event, chosen):
    """``components/event_menu_list.html``. ``chosen``: the member's own."""
    menu = event.menu_showcase
    minimum, featured = menu["minimum"], menu["featured"]
    if not menu["count"]:
        return None
    if minimum:
        words = _(
            "To take part, the %(name)s formula (%(price)s €) is the minimum. Drinks are paid on site directly to %(venue)s, separately from your Crush.lu registration."
        ) % {
            "name": minimum.name,
            "price": minimum.price_display,
            "venue": event.location,
        }
    else:
        words = _(
            "You choose one formula when you sign up. Drinks are paid on site directly to %(venue)s, separately from your Crush.lu registration."
        ) % {"venue": event.location}

    def formula(option, *more):
        more = [option.description, *more]
        if option.pk == chosen:
            more.append(_("Your choice"))
        return row(
            option.name,
            "\n".join(str(words) for words in more if words),
            f"{option.price_display} €",
        )

    return panel(
        f"🍷 {_('Tasting formulas')}",
        text(words),
        rows(
            *(
                [
                    formula(
                        featured,
                        _("The ghost's favourite"),
                        minimum and _("Required to take part"),
                        _("per person, paid on site"),
                    )
                ]
                if featured
                else []
            ),
            *(
                formula(
                    option,
                    minimum
                    and option.price < minimum.price
                    and _("Available instead of the minimum formula"),
                )
                for option in menu["others"]
            ),
        ),
    )


def _places(event, status, pools, own_pool, _waits, reason, _remaining):
    """How many can come, and where only a few places are left
    (``components/gender_pool_availability.html``)."""
    notes = []
    for pool in pools:
        name, spots = pool["label"], pool["remaining"]
        if pool["is_full"] and (pool["limit"] > 0 or pool["confirmed"] > 0):
            notes.append(_("%(name)s: full") % {"name": name})
        elif pool["almost_full"]:
            notes.append(
                ngettext(
                    "%(name)s: %(spots)s spot left",
                    "%(name)s: %(spots)s spots left",
                    spots,
                )
                % {"name": name, "spots": spots}
            )
    if status or not own_pool:
        own = ""
    elif reason == "total":
        own = _("The event is fully booked — you can still join the waitlist.")
    elif reason == "pool":
        own = _(
            "All spots for your gender group are taken — you can still join the waitlist."
        )
    elif own_pool["almost_full"]:
        own = ngettext(
            "%(spots)s spot left for you.",
            "%(spots)s spots left for you.",
            own_pool["remaining"],
        ) % {"spots": own_pool["remaining"]}
    else:
        own = ""
    return panel(
        _("Capacity"),
        text(_("Max participants: %(max)s") % {"max": event.max_participants}),
        event.cache_balanced_teams
        and text(
            "\n".join(
                [
                    _("This walk has four places for women and four for men."),
                    _("Women and men have separate waitlists."),
                ]
            )
        ),
        chips(notes, "warning"),
        text(own),
    )


_MATCHES = {
    "profile_incomplete": _noop(
        "Add your gender and date of birth to your profile to see how well the current applicants match your preferences."
    ),
    "few": _noop(
        "Few of the current applicants match your preferences; widening them helps."
    ),
    "half": _noop(
        "About half an evening's worth of the current applicants match your preferences."
    ),
    "evening": _noop(
        "Enough of the current applicants match your preferences to fill an evening."
    ),
    "multiple": _noop(
        "Enough of the current applicants match your preferences for more than one group."
    ),
}


def _groups(
    event,
    *,
    application_open,
    already_applied,
    selection_closed,
    interest_state,
    viewer_match,
    several_first_timers,
    mostly_verified,
    group,
    group_size,
    planned_groups,
    max_groups,
    parallel_groups_possible,
):
    """``components/curated_group_outlook.html``"""
    has_fee = event.registration_fee > 0
    if application_open and not group and not already_applied:
        deadline = date_format(
            timezone.localtime(event.registration_deadline), "DATETIME_FORMAT"
        )
        yield panel(
            (
                _("Apply for a place — no payment now")
                if has_fee
                else _("Apply for a place")
            ),
            stages(
                stage(
                    _("Apply by %(deadline)s; applying does not reserve a place.")
                    % {"deadline": deadline}
                ),
                stage(
                    _(
                        "After applications close, we form groups around mutual preferences."
                    )
                ),
                stage(
                    _(
                        "If selected for a viable group, you will be invited to pay to confirm."
                    )
                    if has_fee
                    else _(
                        "If selected for a viable group, we will confirm your place separately."
                    )
                ),
            ),
        )
    if application_open:
        state = (
            _(
                "The overall application pool is large enough to explore group combinations."
            )
            if interest_state == "exploring"
            else _("Applications are open and the overall pool is still building.")
        )
    elif group or event.is_cancelled or selection_closed:
        state = _("Applications closed")
    else:
        state = _("Applications have closed. The organiser is reviewing group options.")
    if not group_size:
        size = [
            _(
                "The group size and number of groups will be set after applications are reviewed."
            )
        ]
    else:
        size = [
            _("Groups are designed for around %(size)s people.") % {"size": group_size}
        ]
        if planned_groups:
            size.append(
                ngettext(
                    "The organiser currently plans one group, subject to compatible applications and a viable round schedule.",
                    "The organiser currently plans %(count)s groups, subject to compatible applications and a viable round schedule.",
                    planned_groups,
                )
                % {"count": planned_groups}
            )
        elif parallel_groups_possible:
            size.append(
                ngettext(
                    "The venue can host up to one group.",
                    "The venue can host up to %(count)s parallel groups.",
                    max_groups,
                )
                % {"count": max_groups}
            )
        else:
            size.append(_("One flexible group can run at the venue."))
    yield panel(
        _("Flexible groups"),
        text(state),
        viewer_match and text(_(_MATCHES[viewer_match])),
        chips(
            [
                *([_("Several first-timers have applied.")] * several_first_timers),
                *([_("Most applicants are verified.")] * mostly_verified),
            ]
        ),
        fold(
            _("How flexible groups work"),
            text("\n".join(size)),
            group_size
            and points(
                _(
                    "Applying does not reserve a place. Selection depends on mutual preferences producing a viable round schedule, and a place is not guaranteed."
                ),
                (
                    _(
                        "If selected for a viable provisional group, you will be invited to pay. You are not charged when you apply."
                    )
                    if has_fee
                    else _(
                        "If selected for a viable provisional group, you will receive a separate confirmation."
                    )
                ),
                _(
                    "Every finalized group is scheduled to give each participant at least five mutually compatible mini-dates, with seven as the goal."
                ),
                _(
                    "Groups are finalized before the first round and stay together for the whole evening."
                ),
            ),
        ),
    )


def _ages(min, max, own_source, own_outside, own_min=None, own_max=None, **_more):
    """``components/curated_age_range.html``"""
    evening, own = {"min": min, "max": max}, {"lo": own_min, "hi": own_max}
    if own_outside:
        words = _(
            "Your age range (%(lo)s-%(hi)s) doesn't overlap with this evening's ages (%(min)s-%(max)s), so it would give you no dates."
        ) % {**own, **evening}
    elif own_source == "application":
        words = _("You asked to meet people aged %(lo)s-%(hi)s.") % own
    elif own_source == "saved":
        words = (
            _(
                "Your saved preferences: ages %(lo)s-%(hi)s. You can change them when you apply."
            )
            % own
        )
    else:
        words = None
    return panel(
        _("You choose who you meet"),
        text(
            _(
                "The evening is open to ages %(min)s-%(max)s, but you won't date all of them. When you apply, you choose the ages you'd like to meet. Each of your dates is with someone in that range who also wants to meet someone your age."
            )
            % evening
        ),
        words and text(words),
    )


def _coaches(request, event):
    team = list(event.coaches.filter(is_active=True).select_related("user"))
    if team:
        yield heading(_("Your Event Coaches"), small=True)
    for member in team:
        yield coach(coach_facts(request, member), note=_("Crush Coach"))


def _voting():
    return panel(
        _("How The Event Works"),
        text(_("Interactive Activity Voting:")),
        points(
            _(
                "15 minutes after the event starts, you'll vote on which activity format to do"
            ),
            _("Choose from Speed Dating, 90-Second Presentations, or Mystery Event"),
            _("Voting lasts 30 minutes - everyone participates!"),
            _("The winning activity determines how the event flows"),
            _("After the event, connect with people you clicked with"),
        ),
    )


def _format(event):
    if event.event_type == "single_parents":
        return panel(
            _("Single Parents Night format"),
            points(
                _("Tables of 4 (2 men + 2 women), new faces at every round"),
                _(
                    "Six short rounds, each with a theme, open questions and a mini-challenge"
                ),
                _(
                    "Your table's answers appear on the big screen, no scores and no competition"
                ),
                _("Afterwards, connect with people you clicked with!"),
            ),
        )
    return panel(
        _("Quiz Night Format"),
        points(
            _("Teams of 4 at each table (2 men + 2 women)"),
            _("Women rotate between tables after each round"),
            _("The host reads questions and scores each table"),
            _("Your personal score follows you when you switch tables"),
            _("After the quiz, connect with people you clicked with!"),
        ),
    )


def _calendars(request, event):
    """``partials/_add_to_calendar_js.html``"""
    starts = event.date_time.astimezone(dt_timezone.utc)
    ends = starts + timedelta(minutes=event.duration_minutes)
    path = reverse("crush_lu:event_detail", args=[event.pk])
    words = f"{event.description}\n\n{request.build_absolute_uri(path)}"
    place = f"{event.location}, {event.full_address}"
    first, last = (f"{day:%Y%m%dT%H%M%SZ}" for day in (starts, ends))
    yield links(
        link(
            _("Google Calendar"),
            "https://calendar.google.com/calendar/render?"
            + urlencode(
                {
                    "action": "TEMPLATE",
                    "text": event.title,
                    "dates": f"{first}/{last}",
                    "details": words,
                    "location": place,
                }
            ),
        ),
        link(
            _("Outlook Calendar"),
            "https://outlook.live.com/calendar/0/deeplink/compose?"
            + urlencode(
                {
                    "subject": event.title,
                    "startdt": f"{starts:%Y-%m-%dT%H:%M:%SZ}",
                    "enddt": f"{ends:%Y-%m-%dT%H:%M:%SZ}",
                    "body": words,
                    "location": place,
                    "path": "/calendar/action/compose",
                    "rru": "addevent",
                }
            ),
        ),
        link(
            _("Yahoo Calendar"),
            "https://calendar.yahoo.com/?"
            + urlencode(
                {
                    "v": 60,
                    "title": event.title,
                    "st": first,
                    "et": last,
                    "desc": words,
                    "in_loc": place,
                }
            ),
        ),
        link(
            _("Apple Calendar (.ics)"),
            reverse("crush_lu:event_calendar_download", args=[event.pk]),
        ),
    )
