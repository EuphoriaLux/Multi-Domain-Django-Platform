"""Coaching, Premium, rewards and the founders' campaign as screens of the
member app, see ``api_member_app_screens``.

The app sells nothing but places at events: where a page has a price or a way to
pay for Premium or a contribution, the app says that this happens outside of it.
That is what the website does in the native apps too while they may not sell
(``ios_app_utils.native_commerce_suppressed``). Should they start to, Google and
Apple want their own payment for it, which a screen here cannot do.

In the iPhone app Premium does not exist at all (``premium_hidden``).
"""

from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format, localize
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from .api_member_app import _error
from .api_member_app_home import coach_facts, membership_json
from .api_member_app_screens import (
    act,
    bar,
    buttons,
    card,
    chips,
    coach,
    done,
    facts,
    fold,
    follow,
    heading,
    link,
    links,
    membership_card,
    page,
    panel,
    points,
    row,
    rows,
    said,
    screen,
    stage,
    stages,
    table,
    text,
    to,
)
from .ios_app_utils import premium_hidden
from .templatetags.crush_price import price


def _outside_the_app():
    return _("Available outside the mobile app")


def _events_button():
    return to(_("Browse Events"), reverse("crush_lu:event_list"))


def _support_button():
    return to(
        _("Contact support about your Premium payment"), reverse("crush_lu:support")
    )


def _after(request, response, here):
    """What the page would do after an answer. The app stays on this screen when
    the page comes back to it (``here``)."""
    path = None if response.url == reverse(here) else response.url
    return done(said(request), path=path)


# --------------------------------------------------------------------------
# Coaching
# --------------------------------------------------------------------------


def _staff_preview_card():
    return card(
        "",
        _(
            "Staff preview: members see this page only with Crush Premium, once "
            "coaching offers are switched on."
        ),
        "warning",
    )


def _lessons_text():
    return _(
        "Short lessons and missions with our coaches, to help you get ready for "
        "dating. Along the way you unlock a personal presentation made with a "
        "coach and selected blind dates organised by Crush.lu."
    )


def _offer_words(offer):
    return [
        offer.get_format_display(),
        _("%(minutes)s min") % {"minutes": offer.duration_minutes},
        pgettext("price", "Free") if offer.is_free else price(offer.price),
    ]


@screen("coaching")
def coaching(request, data):
    from .views_crush_id import (
        _staff_preview,
        _upcoming_coaching_workshops,
        _visible_offers_with_coaches,
        coaching_access,
    )

    title = _("Coaching")
    access = coaching_access(request.user, hide_premium=premium_hidden(request))
    if access == "soon":
        return page(
            title,
            chips([_("Coming in 2027")]),
            heading(_("Crush Coaching")),
            text(_lessons_text()),
            text(
                _(
                    "We will let you know when it opens. Until then, come and meet "
                    "people at one of our events."
                )
            ),
            buttons(_events_button()),
        )
    if access == "premium_only":
        return page(
            title,
            chips([_("Crush Premium")]),
            heading(_("Crush Coaching")),
            text(
                _(
                    "One-to-one sessions and workshops with our coaches are part "
                    "of Crush Premium."
                )
            ),
            text(
                _(
                    "Go Premium to see the coaching sessions and book one with a "
                    "coach."
                )
            ),
            buttons(
                to(_("Discover Crush Premium"), reverse("crush_lu:premium_overview")),
                _events_button(),
            ),
        )
    offers = list(_visible_offers_with_coaches())
    workshops = _upcoming_coaching_workshops(request.user)
    return page(
        title,
        _staff_preview(request.user) and _staff_preview_card(),
        heading(_("Get ready for dating with a coach")),
        text(
            _(
                "Talk to one of our coaches one to one, or join a small workshop. "
                "Our coaches know the Luxembourg dating scene and meet our members "
                "at every event."
            )
        ),
        heading(_("Talk to a coach"), small=True),
        *(_offer_panel(offer) for offer in offers),
        not offers
        and text(_("No coaching sessions are open yet. Please check back soon.")),
        heading(_("Workshops"), small=True),
        links(*(_workshop_link(event) for event in workshops)),
        not workshops
        and text(
            _(
                "No workshop is planned right now. Until then, come and meet "
                "people at one of our events."
            )
        ),
        not workshops and buttons(_events_button()),
        card(_("Coming in 2027"), _lessons_text()),
    )


