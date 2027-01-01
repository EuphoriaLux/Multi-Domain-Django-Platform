"""
Multi-domain Allauth adapters.

Routes authentication to appropriate handlers based on request domain.
"""

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.providers.base import AuthError, AuthProcess
from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from django.http import HttpResponseForbidden
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
import base64
import json
import os
import logging

from azureproject.domains import (
    DEV_DOMAIN_MAPPINGS,
    get_canonical_domain,
    get_domain_config,
)

logger = logging.getLogger(__name__)


def _email_domain(email):
    """Lower-cased domain part of an email address, or "" if there isn't one.

    str.rpartition returns the whole string when the separator is absent, so
    the "@" has to be checked -- otherwise two addresses that are not
    addresses at all would compare as sharing a domain.
    """
    local, at, domain = (email or "").strip().lower().rpartition("@")
    return domain if at and local else ""


def _microsoft_email_is_tenant_owned(extra_data, email):
    """
    Whether Microsoft vouches that this login's tenant owns ``email``'s domain.

    allauth's Microsoft provider takes the account's email from the Graph
    ``/me`` profile: ``mail`` first, ``userPrincipalName`` as the fallback
    (``MicrosoftGraphProvider.extract_common_fields``). The two are not equally
    trustworthy:

    * ``mail`` is an ordinary writable directory attribute. Any administrator
      of any Entra tenant -- and anyone may create one for free -- can PATCH a
      user's ``mail`` to an address they do not control. That is the "nOAuth"
      pattern (MSRC, June 2023).
    * ``userPrincipalName`` can only use a domain the tenant has verified with
      Microsoft, or the tenant's own ``*.onmicrosoft.com``. So the UPN's domain
      is the one domain this login proves its tenant owns.

    A ``mail`` on that same domain is therefore as good as the UPN (the common
    corporate shape: UPN ``t.scheuer@contoso.com``, mail ``tom@contoso.com``).
    A ``mail`` on any other domain is an unproven claim.

    Personal Microsoft accounts pass: Graph reports the MSA's own address as
    both ``mail`` and ``userPrincipalName``, so the domains match.

    Guest (B2B) accounts do not: their UPN is the invited address mangled into
    the *inviting* tenant's domain (``victim_gmail.com#EXT#@evil.onmicrosoft.com``),
    which proves nothing about the invited address.

    Note that Microsoft's own mitigation for this -- dropping unverified
    ``email`` claims from tokens, and the ``xms_edov`` claim -- applies to
    tokens. It does not apply to the Graph profile this provider reads, so it
    does not protect us.
    """
    upn = ((extra_data or {}).get("userPrincipalName") or "").strip().lower()
    if not upn or "#ext#" in upn:
        return False
    upn_domain = _email_domain(upn)
    return bool(upn_domain) and upn_domain == _email_domain(email)


def _is_power_up_domain(request):
    """power-up.lu, powerup.lu and the portal: staff-only, no public members."""
    if not request:
        return False
    config = get_domain_config(request.get_host())
    return bool(config) and config.get("app") == "power_up"


# Multi-tenant authorities: any tenant (or none) can sign in through them.
_MICROSOFT_SHARED_AUTHORITIES = {"common", "organizations", "consumers"}


def _microsoft_tenant_id(sociallogin):
    """The Entra tenant a Microsoft login is bound to, or None.

    allauth's extra_data is the Graph /me profile, which carries no tenant, so
    ``extra_data.get("tid")`` is always None. Two sources are used instead:

    1. The tenant the SocialApp pins its authority to (``settings.tenant``).
       allauth builds the authorize and token endpoints from it, so Microsoft
       itself only signs in users of that tenant. This is the stable source
       and what power-up.lu's app should be configured with.
    2. Failing that, the "tid" claim of the access token. For a work account
       today that is a JWT, but Graph token format is not a client contract;
       an opaque or encrypted token yields None, and callers refuse.
    """
    token = getattr(sociallogin, "token", None)
    app_settings = getattr(getattr(token, "app", None), "settings", None) or {}
    pinned = app_settings.get("tenant") if isinstance(app_settings, dict) else None
    if isinstance(pinned, str) and pinned.lower() not in _MICROSOFT_SHARED_AUTHORITIES:
        return pinned

    parts = (getattr(token, "token", "") or "").split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
    except ValueError:
        return None
    tid = claims.get("tid") if isinstance(claims, dict) else None
    return tid if isinstance(tid, str) else None


def _is_oauth_callback(request):
    """Check if this is an OAuth callback request (coming from social provider)."""
    if not request:
        return False
    # OAuth callbacks typically come from external domains
    # Check referrer or specific callback patterns
    path = request.path
    return "/accounts/" in path and "/login/callback" in path


def _is_from_pwa(request):
    """
    Check if the request originated from the PWA.

    On Android, when OAuth opens in system browser, it loses the PWA context.
    We check various headers and session flags to detect this.
    """
    if not request:
        return False

    # Check if we set a PWA flag in session before OAuth redirect
    if request.session.get("oauth_from_pwa"):
        return True

    # Check Sec-Fetch-Dest header (standalone mode)
    sec_fetch_dest = request.META.get("HTTP_SEC_FETCH_DEST", "")
    if sec_fetch_dest == "document":
        # Check display-mode in UA-CH or Sec-Fetch-Site
        sec_fetch_mode = request.META.get("HTTP_SEC_FETCH_MODE", "")
        if sec_fetch_mode in ("navigate", "same-origin"):
            return True

    return False


