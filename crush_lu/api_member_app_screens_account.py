"""Account, own data and help as screens of the member app, see
``api_member_app_screens``.

The list "Account" itself is a screen written in Dart
(``mobile/app/lib/src/screens/account_page.dart``), because it also holds what
belongs to the phone: the language, the appearance and signing out.
"""

from allauth.account.internal.flows.password_change import finalize_password_change
from allauth.core import ratelimit as allauth_ratelimit
from django.contrib import messages
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import strip_tags
from django.utils.translation import gettext as _

from .api_android_app import PREFERENCE_MAP
from .api_member_app import _error, _refused
from .api_member_app_form import field_json, form_data, section_json
from .api_member_app_screens import (
    act,
    buttons,
    card,
    chips,
    done,
    facts,
    fold,
    follow,
    form,
    go_to,
    heading,
    link,
    links,
    notice,
    page,
    panel,
    phone_alerts,
    points,
    row,
    rows,
    said,
    screen,
    signed_out,
    switch,
    switches,
    text,
    to,
)
from .context_processors import site_config_context
from .models import AndroidAppDevice, CrushProfile, EmailPreference
from .views_account import (
    ACCOUNT_DELETED,
    MESSAGE_PREFERENCES,
    PROFILE_DELETED,
    account_settings_url,
)

SUPPORT_MAIL = "mailto:support@crush.lu"


def _date(moment):
    return date_format(timezone.localtime(moment), "DATE_FORMAT") if moment else ""


def _profile(request):
    return CrushProfile.objects.filter(user=request.user).first()


# --------------------------------------------------------------------------
# The parts of "Account"
# --------------------------------------------------------------------------


@screen("crush_id_account")
def account(request, data):
    return _part(request, data, request.GET.get("sub"))


@screen("crush_id_data")
def own_data(request, data):
    return _part(request, data, request.GET.get("sub", "danger"))


@screen("edit_profile")
def profile_section(request, data):
    if request.GET.get("section") != "account":
        return _error("no_screen", 404)
    return _part(request, data, request.GET.get("sub"))


def _part(request, data, name):
    part = {
        "settings": _settings,
        "notifications": _notifications,
        "danger": _danger,
    }.get(name)
    return part(request, data) if part else _error("no_screen", 404)


_PROVIDERS = {
    "google": "Google",
    "facebook": "Facebook",
    "microsoft": "Microsoft",
    "apple": "Apple",
    "luxid": "LuxID",
}


def _settings(request, data):
    """``edit_account_settings.html``"""
    from powerup_identity.templatetags.powerup_id import identity_url

    from .views import account_settings_state
    from .views_account import disconnect_account

    user = request.user
    if data is not None:
        level, said_ = disconnect_account(user, data.get("disconnect"))
        if level == messages.ERROR:
            return _refused("not_disconnected", said_)
        return done(said_)

    profile = _profile(request)
    state = account_settings_state(request)
    identity = identity_url({"request": request})
    linked = list(state["crush_social_accounts"])
    has_password = user.has_usable_password()
    return page(
        _("Account Settings"),
        identity and buttons(to("Power-Up ID", identity, "quiet")),
        panel(
            _("Account Information"),
            facts(
                (_("Email"), user.email),
                (_("Name"), profile.display_name if profile else ""),
                (_("Member since"), _date(user.date_joined)),
            ),
        ),
        panel(
            _("Linked Accounts"),
            state["show_apple_link_banner"]
            and text(
                _("Connect your Apple account below to use Apple Sign In next time.")
            ),
            state["is_apple_relay_user"]
            and text(
                _(
                    "Your account uses Apple's private email relay. We recommend connecting another login method as backup."
                )
            ),
            text(
                _(
                    "Connect additional social accounts for easier login. You can use any connected account to log in."
                ),
                quiet=True,
            ),
            *_linked_accounts(request, linked, has_password),
            *_more_accounts(state, linked),
        ),
        _password_panel(user, linked, has_password),
        _profile_panel(user, profile),
    )


def _linked_accounts(request, linked, has_password):
    if not linked:
        return
    yield heading(_("Connected"), small=True)
    may_disconnect = len(linked) > 1 or has_password
    items = []
    for account_ in linked:
        name = "LuxID" if account_.is_luxid else account_.provider.title()
        disconnect = act(
            request,
            _("Disconnect"),
            "danger",
            ask=(
                _("Disconnect"),
                _("Are you sure you want to disconnect this %(provider)s account?")
                % {"provider": name},
                _("Disconnect"),
            ),
            disconnect=account_.pk,
        )
        items.append(
            row(
                name,
                account_.display_email,
                note="" if may_disconnect else _("Required"),
                actions=[disconnect] if may_disconnect else (),
            )
        )
    yield rows(*items)
    if not may_disconnect:
        yield text(_("You need at least one login method"), quiet=True)