def _offer_panel(offer):
    count = len(offer.active_coaches)
    return panel(
        offer.title,
        chips(_offer_words(offer)),
        text(offer.description),
        text(
            ngettext(
                "%(counter)s coach offers this",
                "%(counter)s coaches offer this",
                count,
            )
            % {"counter": count},
            quiet=True,
        ),
        buttons(
            to(
                _("Choose a coach"),
                reverse("crush_lu:coaching_offer", args=[offer.pk]),
            )
        ),
    )


def _workshop_link(event):
    when = date_format(timezone.localtime(event.date_time), "DATE_FORMAT")
    return link(
        event.title,
        reverse("crush_lu:event_detail", args=[event.pk]),
        f"{when}, {event.location}",
        "calendar",
    )


@screen("coaching_offer")
def coaching_offer(request, data, offer_id):
    from .views_crush_id import (
        _staff_preview,
        _visible_offers_with_coaches,
        coaching_access,
        coaching_offer_detail,
    )

    hide_premium = premium_hidden(request)
    if coaching_access(request.user, hide_premium=hide_premium) != "offers":
        return follow(request, coaching_offer_detail(request, offer_id))
    offer = get_object_or_404(_visible_offers_with_coaches(), pk=offer_id)
    return page(
        _("Coaching"),
        _staff_preview(request.user) and _staff_preview_card(),
        heading(offer.title),
        chips(_offer_words(offer)),
        text(offer.description),
        heading(_("Choose your coach"), small=True),
        text(
            _(
                "Pick the coach you would like to talk to. Next you choose a time, "
                "or the coach calls you back to set one."
            )
        ),
        *(
            coach(
                coach_facts(request, who),
                (
                    _("You send a request and the coach calls you back to set a time.")
                    if who.coaching_by_callback
                    else ""
                ),
                note=_("Booking opens soon"),
            )
            for who in offer.active_coaches
        ),
        not offer.active_coaches
        and text(
            _(
                "No coach is available for this session right now. Please check "
                "back soon."
            )
        ),
    )


# --------------------------------------------------------------------------
# Premium
# --------------------------------------------------------------------------


def _payment_card(state):
    """A payment that the team has to look into, if there is one."""
    from .services.premium_recovery import member_notice

    if case := state.get("premium_recovery_case"):
        return card("", member_notice(case.payment), "warning")
    if state["pending_premium_state"] == "paid":
        words = _("We have already received a payment for your Premium request.")
        return card("", words, "warning", _support_button())
    if state["premium_purchase_blocked"]:
        return buttons(_support_button())
    return None


@screen("premium_overview")
def premium(request, data):
    """Nothing to send here: the interest list is not offered in the apps."""
    from .views_premium import _leave_premium, premium_overview_context

    if premium_hidden(request):
        return follow(request, _leave_premium(request))
    state = premium_overview_context(request.user)
    return page(
        _("Crush.lu Premium"),
        heading(_("A coach by your side, until it works.")),
        text(
            _(
                "Events and Crush Connect let you meet people on your own. Premium "
                "adds a real coach who gets to know you, meets you in person and "
                "introduces you to people who fit."
            )
        ),
        state["is_premium"] and chips([_("You are Premium")], "success"),
        *_how_premium_starts(),
        *_what_premium_includes(state),
        _premium_table(),
        state["founders_campaign_link"]
        and card(
            _("Become a founding member"),
            _(
                "Help us turn Crush.lu into a real company. Become a founding "
                "member from €10."
            ),
            "info",
            to(
                _("See the founders' campaign"),
                reverse("crush_lu:founders_campaign"),
            ),
        ),
        *_joining_premium(state),
        heading(_("Questions"), small=True),
        *_premium_questions(),
    )


def _how_premium_starts():
    yield heading(_("How Premium starts"), small=True)
    yield text(_("Three steps, all with the same coach."), quiet=True)
    yield stages(
        stage(
            _("A first call with your coach"),
            _(
                "You choose your coach and talk it through: who you are, what you "
                "are looking for, and whether Premium is right for you."
            ),
        ),
        stage(
            pgettext("member status", "Verified in person"),
            _(
                "Your coach meets you in real life, and you earn the gold “Met in "
                "person” badge. For each introduction you see how that person was "
                "verified; a gold badge means a coach has met them too."
            ),
        ),
        stage(
            _("Your first introduction"),
            _(
                "Your coach proposes someone and tells you why. If you both say "
                "yes, your coach helps you set up the first date."
            ),
        ),
    )