def _get_domain(request):
    """Extract domain from request, removing port and www prefix."""
    if not request:
        return None
    host = request.get_host().split(":")[0].lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _get_mapped_domain(request):
    """``_get_domain``, with a dev alias (crush.localhost) read as the domain
    it stands for (#1059). Production hosts are returned unchanged."""
    domain = _get_domain(request)
    return DEV_DOMAIN_MAPPINGS.get(domain, domain)


def _is_maxlooking(request):
    return bool(request and get_canonical_domain(request.get_host()) == "maxlooking.lu")


def _is_crush_domain(request):
    """Check if request is from crush.lu or localhost (dev default)."""
    domain = _get_mapped_domain(request)
    # crush.lu is the main domain, localhost/127.0.0.1 routes to crush.lu in development
    # Subdomains like test.crush.lu are also crush domains
    return domain in ("crush.lu", "localhost", "127.0.0.1") or domain.endswith(
        ".crush.lu"
    )


def _luxid_phone_return_path(request, provider, extra_context):
    """Only trust allauth's recovered connect state, never callback parameters."""
    from django.conf import settings

    # allauth passes the provider object. Its sub_id identifies the particular
    # OIDC app even when several share the generic openid_connect provider.
    if (
        getattr(provider, "sub_id", provider) != "luxid"
        or not request.user.is_authenticated
    ):
        return None
    state = extra_context.get("state") if isinstance(extra_context, dict) else None
    if not isinstance(state, dict) or state.get("process") != AuthProcess.CONNECT:
        return None
    # The original next was user-supplied. Generate the destination locally
    # and require an exact match, including the language and trailing slash.
    for code, _name in settings.LANGUAGES:
        path = f"/{code}/onboarding/phone/"
        if state.get("next") == path:
            return path
    return None


def _refuse_luxid_conflict(request, state=None):
    """Offer a safe retry without disclosing which account or field matched."""
    from django.conf import settings
    from django.contrib import messages
    from django.shortcuts import redirect
    from django.utils import translation

    lang = translation.get_language()
    if lang not in dict(settings.LANGUAGES):
        lang = settings.LANGUAGE_CODE
    if request.user.is_authenticated:
        destination = _luxid_phone_return_path(request, "luxid", {"state": state})
        destination = destination or f"/{lang}/id/account/?sub=settings"
        message = _(
            "We couldn't link LuxID to this account. Try another verification method or contact support."
        )
    else:
        destination = f"/{lang}/login/"
        message = _(
            "We couldn't sign you in with LuxID. Use your usual sign-in method or contact support."
        )
    messages.warning(request, message)
    raise ImmediateHttpResponse(redirect(destination))


# Domains where a visitor may create their own account.
#
# Signup is CLOSED by default. `base_patterns` mounts allauth on every
# domain, so every platform exposes /accounts/signup/ whether or not signup
# is a feature there -- the unmaintained brochure sites (arborist) were collecting bot registrations, and
# power-up/portal accounts are staff-created. Add a domain here only when
# self-service registration is a deliberate product decision.
SOCIAL_SIGNUP_DOMAINS = frozenset({"crush.lu", "localhost", "127.0.0.1"})
FORM_SIGNUP_DOMAINS = SOCIAL_SIGNUP_DOMAINS | {"maxlooking.lu"}


def _domain_allows_signup(request, allowed_domains):
    """
    Whether new accounts may be created for this request's domain.

    Unknown/missing hosts are refused: requests that don't resolve to a
    configured domain fall back to PRODUCTION_DEFAULT's urlconf, and that
    fallback must not be a way to register. A dev or staging alias is gated
    as the canonical domain it stands for.
    """
    domain = _get_mapped_domain(request)
    if not domain:
        return False
    canonical = get_canonical_domain(domain) or domain
    return (
        canonical in allowed_domains
        or domain in allowed_domains
        or domain.endswith(".crush.lu")
        or domain.endswith(".azurewebsites.net")
    )