def _more_accounts(state, linked):
    more = [
        to(
            name,
            (
                state["luxid_connect_url"]
                if provider == "luxid"
                else f"{reverse(f'{provider}_login')}?process=connect"
            ),
            "second",
        )
        for provider, name in _PROVIDERS.items()
        if state[f"{provider}_available"] and not state[f"{provider}_connected"]
    ]
    if not linked:
        yield text(_("You don't have any social accounts connected yet."))
        if not more:
            yield text(
                _("Social login providers are not configured for this site."),
                quiet=True,
            )
    elif more:
        yield heading(_("Connect More Accounts"), small=True)
    yield buttons(*more)


def _password_panel(user, linked, has_password):
    if has_password:
        return panel(
            _("Password"),
            text(_("You have a password set for email login.")),
            linked
            and text(_("You can also login with your connected social accounts.")),
            buttons(
                to(_("Change Password"), reverse("account_change_password"), "second")
            ),
        )
    if not linked:
        return None
    return panel(
        _("Password Login"),
        text(
            _(
                "You can set a password to enable login with your email (%(email)s) in addition to your social accounts."
            )
            % {"email": user.email}
        ),
        buttons(to(_("Set Password"), reverse("crush_lu:set_password"), "second")),
    )


def _profile_panel(user, profile):
    title = _("Dating Profile")
    if profile is None:
        return panel(
            title,
            text(_("You haven't created a dating profile yet.")),
            buttons(to(_("Create Profile"), reverse("crush_lu:create_profile"))),
        )
    review, verification = profile.review_status, profile.verification_status
    if profile.is_approved:
        status, tone = _("Approved"), "success"
        way = to(_("Edit Profile"), reverse("crush_lu:edit_profile"), "second")
    elif "rejected" in (review, verification):
        status, tone = _("Not Verified"), "danger"
        way = to(
            _("View rejection details"), reverse("crush_lu:profile_rejected"), "second"
        )
    elif review == "revision":
        status, tone = _("Revision Needed"), "warning"
        way = to(_("Update Profile"), reverse("crush_lu:create_profile"))
    elif (
        verification == "pending"
        or review in ("pending", "recontact_coach")
        or profile.completion_status == "submitted"
    ):
        return panel(
            title,
            chips([_("Pending Review")], "warning"),
            text(_("Profile under review"), quiet=True),
        )
    else:
        status, tone = _("Incomplete"), "warning"
        way = to(_("Complete Profile"), reverse("crush_lu:create_profile"))
    return panel(title, chips([status], tone), buttons(way))


# --------------------------------------------------------------------------
# Emails, WhatsApp and alerts
# --------------------------------------------------------------------------


def _notifications(request, data):
    """``edit_account_notifications.html``. Alerts of a web browser are set in
    that browser."""
    from .services.coach_whatsapp import welcome_enabled
    from .views_account import save_message_preference

    if data is not None:
        name, is_on = data.get("preference"), data.get("value")
        if not isinstance(is_on, bool):
            return _error("invalid_request", 400)
        if "device" in data and name in PREFERENCE_MAP:
            changed = AndroidAppDevice.objects.filter(
                pk=data["device"], user=request.user, enabled=True
            ).update(**{PREFERENCE_MAP[name]: is_on})
            return done() if changed else _error("not_found", 404)
        if name not in MESSAGE_PREFERENCES:
            return _error("invalid_request", 400)
        refusal = save_message_preference(request.user, name, is_on)
        if refusal:
            return _refused("not_saved", refusal)
        return done(
            _("WhatsApp notification preference updated.")
            if name == "whatsapp_opt_in"
            else ""
        )

    saved = EmailPreference.get_or_create_for_user(request.user)

    def mail(name, label, help_=""):
        return switch(request, label, getattr(saved, name), help_, preference=name)

    return page(
        _("Notifications"),
        panel(
            _("Email Notifications"),
            text(_("Changes are saved automatically."), quiet=True),
            saved.unsubscribed_all
            and card(
                "",
                _(
                    "All emails are paused. Turn off the switch at the bottom of this card to receive them again."
                ),
                "warning",
            ),
            text(_("Choose which emails you'd like to receive:")),
            switches(
                mail(
                    "email_profile_updates",
                    _("Profile Updates"),
                    _("Emails about profile approval, revision requests"),
                ),
                mail(
                    "email_event_reminders",
                    _("Event Reminders"),
                    _("Reminders about upcoming events you're registered for"),
                ),
                mail(
                    "email_new_connections",
                    _("New Connections"),
                    _("Notifications about new connection requests"),
                ),
                mail(
                    "email_new_messages",
                    _("New Messages"),
                    _("Notifications about new messages from connections"),
                ),
                mail(
                    "email_marketing",
                    _("Marketing & Promotions"),
                    _("Newsletters, special offers, and promotions"),
                ),
                mail(
                    "unsubscribed_all",
                    _("Pause all emails"),
                    _(
                        "Your choices above are kept, so you can pick up where you left off."
                    ),
                ),
            ),
        ),
        _whatsapp_panel(request, saved, welcome_enabled()),
        *_phone_panels(request),
    )