def _what_premium_includes(state):
    yield heading(_("What Premium includes"), small=True)
    yield panel(
        _("1:1 coaching"),
        text(
            _(
                "Private sessions with your coach: your profile, your first dates, "
                "what keeps getting in the way."
            )
        ),
        state["coaching_open"]
        and buttons(to(_("See coaching"), reverse("crush_lu:coaching"), "second")),
    )
    yield panel(
        _("Coach-curated workshops"),
        text(
            _(
                "Small-group workshops chosen and led by our coaches, for Premium "
                "members only."
            )
        ),
    )
    yield panel(
        _("Introductions chosen by your coach"),
        text(
            _(
                "No endless browsing. Your coach proposes people with a verified "
                "profile, shows how each one was verified and explains each choice."
            )
        ),
    )
    yield panel(
        _("Reserved event seats"),
        text(
            _(
                "Some seats at our events are kept for Premium members, so a full "
                "event is not the end of the story."
            )
        ),
    )
    yield panel(
        _("Crush Connect is part of Premium"),
        text(
            _(
                "Crush Connect is our online way to meet verified members between "
                "events: a small set of people each Connect Week, and one "
                "deliberate request."
            )
        ),
        text(
            _(
                "The Crush Connect open beta runs until Premium opens in early "
                "2027. After that, Crush Connect is included in Premium."
            )
        ),
        text(_("Already in the beta? We will write to you before it closes.")),
        buttons(
            to(
                _("About Crush Connect"),
                reverse("crush_lu:crush_connect_teaser"),
                "second",
            )
        ),
    )


def _premium_table():
    return panel(
        _("Free vs Premium"),
        table(
            (pgettext("price", "Free"), _("Premium")),
            (_("Events: quiz nights, mixers, speed dating"), True, True),
            (_("My Crush: say yes or no to the people you met"), True, True),
            (_("Crush Connect"), _("Open beta until Premium opens"), True),
            (_("Personal coach"), False, True),
            (_("1:1 coaching and workshops"), False, True),
            (_("Introductions chosen by your coach"), False, True),
            (_("Reserved event seats"), False, True),
            no=_("Not included"),
        ),
    )


def _joining_premium(state):
    problem = _payment_card(state)
    if state["is_premium"]:
        yield heading(_("You are Premium"), small=True)
        yield text(_("Your coach is on your dashboard."))
        yield buttons(to(_("Go to my dashboard"), reverse("crush_lu:dashboard")))
        yield state["premium_recovery_case"] and problem
    elif problem:
        yield heading(_("Your Premium request"), small=True)
        yield problem
    else:
        yield card(_("Joining Premium"), _outside_the_app())


def _premium_questions():
    yield fold(
        _("Do I need Premium to come to events?"),
        text(
            _(
                "No. Events are open to every approved member, and so is My Crush "
                "after each event."
            )
        ),
    )
    yield fold(
        _("Is a LuxID check the same as meeting in person?"),
        text(
            _(
                "No. “Identity verified” means LuxID confirmed your identity "
                "online. A gold “Met in person” badge means that a Crush Coach has "
                "physically met this member at a Crush.lu event. A video call with "
                "a coach is never shown as an in-person meeting."
            )
        ),
    )
    yield fold(
        _("Is there a call with a coach for free members?"),
        text(
            _(
                "No. The first call and everything that follows with a coach is "
                "part of Premium. Free members meet our coaches at events."
            )
        ),
    )
    yield fold(
        _("How long does my coach stay with me?"),
        text(
            _(
                "For as long as you are Premium. The goal is simple: that you meet "
                "someone."
            )
        ),
    )


@screen("premium_choose_coach")
def choose_coach(request, data):
    from .views_premium import (
        choose_coach_context,
        premium_cancel_membership,
        premium_select_coach,
    )

    if data is not None:
        if data.get("cancel"):
            answer = premium_cancel_membership(request)
        elif isinstance(data.get("coach"), int):
            answer = premium_select_coach(request, data["coach"])
        else:
            return _error("invalid_request", 400)
        return _after(request, answer, "crush_lu:premium_choose_coach")

    state = choose_coach_context(request)
    if not isinstance(state, dict):
        return follow(request, state)
    received = _("We have already received a payment for your Premium request.")
    if case := state.get("premium_recovery_case"):
        from .services.premium_recovery import member_notice

        choices = [card("", member_notice(case.payment), "warning")]
    elif state.get("fresh_request_blocked"):
        choices = [card(_("Payment received"), received, "warning")]
    else:
        choices = (
            [_coach_to_choose(request, who) for who in state["coaches"]]
            or not state.get("founder_waiting")
            and [
                text(
                    _(
                        "No coaches are taking on new premium members right now. "
                        "Please check back soon."
                    )
                )
            ]
        )
    return page(
        _("Choose your coach"),
        heading(_("Go Premium — choose your coach")),
        text(
            _(
                "Pick the coach you'd like by your side. They'll assist you at "
                "events to help you find your Crush."
            )
        ),
        state.get("founder_membership") and _founder_card(state),
        state.get("pending_membership") and _pending_card(request, state, received),
        *(choices or []),
    )