class MultiDomainSocialAccountAdapter(DefaultSocialAccountAdapter):
    """
    Multi-domain social account adapter.
    Routes to appropriate signup flow based on domain.
    """

    # Inherit allauth's site-scoped provider lookup. Rendering a login page
    # must never assign another site's OAuth client to the current site.
    def is_email_verified(self, provider, email):
        # Google and Apple supply an explicit email_verified claim. Leave
        # allauth’s parsed result intact rather than forcing it to True.
        if _is_maxlooking(self.request) and provider.id in {"google", "apple"}:
            return False
        return super().is_email_verified(provider, email)

    def pre_social_login(self, request, sociallogin):
        """
        Called after OAuth callback but before login/signup is complete.
        Track the OAuth provider for redirect handling.
        Note: popup mode is stored in session by oauth_statekit.db_stash_state()
        """
        super().pre_social_login(request, sociallogin)
        if sociallogin.account.provider in (
            "luxid",
            "openid_connect",
        ) and _is_crush_domain(request):
            from crush_lu.services.luxid_accounts import conflicting_account

            if conflicting_account(request, sociallogin):
                _refuse_luxid_conflict(request, sociallogin.state)

        if _is_maxlooking(request):
            from allauth.socialaccount.providers.base import AuthProcess
            from maxlooking.social import allowed_link, retry

            if sociallogin.state.get("process") == AuthProcess.CONNECT:
                if not allowed_link(request, sociallogin):
                    raise ImmediateHttpResponse(retry(request))
            elif request.user.is_authenticated:
                raise ImmediateHttpResponse(retry(request))

        # Debug logging for Microsoft OAuth troubleshooting
        provider = sociallogin.account.provider
        logger.info(
            f"[OAUTH-ADAPTER] pre_social_login: provider={provider}, "
            f"is_existing={sociallogin.is_existing}, "
            f"user_id={getattr(sociallogin.user, 'id', None)}, "
            f"uid={sociallogin.account.uid[:20] if sociallogin.account.uid else 'None'}..."
        )

        if provider == "microsoft":
            extra = sociallogin.account.extra_data
            logger.info(
                f"[OAUTH-ADAPTER] Microsoft extra_data: "
                f"displayName={extra.get('displayName')}, "
                f"mail={extra.get('mail')}, "
                f"userPrincipalName={extra.get('userPrincipalName')}"
            )

            if _is_power_up_domain(request):
                # Power-Up has no public members, so every Microsoft login
                # there is a staff login and must come from the company
                # tenant. Unlike the crush.lu check below this does not depend
                # on the ?next= target, and it fails closed: no tenant claim
                # (a personal account) or no configured tenant is a refusal.
                allowed_tenant = os.environ.get("GRAPH_TENANT_ID")
                user_tenant = _microsoft_tenant_id(sociallogin)
                if not allowed_tenant or user_tenant != allowed_tenant:
                    logger.warning(
                        "[OAUTH-ADAPTER] Power-Up Microsoft login rejected: "
                        "tenant=%s, configured=%s",
                        user_tenant,
                        bool(allowed_tenant),
                    )
                    raise ImmediateHttpResponse(
                        HttpResponseForbidden(
                            "Access denied. Only Microsoft accounts from the "
                            "Power-Up organization can sign in here."
                        )
                    )

            # SOCIALACCOUNT_PROVIDERS["microsoft"]["VERIFIED_EMAIL"] tells
            # allauth to stamp every address this provider reports as verified
            # (allauth's Provider.cleanup_email_addresses, "Force verified
            # emails"). That is only true of addresses on a domain the tenant
            # owns; for the rest it would write a claim we cannot back, which
            # then blocks the real owner from registering the address here.
            for address in sociallogin.email_addresses:
                if address.verified and not _microsoft_email_is_tenant_owned(
                    extra, address.email
                ):
                    address.verified = False
                    logger.info(
                        "[OAUTH-ADAPTER] Microsoft address on unverified domain "
                        "%s recorded as unverified",
                        _email_domain(address.email),
                    )

            # Tenant validation for ADMIN PANEL access only
            # Consumers on crush.lu can use any Microsoft account
            # But admin panel requires users from the enterprise tenant
            next_url = request.session.get("next") or request.GET.get("next", "")
            is_admin_login = "/admin/" in next_url or "/crush-admin/" in next_url

            if is_admin_login and not _is_power_up_domain(request):
                allowed_tenant = os.environ.get("GRAPH_TENANT_ID")
                if allowed_tenant:
                    # Get tenant ID from token (stored in extra_data by allauth)
                    user_tenant = extra.get("tid")  # Azure AD tenant ID claim
                    logger.info(
                        f"[OAUTH-ADAPTER] Admin login attempt: "
                        f"user_tenant={user_tenant}, allowed_tenant={allowed_tenant}"
                    )

                    if user_tenant and user_tenant != allowed_tenant:
                        logger.warning(
                            f"[OAUTH-ADAPTER] Admin Microsoft login rejected: "
                            f"user tenant {user_tenant} != allowed tenant {allowed_tenant}"
                        )
                        raise ImmediateHttpResponse(
                            HttpResponseForbidden(
                                "Access denied. Your Microsoft account is not from the authorized organization. "
                                "Only accounts from the organization tenant can access the admin panel."
                            )
                        )

        if _is_maxlooking(request):
            from allauth.account.utils import has_verified_email

            from maxlooking.social import retry

            if sociallogin.is_existing:
                verified = has_verified_email(sociallogin.user)
            else:
                verified = bool(
                    sociallogin.email_addresses
                    and sociallogin.email_addresses[0].verified
                )
            if not verified:
                raise ImmediateHttpResponse(retry(request))

        # Store the OAuth provider in session for PWA redirect handling
        if _is_crush_domain(request):
            request.session["oauth_provider"] = sociallogin.account.provider
            # Log success without session data (avoid clear-text logging)
            logger.debug("OAuth login successful")

    def authenticate_by_email(self, sociallogin):
        """
        Gate allauth's "sign in as the user who already owns this email".

        With SOCIALACCOUNT_EMAIL_AUTHENTICATION(_AUTO_CONNECT) on, a social
        login whose email matches an existing account signs straight into that
        account and is permanently linked to it, without the account's owner
        doing anything. That is a good experience and a sharp edge, so the
        match has to be trustworthy in both directions:

        1. The provider must actually vouch for the address. For Microsoft it
           may not -- see _microsoft_email_is_tenant_owned() -- so a Microsoft
           email on a domain its tenant hasn't proven it owns claims nothing.
        2. The account being claimed must not be a privileged one. Staff and
           superusers reach /crush-admin/ and /power-admin/, so their accounts
           are linked deliberately (sign in, then Account Connections), never
           by a first-time OAuth callback. Staff who already linked a provider
           are unaffected: allauth matches them on the stored social account
           and never reaches this method.

        Refusing here is not a refusal to sign in. The login falls through to
        allauth's normal signup path, where ACCOUNT_UNIQUE_EMAIL stops a second
        account being created for an address already in use.
        """
        # A provider UID already bound to this account is resolved by
        # allauth before this hook. New MaxLooking links require explicit
        # proof of both accounts. Never let email matching wipe a password.
        if _is_maxlooking(self.request):
            return None
        match = super().authenticate_by_email(sociallogin)
        if not match:
            return match
        user, email = match

        # A MaxLooking-only member must not acquire a new shared login
        # through a different product merely by matching an email address.
        # Preserve the existing Crush sign-in policy for dating members.
        if sociallogin.account.provider in {"google", "facebook"} and not getattr(
            getattr(user, "data_consent", None), "crushlu_consent_given", False
        ):
            from maxlooking.models import MaxLookingConsent

            if MaxLookingConsent.objects.filter(
                user=user, withdrawn_at__isnull=True
            ).exists():
                return None

        provider = sociallogin.account.provider
        if provider == "microsoft" and not _microsoft_email_is_tenant_owned(
            sociallogin.account.extra_data, email
        ):
            logger.warning(
                "[OAUTH-ADAPTER] Refused email auto-connect: Microsoft login "
                "presented %s, which its tenant has not verified (uid=%s)",
                _email_domain(email),
                sociallogin.account.uid,
            )
            return None

        if user.is_staff or user.is_superuser:
            logger.warning(
                "[OAUTH-ADAPTER] Refused email auto-connect into privileged "
                "account: provider=%s, user_id=%s",
                provider,
                user.pk,
            )
            return None

        return match

    def on_authentication_error(
        self, request, provider_id, error=None, exception=None, extra_context=None
    ):
        """
        Handle authentication errors with detailed logging.
        This helps debug OAuth issues like Microsoft login failures.

        On crush.lu, a user backing out of the provider's consent screen
        (``AuthError.CANCELLED`` -- Google/Microsoft "access_denied", Apple's
        cancel) is not a failure: redirect straight back to login with a
        friendly, non-technical message instead of falling through to
        allauth's generic (unbranded) "Login Cancelled" page. A signed-in
        member linking LuxID from the phone step can retry there instead.
        Other failures still render socialaccount/authentication_error_crush.html,
        which itself hides the raw error/exception behind a details
        disclosure -- see that template.
        """
        logger.error(
            "[OAUTH-ADAPTER] Authentication error: provider=%s, type=%s",
            provider_id,
            type(exception).__name__ if exception else "none",
        )

        if _is_maxlooking(request):
            from maxlooking.social import retry

            raise ImmediateHttpResponse(
                retry(request, cancelled=error == AuthError.CANCELLED)
            )

        if (
            error in (AuthError.CANCELLED, AuthError.UNKNOWN)
            and exception is None
            and _is_crush_domain(request)
        ):
            phone_path = _luxid_phone_return_path(request, provider_id, extra_context)
            if phone_path:
                from django.contrib import messages
                from django.shortcuts import redirect

                if error == AuthError.CANCELLED:
                    messages.info(
                        request,
                        _(
                            "LuxID connection cancelled. You can try again or confirm your phone another way."
                        ),
                    )
                else:
                    messages.warning(
                        request,
                        _(
                            "We couldn't connect LuxID. Try again or confirm your phone another way."
                        ),
                    )
                raise ImmediateHttpResponse(redirect(phone_path))

        if error == AuthError.CANCELLED and _is_crush_domain(request):
            from django.conf import settings
            from django.contrib import messages
            from django.shortcuts import redirect
            from django.utils import translation

            # Built as a literal path, not reverse("crush_lu:login"): this
            # runs on the OAuth callback host/urlconf, and crush_lu:login
            # only resolves under azureproject.urls_crush's i18n_patterns
            # -- see get_email_verification_redirect_url() above for the
            # same pattern.
            supported = {code for code, _name in settings.LANGUAGES}
            lang = translation.get_language()
            if lang not in supported:
                lang = settings.LANGUAGE_CODE
            messages.info(
                request,
                _("Sign-in cancelled. Pick another way to continue, or try again."),
            )
            raise ImmediateHttpResponse(redirect(f"/{lang}/login/"))

        # Let the default handler show the error page
        return super().on_authentication_error(
            request, provider_id, error, exception, extra_context
        )

    def is_auto_signup_allowed(self, request, sociallogin):
        """Allow automatic signup for social logins on all domains."""
        return True

    def is_open_for_signup(self, request, sociallogin):
        """
        Control OAuth signup per domain.

        Overrides the AccountAdapter's gate for social logins. Existing users are unaffected: allauth links a social login to an
        account with a matching verified email rather than creating one, and
        that path never consults this hook.
        """
        if _is_maxlooking(request):
            from maxlooking.social import PROVIDERS

            return bool(sociallogin and sociallogin.account.provider in PROVIDERS)
        return _domain_allows_signup(request, SOCIAL_SIGNUP_DOMAINS)

    def populate_user(self, request, sociallogin, data):
        """Populate user with data from social provider."""
        # allauth updates the stored token and extra_data during lookup,
        # before pre_social_login. Reject conflicting identities here.
        account = sociallogin.account
        maxlooking = _is_maxlooking(request)
        if account.provider in ("luxid", "openid_connect") and _is_crush_domain(
            request
        ):
            from crush_lu.services.luxid_accounts import conflicting_subject

            if conflicting_subject(request, account):
                _refuse_luxid_conflict(
                    request, getattr(request, "_luxid_connect_state", None)
                )

        if maxlooking or account.provider == "facebook":
            from allauth.socialaccount.models import SocialAccount

            from azureproject.facebook_deletion import (
                AmbiguousApplication,
                belongs_to_app,
            )

            links = SocialAccount.objects.filter(
                provider=account.provider, uid=account.uid
            )
            existing = (links.select_related("user") if maxlooking else links).first()
            if existing and maxlooking and request.user.is_authenticated:
                from maxlooking.social import retry

                raise ImmediateHttpResponse(retry(request))
            if existing and account.provider == "facebook":
                try:
                    valid = belongs_to_app(existing, sociallogin.provider.app)
                except AmbiguousApplication:
                    valid = False
                if not valid:
                    raise ImmediateHttpResponse(
                        HttpResponseForbidden("Cannot verify this Facebook connection.")
                    )
            if existing and maxlooking:
                from maxlooking.social import check_linked_user

                check_linked_user(request, existing.user)
        user = super().populate_user(request, sociallogin, data)

        # IMPORTANT: first_name and last_name must never be None - database has NOT NULL constraint
        # Handle Microsoft provider
        if sociallogin.account.provider == "microsoft":
            extra_data = sociallogin.account.extra_data
            user.first_name = (
                extra_data.get("givenName", "") or data.get("first_name", "") or ""
            )
            user.last_name = (
                extra_data.get("surname", "") or data.get("last_name", "") or ""
            )
            email = extra_data.get("mail") or extra_data.get("userPrincipalName")
            if email:
                user.email = email
        # Handle Google provider
        elif sociallogin.account.provider == "google":
            extra_data = sociallogin.account.extra_data
            user.first_name = (
                extra_data.get("given_name", "") or data.get("first_name", "") or ""
            )
            user.last_name = (
                extra_data.get("family_name", "") or data.get("last_name", "") or ""
            )
            if extra_data.get("email"):
                user.email = extra_data["email"]
        # Handle Facebook provider
        elif sociallogin.account.provider == "facebook":
            extra_data = sociallogin.account.extra_data
            user.first_name = (
                extra_data.get("first_name", "") or data.get("first_name", "") or ""
            )
            user.last_name = (
                extra_data.get("last_name", "") or data.get("last_name", "") or ""
            )
            if extra_data.get("email"):
                user.email = extra_data["email"]
        # Handle Apple provider
        # Apple only sends name on the FIRST authorization — subsequent logins omit it
        elif sociallogin.account.provider == "apple":
            extra_data = sociallogin.account.extra_data
            name_data = extra_data.get("name", {}) or {}
            user.first_name = (
                name_data.get("firstName", "") or data.get("first_name", "") or ""
            )
            user.last_name = (
                name_data.get("lastName", "") or data.get("last_name", "") or ""
            )
            if extra_data.get("email"):
                user.email = extra_data["email"]
        # Handle LuxID OIDC provider (POST Luxembourg CIAM)
        # OIDC standard claims: given_name, family_name, email
        # NB: `provider` may be "luxid" (if the SocialApp row has a custom
        # provider_id) or the bare "openid_connect" fallback. Crush.lu only
        # uses OIDC for LuxID, so both spellings are treated as LuxID.
        elif sociallogin.account.provider in ("luxid", "openid_connect"):
            extra_data = sociallogin.account.extra_data
            # allauth 65.x stores OIDC token response nested:
            # {"userinfo": {...}, "id_token": {...}}.  _pick_data() prefers
            # userinfo entirely, dropping id_token claims when userinfo is
            # present.  Merge both so email/name are found regardless of
            # which endpoint LuxID releases them through.
            _id_token = extra_data.get("id_token") or {}
            _userinfo = extra_data.get("userinfo") or {}
            _claims = {**_id_token, **_userinfo} or extra_data  # userinfo wins
            user.first_name = (
                _claims.get("given_name", "") or data.get("first_name", "") or ""
            )
            user.last_name = (
                _claims.get("family_name", "") or data.get("last_name", "") or ""
            )
            email = _claims.get("email") or data.get("email", "")
            if email:
                user.email = email
        else:
            # Other providers (LinkedIn, etc.)
            user.first_name = data.get("first_name", "") or ""
            user.last_name = data.get("last_name", "") or ""

        return user

    def get_signup_redirect_url(self, request):
        """Redirect to appropriate page after social signup based on domain."""
        if _is_crush_domain(request):
            # Check for pending gift to claim (highest priority)
            pending_gift_code = request.session.get("pending_gift_code")
            if pending_gift_code:
                return f"/journey/gift/{pending_gift_code}/claim/"
            # CRITICAL FIX: Always redirect to oauth_landing for Crush.lu
            # This returns 200 OK with JavaScript-delayed redirect to fix
            # Android PWA cookie timing issue (302 fires before cookie commit)
            return "/oauth/landing/"
        else:
            return "/profile/"

    def get_connect_redirect_url(self, request, socialaccount):
        """
        Redirect to appropriate page after connecting/disconnecting a social account.

        This handles both successful connections AND error cases (e.g., when trying
        to connect an account that's already linked to a different user).

        The error message is displayed via Django messages framework.
        """
        if _is_maxlooking(request):
            return "/profile/"
        if _is_crush_domain(request):
            # After LuxID connect, redirect to profile-submitted only when the
            # user has a pending submission — so they immediately see their
            # newly-approved state. If there is no pending submission (e.g. the
            # user connected LuxID from account settings after already being
            # approved), fall through to account settings as usual.
            if socialaccount.provider in ("luxid", "openid_connect"):
                try:
                    from crush_lu.models import CrushProfile, ProfileSubmission

                    # The auto_approve signal runs before this method, so by the
                    # time we check, status may already be "approved". The signal
                    # sets a session flag to let us know approval just happened.
                    _just_approved = False
                    if hasattr(request, "session"):
                        _just_approved = request.session.pop(
                            "luxid_just_auto_approved", False
                        )
                    _profile = CrushProfile.objects.get(user=socialaccount.user)
                    if (
                        _just_approved
                        or ProfileSubmission.objects.filter(
                            profile=_profile, status="pending"
                        ).exists()
                    ):
                        return "/id/verify/"  # Crush ID verify page (was /profile-submitted/)
                    # No submission at all — user connected LuxID during onboarding
                    # (e.g. Step 2 phone verification).  Route back to onboarding so
                    # they see their verified phone and can continue to Step 3.
                    if not ProfileSubmission.objects.filter(profile=_profile).exists():
                        lang = getattr(request, "LANGUAGE_CODE", "en")[:2]
                        return f"/{lang}/onboarding/"
                except Exception:
                    pass
            return "/id/account/?sub=settings"
        else:
            # Default to Allauth's connections page for other domains
            from django.urls import reverse

            return reverse("socialaccount_connections")