def _whatsapp_panel(request, saved, may_welcome):
    profile = _profile(request)
    if profile is None or not (profile.phone_number and profile.phone_verified):
        return panel(
            _("WhatsApp Notifications"),
            text(
                _(
                    "A verified phone number is required to enable WhatsApp notifications."
                )
            ),
            buttons(
                to(
                    _("Update your profile"),
                    f"{reverse('crush_lu:edit_profile')}?section=contact",
                    "second",
                )
            ),
        )
    return panel(
        _("WhatsApp Notifications"),
        profile.not_on_whatsapp
        and card(
            "",
            _(
                "This number isn't registered on WhatsApp, so we can't deliver WhatsApp notifications to it. You'll keep receiving these updates by email instead."
            ),
            "warning",
        ),
        text(
            f"{_('Receive notifications via WhatsApp on:')} {profile.phone_number}",
        ),
        may_welcome
        and text(
            _(
                "If you turn this on, your Crush.lu coach may also send you a WhatsApp message to arrange your profile verification call."
            ),
            quiet=True,
        ),
        switches(
            switch(
                request,
                _("Enable WhatsApp Notifications"),
                saved.whatsapp_opt_in,
                _(
                    "Match alerts, new messages, and event reminders sent to your WhatsApp number."
                ),
                preference="whatsapp_opt_in",
            )
        ),
    )


def _phone_panels(request):
    """``_push_native_notice.html``"""
    from .ios_app_utils import is_ios_native_request
    from .views import android_push_devices

    if is_ios_native_request(request):
        yield panel(
            _("Push Notifications"),
            text(_("Notifications are managed in the app")),
            text(
                _(
                    "If you aren't receiving notifications, check that they are allowed for Crush.lu in your phone's settings."
                ),
                quiet=True,
            ),
            phone_alerts(),
        )
        return
    devices = list(android_push_devices(request.user))
    yield panel(
        _("Android app notifications"),
        text(
            _(
                "Configure which notifications you receive on your devices. Changes are saved automatically."
            )
            if devices
            else _(
                "No Android device is registered yet. Allow notifications for Crush.lu, then reopen the app."
            )
        ),
        phone_alerts(),
        *(block for device in devices for block in _device(request, device)),
    )


def _device(request, device):
    seen = date_format(
        timezone.localtime(device["last_seen_at"]), "SHORT_DATETIME_FORMAT"
    )
    yield heading(device["device_name"] or "Android", small=True)
    yield text(f"{_('Last active:')} {seen}", quiet=True)
    yield switches(
        *(
            switch(
                request,
                label,
                device[PREFERENCE_MAP[name]],
                device=device["id"],
                preference=name,
            )
            for name, label in (
                ("newMessages", _("New Messages")),
                ("eventReminders", _("Event Reminders")),
                ("newConnections", _("New Connections")),
                ("profileUpdates", _("Profile Updates")),
            )
        )
    )


# --------------------------------------------------------------------------
# Passwords
# --------------------------------------------------------------------------


def _password_form(request, form_, names, button):
    def hint(help_):
        # Django's rules for a password are a list.
        return " ".join(strip_tags(str(help_ or "").replace("<li>", " ")).split())

    return form(
        [
            section_json(
                "",
                "",
                *(
                    field_json(
                        form_,
                        name,
                        "password",
                        label,
                        help=hint(help_),
                    )
                    for name, (label, help_) in names.items()
                ),
            )
        ],
        act(request, button),
        error=" ".join(map(str, form_.non_field_errors())) or None,
    )