def _coach_to_choose(request, who):
    name = who.user.first_name or _("this coach")
    return coach(
        coach_facts(request, who),
        "",
        act(
            request,
            _("Choose %(coach_name)s") % {"coach_name": name},
            coach=who.pk,
        ),
    )


def _founder_card(state):
    ends = state["founder_membership"].current_period_end
    waits = (
        _(
            "All coaches are full right now. Your Premium is already active, and "
            "you are number %(position)s on the waiting list for a personal coach. "
            "Check back here: you can choose a coach as soon as a place is free."
        )
        % {"position": state["founder_waitlist_position"]}
        if state["founder_waiting"]
        else _(
            "Choose your personal coach to complete your Premium onboarding. "
            "Nothing more to pay."
        )
    )
    return card(
        _("Your founders' contribution covers Premium until %(end)s.")
        % {"end": date_format(ends, "j F Y")},
        waits,
        "success",
    )


def _pending_card(request, state, received):
    chosen = _("You've chosen %(coach_name)s — payment pending.") % {
        "coach_name": state["pending_membership"].coach.user.first_name
    }
    if state["pending_premium_state"] == "paid":
        return card(_("Payment received"), received, "success")
    words = (
        _("Premium is invite-only during the beta.")
        if state["pending_premium_state"] == "manage"
        else _outside_the_app()
    )
    return card(
        chosen, words, "info", act(request, _("Cancel request"), "second", cancel=True)
    )


# --------------------------------------------------------------------------
# Membership and rewards
# --------------------------------------------------------------------------


@screen("membership")
def membership(request, data):
    from .views import membership_context
    from .views_premium import premium_cancel_renewal, premium_resume_renewal

    if data is not None:
        renewal = {"stop": premium_cancel_renewal, "keep": premium_resume_renewal}.get(
            data.get("renewal")
        )
        if renewal is None:
            return _error("invalid_request", 400)
        return _after(request, renewal(request), "crush_lu:membership")

    state = membership_context(request)
    profile = state["profile"]
    current = next(
        tier for tier in state["tiers"] if tier["key"] == state["current_tier"]
    )
    return page(
        _("Membership"),
        *_plans(request, state),
        heading(pgettext("membership page section", "Rewards")),
        text(
            _(
                "Get your digital membership card, earn rewards, and unlock "
                "exclusive benefits by inviting friends."
            )
        ),
        profile
        and panel(
            profile.display_name,
            chips([f"{current['emoji']} {current['name']}"]),
            text(f"{_('Points:')} {state['current_points']}"),
        ),
        profile and membership_card(membership_json(request, profile)),
        heading(_("Reward Levels"), small=True),
        *(_reward_level(tier, tier is current) for tier in state["tiers"]),
        heading(_("How to Earn Points"), small=True),
        rows(
            row(
                _("Invite Friends"),
                _("Earn 100 points when a friend signs up using your referral link."),
                f"+100 {_('points')}",
            ),
            row(
                _("Profile Approved"),
                _(
                    "Earn 50 bonus points when your referred friend's profile is approved."
                ),
                f"+50 {_('points')}",
            ),
            row(
                _("Attend Events"),
                _("Coming soon: Earn points by attending Crush.lu events."),
                _("Coming Soon"),
            ),
        ),
    )


def _reward_level(tier, is_current):
    reached = (
        f"{tier['points']} {_('points')}" if tier["points"] else _("Starting tier")
    )
    return panel(
        f"{tier['emoji']} {tier['name']}",
        text(reached, quiet=True),
        points(*tier["benefits"]),
        is_current and chips([_("Current")], "success"),
    )