class MultiDomainAccountAdapter(DefaultAccountAdapter):
    """
    Multi-domain account adapter.
    Routes to appropriate pages based on domain.
    """

    def add_message(
        self,
        request,
        level,
        message_template=None,
        message_context=None,
        extra_tags="",
        message=None,
    ):
        """
        Suppress two allauth message banners on Crush.lu:

        - "Successfully signed in as {name}." is redundant (landing on the
          dashboard already confirms the login) and it renders the username,
          which breaks Crush.lu's privacy rule against exposing names.
        - "Confirmation email sent to {email}." fires on both signup and
          crush_lu:resend_verification (EmailAddress.send_confirmation()
          triggers it either way) and would print the member's full,
          unmasked address in a banner directly above the *masked* one on
          account/verification_sent_crush.html -- defeating that page's own
          masking. The page already says a link was sent, so the banner is
          redundant there too.

        Other platforms keep both default messages.
        """
        if (
            message_template
            in (
                "account/messages/logged_in.txt",
                "account/messages/email_confirmation_sent.txt",
            )
            and request is not None
            and _is_crush_domain(request)
            and not (
                message_template == "account/messages/email_confirmation_sent.txt"
                and getattr(request, "user", None) is not None
                and request.user.is_authenticated
            )
        ):
            return
        return super().add_message(
            request,
            level,
            message_template,
            message_context,
            extra_tags=extra_tags,
            message=message,
        )

    def send_password_reset_mail(self, user, email, context):
        """No reset link for coach playground members (test.crush.lu only).

        Practice and cast accounts have no password on purpose: a practice
        member is reached only through its coach's switch. A reset link would
        land in the coach's practice inbox and give the account a password
        that signs in without the coach. The reset page still answers as
        usual, so nothing tells an account apart.
        Spec: ai-memory-hub/specs/2026-11-13-crush-coach-playground.md
        """
        from crush_lu.models import PlaygroundAccount

        if PlaygroundAccount.objects.filter(
            user_id=user.pk,
            kind__in=(PlaygroundAccount.KIND_PRACTICE, PlaygroundAccount.KIND_CAST),
        ).exists():
            logger.info(
                "Password reset mail not sent to coach playground account %s", user.pk
            )
            return None
        return super().send_password_reset_mail(user, email, context)

    def send_mail(self, template_prefix, email, context):
        """
        Override email sending to use domain-specific configuration.

        Django Allauth calls this method to send verification emails, password resets, etc.
        We intercept it to use our domain-specific email utilities (Graph API for Crush.lu).
        """
        from allauth.core import context as allauth_context
        from azureproject.email_utils import send_domain_email
        from django.contrib.sites.models import Site
        from django.contrib.sites.shortcuts import get_current_site
        from django.template.loader import render_to_string

        # Get request from allauth's internal context (always available),
        # then fall back to the template context dict.
        # Allauth callers (send_confirmation_mail, send_password_reset_mail, etc.)
        # do NOT always include 'request' in the context dict, but allauth's
        # request context manager always has it.
        request = None
        try:
            request = allauth_context.request
        except (AttributeError, RuntimeError):
            pass
        if request is None:
            request = context.get("request")

        # Ensure request is in the template context for URL generation. SITE_ID
        # is intentionally unset on this multi-domain platform, so request-less
        # callers need an explicit default matching send_domain_email's fallback.
        ctx = {"request": request, "email": email}
        ctx.update(context)
        if not ctx.get("current_site"):
            ctx["current_site"] = (
                get_current_site(request)
                if request is not None
                else Site(domain="powerup.lu", name="Power Up")
            )

        # Do not let the global account/ template precedence leak another brand.
        if request and get_canonical_domain(request.get_host()) == "maxlooking.lu":
            ctx["event"] = template_prefix.rsplit("/", 1)[-1]
            template_prefix = "maxlooking/email/account"
        elif request and getattr(request, "urlconf", None) == "powerup_identity.urls":
            template_prefix = "powerup_identity/security"

        # Render email subject and body from Allauth templates
        subject = render_to_string(f"{template_prefix}_subject.txt", ctx)
        subject = " ".join(subject.splitlines()).strip()  # Remove newlines

        # Try HTML first, fallback to plain text.
        # Guard against templates that render empty/whitespace for the current
        # domain (e.g. email_confirmation_message.html gates its content on
        # 'crush.lu' in request.get_host and produces no output for other hosts).
        # Passing an empty string as html_message would send a blank HTML part,
        # so treat whitespace-only output the same as a missing template.
        try:
            html_message = (
                render_to_string(f"{template_prefix}_message.html", ctx) or None
            )
            if html_message and not html_message.strip():
                html_message = None
        except Exception:
            html_message = None

        message = render_to_string(f"{template_prefix}_message.txt", ctx)

        # Use domain-specific email sending (handles Graph API for Crush.lu)
        send_domain_email(
            subject=subject,
            message=message,
            recipient_list=[email],
            request=request,
            html_message=html_message,
            fail_silently=False,
        )

        logger.info(
            f"Sent Allauth email via domain-specific backend: {template_prefix} to {email}"
        )

    def login(self, request, user):
        """
        Override login to add session fixation protection.

        Rotates the session key after successful login to prevent
        session fixation attacks where an attacker sets a known
        session ID before authentication.
        """
        # Allauth has completed its login stages. The member dashboard must
        # never issue shared Django credentials for a privileged account.
        if getattr(request, "identity_portal", None) and (
            user.is_staff or user.is_superuser
        ):
            from powerup_identity.access import start_view

            raise ImmediateHttpResponse(start_view(request, user))

        # Rotate session key BEFORE login to prevent session fixation
        # This creates a new session ID while preserving session data
        if hasattr(request, "session") and request.session.session_key:
            request.session.cycle_key()
            logger.debug(
                f"[SECURITY] Session key rotated after login for user {user.id}"
            )

        # Call parent login
        return super().login(request, user)

    def get_client_ip(self, request) -> str:
        """
        Get the client IP address from the request.

        Azure App Service sets X-Forwarded-For with IP:PORT format (e.g., '94.252.75.68:22272'),
        but allauth's default implementation expects just the IP address.
        This override strips the port number to prevent "Invalid IP address" errors.
        """
        import ipaddress
        from django.core.exceptions import PermissionDenied

        x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
        if x_forwarded_for:
            # Azure may include port: "94.252.75.68:22272" - extract just IP
            ip_value = x_forwarded_for.split(",")[0].strip()
            # Strip port if present (handles both IPv4:port and [IPv6]:port)
            if ":" in ip_value:
                # Check if it's IPv6 (contains multiple colons) or IPv4:port
                if ip_value.count(":") == 1:
                    # IPv4:port format - strip the port
                    ip_value = ip_value.split(":")[0]
                elif ip_value.startswith("["):
                    # [IPv6]:port format
                    ip_value = ip_value.split("]")[0][1:]
                # else: plain IPv6 without port, use as-is
        else:
            ip_value = request.META.get("REMOTE_ADDR", "")

        # Validate it's a proper IP address
        try:
            ip_addr = ipaddress.ip_address(ip_value)
        except ValueError:
            logger.warning(f"Invalid IP address in request: {ip_value!r}")
            raise PermissionDenied(f"Invalid IP address: {ip_value!r}")

        return str(ip_addr)

    def pre_login(self, request, user, **kwargs):
        """
        On crush.lu, hold a social login until the account has a verified email.

        ``SOCIALACCOUNT_EMAIL_VERIFICATION = "none"`` trusts the provider's
        address. The social-signup completion form lets a member type an
        address when the provider gave none or it clashed (UX Wave 3, 2-15),
        and nobody has proven they own a typed address. Without this check,
        such an account would be logged in straight away and keep an unowned
        address. This covers later social logins too, so going back through
        the provider does not bypass the check. Provider-verified addresses
        are stored with ``verified=True``, so they pass unchanged.
        """
        response = super().pre_login(request, user, **kwargs)
        if response is not None:
            return response
        signal_kwargs = kwargs.get("signal_kwargs") or {}
        if (
            request is not None
            and signal_kwargs.get("sociallogin") is not None
            and _is_crush_domain(request)
        ):
            from allauth.account.models import EmailAddress
            from allauth.account.utils import has_verified_email

            if not has_verified_email(user):
                address = (
                    EmailAddress.objects.filter(user=user, verified=False)
                    .order_by("-primary", "pk")
                    .first()
                )
                if address is not None:
                    # allauth's rate-limited send (per-address cooldown), so
                    # repeated provider logins can't spam a typed address.
                    from allauth.account.internal.flows.email_verification import (
                        send_verification_email_to_address,
                    )

                    from crush_lu.views_account import (
                        _email_digest,
                        claim_resend_cooldown,
                        resend_cooldown_until,
                        start_resend_cooldown_display,
                    )

                    # Login stays held even if the mail fails; the member can
                    # retry from the verification page once the countdown
                    # (the same window as allauth's limiter) runs out. The
                    # countdown only moves when the limiter was consumed (a
                    # send, or a failure after it): a rate-limited retry keeps
                    # the existing deadline instead of pushing it forward.
                    try:
                        limiter_consumed = send_verification_email_to_address(
                            request, address, signup=kwargs.get("signup", False)
                        )
                    except Exception:
                        logger.exception(
                            "Sending the social-login verification email failed"
                        )
                        limiter_consumed = True
                    request.session["pending_verification_email"] = address.email
                    # The verification page may replace this held account's
                    # typed address ("Use a different address", #1059).
                    request.session["pending_verification_user_id"] = user.pk
                    # Issued-at: the rewrite is honoured only briefly and once.
                    request.session["pending_verification_user_id_at"] = int(
                        timezone.now().timestamp()
                    )
                    if limiter_consumed:
                        claim_resend_cooldown(address.email, force=True)
                        start_resend_cooldown_display(request, address.email)
                    else:
                        # Another session already holds this address's
                        # cooldown: show its real deadline now, so the page
                        # does not open with a live Resend button whose first
                        # click is silently dropped (#1116).
                        # A session that already counts down for this address
                        # keeps its own deadline.
                        until = resend_cooldown_until(address.email)
                        already_counting = request.session.get(
                            "resend_verification_cooldown_hash"
                        ) == _email_digest(address.email) and request.session.get(
                            "resend_verification_cooldown_until", 0
                        ) > int(
                            timezone.now().timestamp()
                        )
                        if until and not already_counting:
                            start_resend_cooldown_display(
                                request, address.email, until=until
                            )
                    return self.respond_email_verification_sent(request, user)
        return None

    def post_login(self, request, user, **kwargs):
        """
        Route logins completed inside the native-app auth sheet back to the
        mobile handoff endpoint.

        The iOS/Android shells open an in-app browser sheet at
        /api/mobile/<platform>/auth/handoff/, which stashes a session flag
        before bouncing to the login page. The normal return trip relies on the
        ?next= chain, which breaks whenever the user leaves the happy path
        inside the sheet (signup detour, language switch) — the user then ends
        up logged in on the website while the app waits forever for its
        crushlu:// callback.

        The flag only FILLS IN a missing redirect; an explicit ?next= always
        wins. On iOS the sheet shares Safari's cookie jar, so a cancelled sheet
        leaves a flag behind that an ordinary website login would otherwise
        pick up: deferring to ?next= keeps such a login on the destination the
        user actually asked for, and consuming the flag limits a stale one to a
        single login. Provider logins started inside the sheet do not depend on
        this path at all — crush_lu.oauth_statekit pins the handoff into the
        (database-backed) OAuth state, which arrives here as redirect_url.
        """
        if not kwargs.get("redirect_url"):
            from crush_lu.mobile_auth import consume_mobile_handoff_url

            handoff_url = consume_mobile_handoff_url(request)
            if handoff_url:
                kwargs["redirect_url"] = handoff_url
        return super().post_login(request, user, **kwargs)

    def _get_crush_redirect_url(self, request):
        """Get the appropriate redirect URL for Crush.lu after login."""
        if hasattr(request.user, "crushprofile"):
            return "/dashboard/"
        else:
            return "/create-profile/"

    def get_login_redirect_url(self, request):
        """Redirect to appropriate dashboard after login based on domain."""
        if _is_crush_domain(request):
            # Check for pending gift to claim (highest priority)
            pending_gift_code = request.session.get("pending_gift_code")
            if pending_gift_code:
                return f"/journey/gift/{pending_gift_code}/claim/"

            # Check for special user experience (set by user_logged_in signal)
            # This must be checked FIRST as it takes priority over other redirects
            if request.session.get("special_experience_active"):
                return "/special-welcome/"

            # Check if this is an OAuth login (has oauth_provider in session)
            # OAuth logins need the delayed redirect landing page
            if request.session.get("oauth_provider") or request.session.get(
                "oauth_popup_mode"
            ):
                # CRITICAL FIX: Redirect to oauth_landing for ALL OAuth flows
                # This returns 200 OK with JavaScript-delayed redirect to fix
                # Android PWA cookie timing issue (302 fires before cookie commit)
                return "/oauth/landing/"

            # Non-OAuth login (email/password) - direct to dashboard
            return self._get_crush_redirect_url(request)
        else:
            # Default behavior for other domains
            return "/profile/"

    def get_signup_redirect_url(self, request):
        """Redirect to appropriate page after signup based on domain."""
        if _is_crush_domain(request):
            # Check for pending gift to claim (highest priority)
            pending_gift_code = request.session.get("pending_gift_code")
            if pending_gift_code:
                return f"/journey/gift/{pending_gift_code}/claim/"
            return "/create-profile/"
        else:
            return "/profile/"

    def get_logout_redirect_url(self, request):
        """Redirect to home page after logout."""
        return "/"

    def is_open_for_signup(self, request):
        """
        Control signup availability per domain.

        Closed unless the domain is in FORM_SIGNUP_DOMAINS.
        """
        return _domain_allows_signup(request, FORM_SIGNUP_DOMAINS)

    def get_login_url(self, request):
        """
        Return the domain-specific login URL.
        This controls where Allauth redirects for login pages.
        """
        if _is_crush_domain(request):
            return "/login/"
        # Default Allauth login URL for other domains.
        return "/accounts/login/"

    def get_email_verification_redirect_url(self, email_address):
        """
        Send anonymous Crush.lu members to the tabbed /<lang>/login/ page
        after they confirm their email.

        The global ACCOUNT_EMAIL_CONFIRMATION_ANONYMOUS_REDIRECT_URL points at
        allauth's /accounts/login/, which every domain mounts. On Crush.lu that
        is a second, bare login page without the email prefill or a
        "Forgot your password?" link. The Crush tabbed page (UnifiedAuthView)
        pops the address that the email_confirmed handler in
        crush_lu/signals.py stashed in this same session, so the member only
        has to type their password.

        The confirm URL is language-neutral, so LocaleMiddleware has already
        activated the language from the cookie / Accept-Language; it is checked
        against LANGUAGES before it reaches the redirect. Authenticated users
        and every other domain keep allauth's behaviour.
        """
        request = self.request
        if (
            request is not None
            and not request.user.is_authenticated
            and _is_crush_domain(request)
        ):
            from django.conf import settings
            from django.utils import translation

            supported = {code for code, _name in settings.LANGUAGES}
            lang = translation.get_language()
            if lang not in supported:
                lang = settings.LANGUAGE_CODE
            return f"/{lang}/login/"
        return super().get_email_verification_redirect_url(email_address)