@screen("set_password")
def set_password(request, data):
    from .forms import CrushSetPasswordForm
    from .views_account import no_password_to_set, save_first_password

    user = request.user
    refusal = no_password_to_set(user)
    if refusal:
        return go_to(account_settings_url("settings"), refusal)
    form_ = CrushSetPasswordForm(user, form_data(data) if data is not None else None)
    if data is not None and form_.is_valid():
        return done(save_first_password(request, form_), back=True)
    providers = " ".join(
        account_.provider.title() for account_ in user.socialaccount_set.all()
    )
    shown = page(
        _("Set a Password"),
        card(
            _("Why set a password?"),
            f"{_('You signed up with')} {providers}\n"
            + strip_tags(
                _(
                    "Setting a password lets you also log in with your email (<strong>%(email)s</strong>) directly, giving you a backup login method."
                )
                % {"email": user.email}
            ),
        ),
        _password_form(
            request,
            form_,
            {
                "password1": (_("New Password"), form_.fields["password1"].help_text),
                "password2": (_("Confirm Password"), ""),
            },
            _("Set Password"),
        ),
        text(_("Your password is securely encrypted"), quiet=True),
    )
    return shown if data is None else done(show=shown)


@screen("account_change_password")
def change_password(request, data):
    """allauth's ``PasswordChangeView``."""
    from allauth.account.forms import ChangePasswordForm

    user = request.user
    if not user.has_usable_password():
        return go_to(reverse("crush_lu:set_password"))
    if data is not None and not allauth_ratelimit.consume(
        request, action="change_password", user=user
    ):
        return _refused("rate_limited", _("Too many attempts. Please try again later."))
    form_ = ChangePasswordForm(
        data=form_data(data) if data is not None else None, user=user
    )
    if data is not None and form_.is_valid():
        form_.save()
        finalize_password_change(request, user)
        return done(said(request), back=True)
    shown = page(
        _("Change Password"),
        _password_form(
            request,
            form_,
            {
                "oldpassword": (_("Current Password"), ""),
                "password1": (_("New Password"), form_.fields["password1"].help_text),
                "password2": (_("Confirm New Password"), ""),
            },
            _("Change Password"),
        ),
        text(_("Your password is securely encrypted"), quiet=True),
    )
    return shown if data is None else done(show=shown)


# --------------------------------------------------------------------------
# Own data: a break, a copy, and deletion
# --------------------------------------------------------------------------


def _danger(request, data):
    """``edit_account_danger.html``"""
    from .views_account import deletion_is_unfinished

    if data is not None:
        return _error("invalid_request", 400)
    profile = _profile(request)
    return page(
        _("Danger Zone"),
        heading(_("Privacy & Data"), small=True),
        links(
            link(_("Privacy Policy"), reverse("crush_lu:privacy_policy"), icon="lock"),
            link(
                _("Data Deletion Information"),
                reverse("crush_lu:data_deletion"),
                icon="question",
            ),
            link(
                _("Blocked Members"), reverse("crush_lu:blocked_members"), icon="block"
            ),
        ),
        profile
        and panel(
            _("Take a Break"),
            text(
                _(
                    "Hide your profile from events, Connect matching and marketing emails. Fully reversible — resume any time from your dashboard."
                )
            ),
            (
                chips([_("Currently on a break")], "warning")
                if profile.is_on_break
                else buttons(
                    to(_("Take a Break"), reverse("crush_lu:take_a_break"), "second")
                )
            ),
        ),
        (profile or deletion_is_unfinished(request.user))
        and panel(
            _("Delete Crush.lu Profile"),
            text(
                _(
                    "Permanently delete your dating profile and photos. Your login account stays active."
                )
            ),
            text(_("Warning: This cannot be undone.")),
            text(
                _(
                    "You can come back later, and start again with a new, unverified profile."
                )
            ),
            buttons(
                to(
                    _("Delete Crush.lu Profile"),
                    reverse("crush_lu:delete_crushlu_profile"),
                    "danger",
                )
            ),
        ),
        panel(
            _("Privacy & Data Management"),
            text(
                _(
                    "View your consent status, download your data, or delete your entire account."
                )
            ),
            buttons(
                to(
                    _("GDPR Data Management"),
                    reverse("crush_lu:gdpr_data_management"),
                    "second",
                )
            ),
        ),
    )