def _plans(request, state):
    """What the member has and what Premium adds. The iPhone app knows no plans,
    only a payment that was taken on the website and is not settled."""
    problem = _payment_card(state)
    if premium_hidden(request):
        if state["premium_recovery_case"]:
            yield problem
        elif state["pending_premium_state"] == "paid":
            yield buttons(to(_("Contact support"), reverse("crush_lu:support")))
        return
    yield heading(_("Free vs Premium"))
    yield panel(
        _("Standard"),
        text(_("Free account")),
        text(_("Events from €0"), quiet=True),
        points(
            _("Verified profile"),
            _("Browse & buy event tickets"),
            _("Meet people face-to-face"),
            _("Post-event connections"),
            _("In the Mix — discoverable in Crush Connect"),
        ),
        buttons(
            to(_("Browse Events"), reverse("crush_lu:event_list"), "second"),
        ),
    )
    yield panel(
        _("Premium"),
        state["is_premium"] and chips([_("Your plan")], "success"),
        points(
            _("Everything in Standard"),
            _("Personal coach"),
            _("In-person verification before the event"),
            _("Reserved event seats"),
            _("Crush Connect — Connect Week + human Coach Pick"),
        ),
        *(_renewal(request, state) if state["is_premium"] else ()),
        problem if state["premium_recovery_case"] or not state["is_premium"] else None,
        not state["is_premium"]
        and not problem
        and text(_outside_the_app(), quiet=True),
    )


def _renewal(request, state):
    current = state["active_premium_membership"]
    if current is None or current.current_period_end is None:
        return
    date = {"date": date_format(current.current_period_end, "DATE_FORMAT")}
    if current.renewal_overdue:
        yield text(
            _(
                "Your renewal payment is due. Premium stays active for a few more "
                "days."
            )
        )
    elif current.cancel_at_period_end:
        yield text(_("Your Premium ends on %(date)s and will not renew.") % date)
        yield buttons(act(request, _("Keep Premium"), renewal="keep"))
    else:
        yield text(_("Renews on %(date)s.") % date)
        yield buttons(act(request, _("Cancel renewal"), "second", renewal="stop"))


# --------------------------------------------------------------------------
# The founders' campaign
# --------------------------------------------------------------------------


@screen("founders_campaign")
def founders(request, data):
    from .views_founders import campaign_context

    state = campaign_context(request)
    goal = {"goal": price(state["goal"])}
    return page(
        _("Founders"),
        state["staff_preview"]
        and card(
            "",
            _(
                "Preview: only staff see this page, and nobody can pay yet. "
                "Members get a “page not found” until the founders' campaign is "
                "switched on."
            ),
            "warning",
        ),
        heading(_("Help us turn Crush.lu into a real company.")),
        text(
            _(
                "Become a founding member from €10. Crush Premium unlocks for you "
                "the moment you contribute."
            )
        ),
        state["is_founder"]
        and card(
            _("You are a founder. Thank you!"),
            "",
            "success",
            state["founder_waiting_coach"]
            and to(
                _("Choose your personal coach"),
                reverse("crush_lu:premium_choose_coach"),
            ),
        ),
        panel(
            "",
            bar(
                f"{price(state['raised'])} {_('of %(goal)s') % goal}",
                _("%(pct)s%% funded. %(remaining)s to go.")
                % {"pct": state["pct"], "remaining": price(state["remaining"])},
                state["pct"] / 100,
            ),
            facts(
                (_("founders"), localize(state["founder_count"])),
                (_("days left"), state["days_left"]),
                (
                    _("coach places left"),
                    state["has_coach_tiers"] and str(state["coach_places_left"]),
                ),
            ),
            text(
                _("Your reward starts at once, whether or not the goal is reached."),
                quiet=True,
            ),
        ),
        links(
            link(
                _("What is in Crush Premium?"),
                reverse("crush_lu:premium_overview"),
                icon="star",
            )
        ),
        rows(
            row(
                _("1. You contribute"),
                _("Choose a tier from €10. Pay by card or bank, like an event ticket."),
            ),
            row(
                _("2. Premium unlocks"),
                _(
                    "Crush Connect stays open for you, with Premium workshops and "
                    "reserved event seats."
                ),
            ),
            row(
                _("3. At %(goal)s we found the company") % goal,
                _("Crush.lu becomes an S.à r.l. and the €10 entry closes."),
            ),
        ),
        *_tiers(state),
        *_where_the_money_goes(state, goal),
        *_founders_wall(state),
        *_founders_questions(state["campaign"]),
    )