@screen("take_a_break")
def take_a_break_screen(request, data):
    from .views_account import no_break_to_take, take_a_break

    profile = _profile(request)
    refusal = no_break_to_take(profile)
    if refusal:
        return go_to(account_settings_url("danger"), refusal)
    if data is not None:
        return done(take_a_break(profile), back=True)
    title = _("Take a Break")
    return page(
        title,
        heading(_("What happens while you're on a break"), small=True),
        points(
            _("You're hidden from Crush Connect matching"),
            _("You won't be invited to events or receive marketing emails"),
            _("Your existing event registrations are kept — nothing is cancelled"),
            _("You'll still receive transactional and security emails"),
        ),
        text(
            _(
                "This is fully reversible. Resume any time from a button on your dashboard."
            )
        ),
        buttons(
            act(
                request,
                title,
                ask=(
                    title,
                    _("Take a break now? You can resume any time from your dashboard."),
                    title,
                ),
            )
        ),
    )


def _is_confirmed(request, data):
    return str(data.get("confirm_email") or "").strip() == request.user.email


def _email_question(request):
    from .forms_account import DeletionEmailConfirmForm

    form_ = DeletionEmailConfirmForm()
    return section_json(
        "",
        "",
        field_json(
            form_,
            "confirm_email",
            "email",
            form_.fields["confirm_email"].label,
            help=_("Your account email is %(email)s.") % {"email": request.user.email},
        ),
    )


def _fingerprint_notice():
    return card(
        "",
        _(
            "Our team suspended your account or did not approve your profile. That decision stays in place after the deletion: we keep a coded fingerprint of your verified email address, your verified phone number and your LuxID. Nobody can read them back from it. It only lets us recognise them if they are used to sign up again."
        ),
        "warning",
        to(
            _("Privacy Policy"),
            f"{reverse('crush_lu:privacy_policy')}#pp-retention",
            "quiet",
        ),
    )


@screen("delete_crushlu_profile")
def delete_profile(request, data):
    from .services import return_blocks
    from .views_account import deletion_is_unfinished, erase_at_request

    if _profile(request) is None and not deletion_is_unfinished(request.user):
        return go_to(
            account_settings_url("danger"),
            _("You do not have a Crush.lu profile to delete."),
        )
    if data is not None:
        if not _is_confirmed(request, data):
            return _refused("not_confirmed", _("Email confirmation does not match"))
        if not erase_at_request(request):
            return _refused(
                "failed",
                _("An error occurred while deleting your profile. Please try again."),
            )
        return done(
            _("Your Crush.lu profile and its data have been permanently deleted."),
            path=reverse("crush_lu:account_banned"),
        )
    title = _("Delete Crush.lu Profile")
    return page(
        title,
        card(_("Warning: Permanent Deletion"), tone="danger"),
        text(
            _("You are about to permanently delete your Crush.lu profile. This action:")
        ),
        points(
            _("Removes your dating profile, photos, and all event history"),
            _("Deletes all your connections and messages"),
            _("Cancels any pending event registrations"),
            _(
                "Does not ban you: you can come back later and start again with a new, unverified profile"
            ),
        ),
        text(_("Your login account stays active.")),
        text(_("This deletion is permanent and cannot be undone.")),
        return_blocks.keeps_fingerprint(request.user) and _fingerprint_notice(),
        form(
            [_email_question(request)],
            act(
                request,
                _("Delete My Crush.lu Profile"),
                "danger",
                ask=(
                    title,
                    _(
                        "Are you absolutely sure? Your profile and its data cannot be restored."
                    ),
                    _("Delete profile"),
                ),
            ),
        ),
        text(
            f"{_('To delete your entire account, visit the')} {_('GDPR Data Management page')}.",
            quiet=True,
        ),
        buttons(
            to(
                _("GDPR Data Management"),
                reverse("crush_lu:gdpr_data_management"),
                "quiet",
            )
        ),
    )


@screen("gdpr_data_management")
def data_management(request, data):
    from .views_account import data_management_state, erase_at_request

    if data is not None:
        what = data.get("deletion_type")
        if what not in ("crushlu_only", "full_account"):
            return _error("invalid_request", 400)
        if not _is_confirmed(request, data):
            return _refused("not_confirmed", _("Email confirmation does not match"))
        if not erase_at_request(request, full_account=what == "full_account"):
            return _refused("failed", _("An error occurred. Please try again."))
        if what == "full_account":
            return signed_out(ACCOUNT_DELETED)
        return done(PROFILE_DELETED, path=reverse("crush_lu:account_banned"))

    state = data_management_state(request.user)
    consent = state["consent"]

    def given(title, words, is_given, moment):
        state = [_("Active"), _date(moment)] if is_given else [_("Not given")]
        return row(title, words, note=" · ".join(filter(None, state)))

    return page(
        _("GDPR Data Management"),
        panel(
            _("Download Your Data"),
            text(
                _(
                    "Request a copy of all your personal data in JSON format (GDPR Article 20)."
                )
            ),
            buttons(to(_("Download My Data"), reverse("crush_lu:export_user_data"))),
        ),
        panel(
            _("Your Consent Status"),
            rows(
                given(
                    _("Login account"),
                    _(
                        "Your email and sign-in methods. It can also be used for other services run by the same operator."
                    ),
                    consent.has_powerup_consent,
                    consent.powerup_consent_date,
                ),
                given(
                    _("Crush.lu Profile"),
                    _("Dating profile, photos, events"),
                    consent.has_crushlu_consent,
                    consent.crushlu_consent_date,
                ),
            ),
        ),
        heading(_("Account Deletion")),
        state["keeps_fingerprint"] and _fingerprint_notice(),
        heading(_("Option 1: Delete Crush.lu Profile Only"), small=True),
        *_profile_deletion(request, state["has_crushlu_profile"]),
        heading(_("Option 2: Delete your entire account"), small=True),
        text(
            _(
                "Permanently deletes your login account and your personal data, including on any other service run by the same operator where you use it. We keep only payment and credit records, a record of this deletion, and safety reports. This cannot be undone."
            )
        ),
        form(
            [_email_question(request)],
            act(
                request,
                _("Delete entire account"),
                "danger",
                ask=(
                    _("Delete entire account"),
                    _(
                        "Delete your entire account and your personal data? This cannot be undone."
                    ),
                    _("Delete account"),
                ),
                deletion_type="full_account",
            ),
        ),
    )


def _profile_deletion(request, has_profile):
    if not has_profile:
        yield text(_("You do not have an active Crush.lu profile."))
        return
    yield text(
        _(
            "Removes your dating profile, photos, and event history. Your login account stays active."
        )
    )
    yield text(_("Warning: This cannot be undone."))
    yield text(
        _("You can come back later, and start again with a new, unverified profile.")
    )
    yield buttons(
        to(
            _("Delete Crush.lu Profile Only"),
            reverse("crush_lu:delete_crushlu_profile"),
            "danger",
        )
    )


# --------------------------------------------------------------------------
# Accounts that are shut out, and the consent
# --------------------------------------------------------------------------


def _agreement():
    """``consent_checkboxes.html``. A question can't hold links, so the two
    documents are buttons of their own."""

    def box(name, label):
        return {
            "name": name,
            "kind": "check",
            "label": label,
            "value": False,
            "error": None,
        }

    terms = _(
        'I agree to the <a href="%(terms_url)s" target="_blank" class="%(link_class)s">Terms of Service</a> and <a href="%(privacy_url)s" target="_blank" class="%(link_class)s">Privacy Policy</a>'
    )
    return [
        section_json(
            _("Required: Crush.lu Terms & Privacy"),
            "",
            box("crushlu_consent", strip_tags(terms)),
        ),
        section_json(
            _("Optional: Marketing Communications"),
            "",
            box(
                "marketing_consent",
                _(
                    "I consent to receive marketing emails about new features, events, and promotions."
                ),
            ),
        ),
    ]


def _documents():
    return links(
        link(_("Terms of Service"), reverse("crush_lu:terms_of_service"), icon="lock"),
        link(_("Privacy Policy"), reverse("crush_lu:privacy_policy"), icon="lock"),
    )