def _tiers(state):
    campaign = state["campaign"]
    yield heading(_("Choose your tier"), small=True)
    yield text(
        _(
            "One-time contributions. Each tier includes everything in the tiers "
            "before it."
        ),
        quiet=True,
    )
    for item in state["tiers"]:
        tier, left = item["tier"], item["places_left"]
        if left is None:
            places = _("Open")
        elif item["sold_out"]:
            places = _("Sold out")
        else:
            places = _("%(left)s of %(limit)s left") % {
                "left": left,
                "limit": tier.places_limit,
            }
        yield panel(
            tier.name, chips([price(tier.price), places]), points(*item["perks"])
        )
    if state["can_pay"]:
        yield card("", _outside_the_app())
    elif state["is_open"]:
        yield card("", _("Contributions open soon."))
    else:
        start = date_format(timezone.localtime(campaign.starts_at), "j F Y")
        yield card("", _("Contributions open on %(start)s.") % {"start": start})
    yield text(
        _(
            "Coach time is limited. Personal coach places are given in the order "
            "people contribute."
        ),
        quiet=True,
    )
    if campaign.seller_name:
        seller = _("Seller: %(seller)s") % {"seller": campaign.seller_name}
        if campaign.seller_details:
            seller = f"{seller}, {campaign.seller_details}"
        yield text(f"{seller}. {campaign.vat_note}".strip(), quiet=True)


def _where_the_money_goes(state, goal):
    yield heading(_("Where the money goes"), small=True)
    yield text(
        _(
            "Founding a company in Luxembourg has a fixed price. That price is our "
            "goal, nothing more."
        )
    )
    yield facts(
        (_("Share capital of the S.à r.l."), price(12000)),
        (_("Notary and registration"), price(1000)),
        (_("Goal"), goal["goal"]),
    )
    yield text(
        _(
            "Every month until launch, founders get a short report: what came in, "
            "what was spent, what comes next."
        )
    )
    yield heading(_("What happens at %(goal)s") % goal, small=True)
    yield stages(
        stage(
            _("The company is founded"),
            _("Crush.lu S.à r.l., at the notary in Luxembourg."),
        ),
        stage(
            _("The €10 entry closes"),
            _(
                "Premium moves to its regular price. Founders keep their months and "
                "their badge."
            ),
        ),
        stage(
            _("Premium launches in full"),
            _("Personal coach, 1:1 coaching, workshops and Crush Connect."),
        ),
        stage(
            _("You see the plan"),
            _(
                "Founders receive the business plan: income, costs and how Crush.lu "
                "stays sustainable."
            ),
        ),
    )


def _founders_wall(state):
    yield heading(_("Founders' wall"), small=True)
    yield text(
        _("Everyone who contributes can add their first name here. It is " "optional.")
    )
    names = list(state["wall"])
    if more := state["more_founders"]:
        names.append(
            ngettext("and %(counter)s more", "and %(counter)s more", more)
            % {"counter": more}
        )
    yield chips(names) if names else text(_("Be the first name on the wall."))
    if state["partners"]:
        yield heading(_("Partners"), small=True)
        yield chips(state["partners"])
    yield panel(
        _("Want to become a shareholder?"),
        text(
            _(
                "A small number of patrons and partners can join the company "
                "itself. This is agreed in person, not bought online."
            )
        ),
        buttons(to(_("Talk to us"), "mailto:hello@crush.lu", "second")),
    )


def _founders_questions(campaign):
    yield heading(_("Questions"), small=True)
    yield fold(
        _("What if the goal is not reached?"),
        text(
            _(
                "Your reward is yours from the day you contribute. If we are short "
                "at the end date, we extend the campaign once and tell every "
                "founder what happens next."
            )
        ),
    )
    yield fold(
        _("Do I get shares for my contribution?"),
        text(
            _(
                "No. A contribution buys the rewards of its tier. Shares are only "
                "possible through a personal agreement with a few patrons and "
                "partners."
            )
        ),
    )
    if campaign.seller_name:
        yield fold(
            _("Who receives my money?"),
            text(
                _(
                    "%(seller)s receives the contributions and provides the rewards "
                    "of every tier."
                )
                % {"seller": campaign.seller_name}
            ),
        )
    yield fold(
        _("Do I need to contribute to come to events?"),
        text(_("No. Events and My Crush stay open to every approved member.")),
    )
    yield fold(
        _("I am in the Crush Connect open beta. What changes?"),
        text(
            _(
                "The open beta stays open until Premium opens in early 2027. After "
                "that, Crush Connect stays open for founding members, from €10."
            )
        ),
    )