@screen("account_banned")
def shut_out(request, data):
    """``account_banned.html`` with its three situations."""
    from .views_account import come_back, shut_out_state

    state = shut_out_state(request.user)
    if state is None:
        return go_to(reverse("crush_lu:dashboard"))
    since = state["ban_date"] and text(
        f"{_('Since:')} {_date(state['ban_date'])}", quiet=True
    )
    log_out = to(_("Log out"), reverse("crush_lu:logout"), "quiet")
    if data is not None:
        if data.get("crushlu_consent") is not True:
            return _refused(
                "not_agreed", _("You must consent to continue using Crush.lu.")
            )
        return follow(
            request,
            come_back(
                request,
                agreed=True,
                marketing_consent=data.get("marketing_consent") is True,
            ),
        )

    if state["state"] == "left":
        return page(
            _("You left Crush.lu"),
            text(
                _(
                    "You deleted your Crush.lu profile. Your profile, your photos and your event history are gone. Your login account still exists."
                )
            ),
            since,
            heading(_("Want to come back?")),
            text(
                _(
                    "You are welcome back at any time. You start again with a new profile, and it has to be verified again."
                )
            ),
            state["rejection_on_record"]
            and card(
                "",
                _(
                    "Our team did not approve your earlier profile. That decision still applies if you come back."
                ),
                "warning",
            ),
            _documents(),
            form(_agreement(), act(request, _("Come back to Crush.lu"))),
            buttons(
                to(
                    _("Delete my login account too"),
                    reverse("crush_lu:gdpr_data_management"),
                    "danger",
                ),
                log_out,
            ),
        )
    if state["state"] == "deleting":
        return page(
            _("Your deletion is not finished"),
            notice(
                _("Your deletion is not finished"),
                _(
                    "Part of your Crush.lu data could not be deleted yet. Until the deletion is complete, this account cannot be used for anything else."
                ),
                to(
                    _("Finish the deletion"),
                    reverse("crush_lu:delete_crushlu_profile"),
                ),
                to(_("Contact Support"), SUPPORT_MAIL),
                log_out,
            ),
        )
    return page(
        _("Account Suspended"),
        card("", state["ban_reason"], "danger"),
        since,
        heading(_("What can I do?")),
        text(
            _(
                "If you believe this is an error or would like to appeal, please contact us. We will review your case as soon as possible."
            )
        ),
        buttons(
            to(_("Contact Support"), SUPPORT_MAIL),
            state["can_manage_data"]
            and to(
                _("Download or delete my data"),
                reverse("crush_lu:gdpr_data_management"),
                "second",
            ),
            log_out,
        ),
    )


@screen("consent_confirm")
def consent(request, data):
    from .views_account import confirm_consent

    given = getattr(request.user, "data_consent", None)
    if given is not None and given.crushlu_banned:
        return go_to(reverse("crush_lu:account_banned"))
    if given is not None and given.crushlu_consent_given:
        return go_to(
            reverse("crush_lu:dashboard"), _("You have already given consent.")
        )
    if data is not None:
        if data.get("crushlu_consent") is not True:
            return _refused(
                "not_agreed", _("You must consent to continue using Crush.lu.")
            )
        return done(
            confirm_consent(request, data.get("marketing_consent") is True), back=True
        )
    return page(
        _("Confirm Your Consent"),
        heading(_("Welcome Back!")),
        text(
            _(
                "We've updated our consent system. Please confirm your agreement to continue using Crush.lu."
            )
        ),
        fold(
            _("Why am I seeing this?"),
            text(
                _(
                    "You signed up before we implemented explicit consent tracking. To comply with GDPR and ensure transparency, we need you to confirm that you agree to our Terms of Service and Privacy Policy."
                )
            ),
        ),
        _documents(),
        form(_agreement(), act(request, _("Confirm & Continue"))),
        heading(_("What this means:"), small=True),
        points(
            _("Your account and profile remain active"),
            _("You can continue using all Crush.lu features"),
            _("You can withdraw consent anytime in Account Settings"),
            _("Your data is handled according to our Privacy Policy"),
        ),
        text(_("Don't want to continue?"), quiet=True),
        buttons(
            to(
                _("Delete my Crush.lu profile"),
                reverse("crush_lu:delete_crushlu_profile"),
                "danger",
            ),
            to(_("Contact us"), "mailto:hello@crush.lu", "quiet"),
        ),
    )


# --------------------------------------------------------------------------
# Blocked members, help
# --------------------------------------------------------------------------


@screen("blocked_members")
def blocked_members(request, data):
    from django.contrib.auth import get_user_model

    from .models import UserBlock
    from .views_moderation import _block

    blocks = (
        UserBlock.objects.filter(blocker=request.user)
        .select_related("blocked")
        .order_by("-created_at")
    )

    def name_of(user):
        return user.first_name or user.username

    def shown(*first):
        items = [
            row(
                name_of(block.blocked),
                " · ".join(
                    filter(
                        None,
                        [
                            _("Blocked %(when)s") % {"when": _date(block.created_at)},
                            str(block.get_reason_display()),
                        ],
                    )
                ),
                actions=[
                    act(
                        request,
                        _("Unblock"),
                        "second",
                        ask=(
                            _("Unblock"),
                            _(
                                "Unblock %(name)s? They'll be able to see you at events and contact you again."
                            )
                            % {"name": name_of(block.blocked)},
                            _("Unblock"),
                        ),
                        unblock=block.blocked_id,
                    )
                ],
            )
            for block in blocks.all()
        ]
        return page(
            _("Blocked members"),
            text(
                _(
                    "People you've blocked can't see you or reach you anywhere on Crush.lu, and you won't see them. Unblocking is immediate."
                )
            ),
            *first,
            (
                panel("", rows(*items))
                if items
                else notice(
                    _("You haven't blocked anyone."),
                    _(
                        "You can block someone from their member card, a connection or a chat. They won't be notified."
                    ),
                )
            ),
        )

    if data is None:
        return shown()
    if "block" in data:
        # "Undo", right after unblocking.
        target = get_object_or_404(get_user_model(), pk=data["block"])
        if target != request.user:
            _block(request.user, target, str(data.get("reason") or ""))
        return done(show=shown())
    block = blocks.filter(blocked_id=data.get("unblock")).first()
    if block is None:
        return done(show=shown())
    member, reason = block.blocked, block.reason
    block.delete()
    return done(
        show=shown(
            card(
                _("You unblocked %(name)s.") % {"name": name_of(member)},
                "",
                "success",
                act(request, _("Undo"), "second", block=member.pk, reason=reason),
            )
        )
    )


@screen("support")
def support(request, data):
    """``support.html``"""
    contact = site_config_context(request)
    return page(
        _("Support"),
        text(
            _(
                "Need help with your account, safety tools, privacy controls, events, or profile verification? Contact the Crush.lu team."
            )
        ),
        links(
            link(_("General support"), SUPPORT_MAIL, "support@crush.lu", "mail"),
            link(
                _("Privacy requests"),
                "mailto:privacy@crush.lu",
                "privacy@crush.lu",
                "lock",
            ),
            contact["whatsapp_enabled"]
            and link(
                "WhatsApp",
                f"https://wa.me/{contact['whatsapp_number']}",
                _("Contact us on WhatsApp"),
                "chat",
            ),
        ),
        card(
            _("Report a safety concern"),
            _(
                "If someone made you feel unsafe on Crush.lu or at an event, email us and tell us what happened."
            ),
            "warning",
            to("support@crush.lu", SUPPORT_MAIL, "second"),
            to(_("Child Safety"), reverse("crush_lu:child_safety_standards"), "quiet"),
        ),
        heading(_("Frequently asked questions"), small=True),
        *_questions(),
        heading(_("Useful links"), small=True),
        links(
            link(_("Privacy Policy"), reverse("crush_lu:privacy_policy"), icon="lock"),
            link(
                _("Terms of Service"), reverse("crush_lu:terms_of_service"), icon="lock"
            ),
            link(_("Data deletion"), reverse("crush_lu:data_deletion"), icon="lock"),
            link(
                _("Account data controls"),
                reverse("crush_lu:gdpr_data_management"),
                icon="verified",
            ),
        ),
    )


def _questions():
    yield fold(
        _("How does Crush.lu work?"),
        text(
            _(
                "Create your profile, then get verified: a coach calls you, or you connect your LuxID or meet a coach at an event. Then join speed dating nights and social meetups to meet real people."
            )
        ),
    )
    yield fold(
        _("How do I get verified?"),
        text(
            _(
                "A coach calls you to verify your profile. Don't want to wait? Connect your LuxID or meet a coach at an event. That's how we keep the community authentic."
            )
        ),
    )
    yield fold(
        _("Is Crush.lu free to join?"),
        text(
            _(
                "Yes! Creating a profile is free. Some events may have a small registration fee to cover venue costs."
            )
        ),
    )
    yield fold(
        _("What happens at an event?"),
        text(
            " ".join(
                [
                    _(
                        "Explore speed dating nights, social mixers, themed events, and outdoor adventures."
                    ),
                    _(
                        "Show up, be yourself, and meet amazing people face-to-face. Real relationships start with real conversations."
                    ),
                ]
            )
        ),
        buttons(
            to(_("See How Voting Works"), reverse("crush_lu:voting_demo"), "second")
        ),
    )
    yield fold(
        _("How do I delete my account?"),
        text(
            " ".join(
                [
                    _(
                        "Under GDPR and Luxembourg data protection laws, you have the right to request deletion of your personal data."
                    ),
                    _("Account deletion is permanent and cannot be undone."),
                ]
            )
        ),
        buttons(to(_("Data deletion"), reverse("crush_lu:data_deletion"), "second")),
    )
