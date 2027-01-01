"""
Custom OAuth State Kit for Crush.lu

This module monkey-patches allauth's statekit to use database storage
instead of session storage. This solves the Android PWA OAuth issue where
the OAuth flow opens in system browser (different session).

Usage:
    Import this module early in your Django startup (e.g., in settings or apps.py)
    to apply the monkey-patch.

How it works:
1. When OAuth starts, we store state in both session (for compatibility) AND database
2. When OAuth callback arrives, we try session first (fast path)
3. If session lookup fails, we fall back to database lookup
4. This allows OAuth to work even when sessions don't persist across browser contexts
"""

import inspect
import ipaddress
import json
import logging
from typing import Any, Dict, Optional

from django.core.exceptions import PermissionDenied
from django.utils import timezone

logger = logging.getLogger(__name__)

# Flag to track if patching has been applied
_patched = False
_patch_verified = False


def is_patched() -> bool:
    """Check if the OAuth statekit has been patched."""
    return _patched


def _luxid_connect(request, provider_id, state):
    """Pre-65.20 allauth doesn't pass a provider ID to statekit."""
    if not state or state.get("process") != "connect":
        return False
    if provider_id is None:
        return request.path.startswith("/accounts/luxid/")
    return provider_id == "luxid"


def ensure_patched():
    """Ensure the OAuth statekit is patched. Safe to call multiple times."""
    if not _patched:
        patch_allauth_statekit()
    return _patched


def get_client_ip(request) -> Optional[str]:
    """Extract client IP address from request (without port)."""
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        ip = x_forwarded_for.split(",")[0].strip()
    else:
        ip = request.META.get("REMOTE_ADDR")

    if not ip:
        return ip

    # Bracketed IPv6, optionally with port:
    # "[2001:db8:1::1]:443" -> "2001:db8:1::1"
    if ip.startswith("["):
        host, _, _rest = ip[1:].partition("]")
        ip = host
    # IPv4 with port: "203.0.113.10:1234" -> "203.0.113.10".
    # Plain IPv6 contains multiple colons and must not be split.
    elif ip.count(":") == 1:
        host, port = ip.rsplit(":", 1)
        if port.isdigit():
            ip = host

    # Normalize valid IPs so equivalent IPv6 spellings share one rate-limit key.
    try:
        return str(ipaddress.ip_address(ip))
    except ValueError:
        return ip


def patch_allauth_statekit():
    """
    Monkey-patch allauth's statekit to use database-backed state storage.

    This allows OAuth state to persist across browser context switches,
    which is essential for Android PWA OAuth flows.
    """
    global _patched
    if _patched:
        return

    try:
        from allauth.socialaccount.internal import statekit
    except ImportError:
        logger.warning("Could not import allauth statekit - OAuth patches not applied")
        return

    # Store original functions
    _original_stash_state = statekit.stash_state
    _original_unstash_state = statekit.unstash_state
    _original_unstash_last_state = statekit.unstash_last_state

    # allauth 65.20 binds every stashed state to the provider that stashed it:
    # the statekit functions became keyword-only and take provider_id (plus
    # raises= when unstashing). The wrappers accept both call styles, so the
    # allauth version on either side of that change keeps social login working.
    binds_provider = (
        "provider_id" in inspect.signature(_original_stash_state).parameters
    )

    def _provider_kwargs(provider_id: Optional[str]) -> Dict[str, Any]:
        """The provider_id argument for the original functions, if they take it."""
        if not binds_provider:
            return {}
        if provider_id is None:
            # allauth reads a missing provider as "any provider", so a caller
            # that forgot it must fail like allauth's own keyword-only argument.
            raise TypeError("missing required keyword argument: 'provider_id'")
        return {"provider_id": provider_id}

    def db_stash_state(
        request,
        state: Optional[Dict[str, Any]] = None,
        state_id: Optional[str] = None,
        *,
        provider_id: Optional[str] = None,
    ) -> str:
        """
        Enhanced stash_state that stores in both session AND database.

        Args:
            request: Django request object
            state: State dictionary to store
            state_id: Optional state ID (generated if not provided)
            provider_id: The provider's sub_id (allauth 65.20+ passes it)

        Returns:
            state_id: The state identifier to pass to OAuth provider
        """
        provider_kwargs = _provider_kwargs(provider_id)

        # MaxLooking and Power-Up ID have host-only sessions and no Crush PWA handoff.
        if getattr(request, "urlconf", None) in (
            "azureproject.urls_maxlooking",
            "powerup_identity.urls",
        ):
            return _original_stash_state(
                request, state=state, state_id=state_id, **provider_kwargs
            )

        # A cross-browser return may no longer be signed in as the member
        # who asked to link LuxID. Bind the intent in the server-side state.
        if _luxid_connect(request, provider_id, state):
            state["luxid_member_id"] = request.user.pk

        # Check for popup mode parameter and store in session
        # This happens BEFORE the redirect to the OAuth provider
        is_popup = request.GET.get("popup") == "1"
        if is_popup:
            request.session["oauth_popup_mode"] = True
            logger.debug("[OAUTH] Popup mode detected and stored in session")

        # Native-app auth sheet: if this provider login starts inside an
        # iOS/Android handoff flow that has lost its ?next= (signup detour,
        # language switch), pin the handoff into the OAuth state itself. The
        # state is database-backed, so unlike the session flag it survives the
        # cross-browser and replayed-callback paths below - and it is bound to
        # this one OAuth flow rather than to the whole browser session.
        try:
            if not state.get("next"):
                from crush_lu.mobile_auth import peek_mobile_handoff_url

                handoff_url = peek_mobile_handoff_url(request)
                if handoff_url:
                    state["next"] = handoff_url
                    logger.info("[OAUTH] Pinned native-app handoff into OAuth state")
        except Exception as e:
            # Never block the login over this - the session flag still applies.
            logger.error(f"[OAUTH] Failed to pin native-app handoff: {e}")

        # First, use original session-based storage (for compatibility)
        try:
            state_id = _original_stash_state(
                request, state=state, state_id=state_id, **provider_kwargs
            )
            logger.debug(f"[OAUTH] State {state_id[:8]}... stored in session")
        except Exception as e:
            logger.error(f"[OAUTH] Session state storage failed: {e}")
            raise

        # Also store in database for cross-browser persistence
        try:
            from crush_lu.models import OAuthState

            from crush_lu.oauth_recovery import bind_browser_state

            # Get request metadata for security tracking
            user_agent = request.META.get("HTTP_USER_AGENT", "")
            ip_address = get_client_ip(request)

            # The provider the state is bound to. allauth 65.20+ names it (its
            # sub_id, which the DB fallback checks); older versions leave it
            # to the state or the request path.
            provider = provider_id or state.get("provider", "")
            if not provider:
                # Try to get from request path (e.g., /accounts/facebook/login/)
                path = request.path
                if "/accounts/" in path:
                    parts = path.strip("/").split("/")
                    if len(parts) >= 2:
                        provider = parts[1]  # e.g., 'facebook'

            # Create database record (delete existing first to avoid duplicates)
            deleted_count, _ = OAuthState.objects.filter(state_id=state_id).delete()

            OAuthState.objects.create(
                state_id=state_id,
                state_data=json.dumps(state),
                auth_origin_hash=bind_browser_state(request),
                expires_at=timezone.now() + timezone.timedelta(minutes=15),
                provider=provider,
                user_agent=user_agent[:500] if user_agent else "",
                ip_address=ip_address,
                is_popup=is_popup,
            )
            logger.debug(
                f"[OAUTH] State {state_id[:8]}... stored in DB (provider={provider})"
            )

        except Exception as e:
            # Log error but don't fail - session storage is the primary mechanism
            logger.error(f"[OAUTH] Database state storage failed: {e}")

        return state_id

    def _restore_handoff(request, state) -> None:
        """Put a native-app handoff pinned in the OAuth state back on the session.

        Needed whichever lookup found the state: with no usable session the
        flag is gone, and with a live session it may have expired (its
        10-minute lifetime starts at sheet entry, the state's at provider
        start). Without it, error and cancellation pages stop looking like the
        iOS auth sheet and serve tracking tags and the consent banner.
        """
        try:
            from crush_lu.mobile_auth import restore_mobile_handoff_from_state

            restore_mobile_handoff_from_state(request, state)
        except Exception as e:
            logger.error(f"[OAUTH] Failed to restore native-app handoff: {e}")

    def db_unstash_state(
        request,
        state_id: Optional[str] = None,
        *,
        provider_id: Optional[str] = None,
        raises: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Enhanced unstash_state that tries session first, then database.

        Args:
            request: Django request object
            state_id: The state identifier from OAuth callback
            provider_id: The provider's sub_id (allauth 65.20+ passes it)
            raises: Raise PermissionDenied instead of returning None

        Returns:
            State dictionary, or None if not found/expired/used
        """
        provider_kwargs = _provider_kwargs(provider_id)
        # raises= is never forwarded: the original would raise before the
        # database fallback below had a chance to find the state.
        state = _unstash_state(request, state_id, provider_id, provider_kwargs)
        if state is None and raises:
            raise PermissionDenied()
        # populate_user runs before allauth attaches this state to SocialLogin.
        # Only use the single-use state recovered above, never callback params.
        if _luxid_connect(request, provider_id, state):
            request._luxid_connect_state = state
        return state

    def _unstash_state(
        request,
        state_id: str,
        provider_id: Optional[str],
        provider_kwargs: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        # First, try original session-based lookup (fast path)
        state = _original_unstash_state(request, state_id=state_id, **provider_kwargs)
        if getattr(request, "urlconf", None) in (
            "azureproject.urls_maxlooking",
            "powerup_identity.urls",
        ):
            return state
        if state is not None:
            logger.debug(f"[OAUTH] State {state_id[:8]}... found in session")
            # Session and cross-browser callbacks share a single consume gate.
            # A state already consumed in another browser must not be revived
            # by the still-present originating session's copy.
            from crush_lu.models import OAuthState

            if OAuthState.objects.filter(state_id=state_id).exists():
                if OAuthState.get_and_consume_state(state_id) is None:
                    return None
            _restore_handoff(request, state)
            request._oauth_callback_state_id = state_id
            return state

        # Session lookup failed - try database (cross-browser case, e.g., Android PWA)
        logger.info(
            f"[OAUTH] State {state_id[:8]}... not in session, trying database fallback"
        )
        try:
            from crush_lu.models import OAuthState

            from crush_lu.oauth_recovery import callback_browser_hash

            browser_hash = callback_browser_hash(request)
            if not browser_hash:
                logger.warning(
                    "[OAUTH] Missing callback browser proof; restart sign-in"
                )
                return None
            # Only the provider that stashed the state may consume it.
            state = OAuthState.get_and_consume_state(
                state_id, browser_hash=browser_hash, provider=provider_id
            )
            if state:
                logger.info(
                    f"[OAUTH] State {state_id[:8]}... retrieved from database (cross-browser)"
                )
                _restore_handoff(request, state)
                request._oauth_callback_state_id = state_id
                return state
            else:
                # State not found - this is an error condition
                existing = OAuthState.objects.filter(state_id=state_id).first()
                if existing:
                    logger.warning(
                        f"[OAUTH] State {state_id[:8]}... in DB but invalid (used={existing.used}, expired={timezone.now() > existing.expires_at})"
                    )
                else:
                    logger.warning(
                        f"[OAUTH] State {state_id[:8]}... not found in session or database"
                    )
        except Exception as e:
            logger.error(f"[OAUTH] Database state lookup failed: {e}")

        return None

    def db_unstash_last_state(
        request, *, provider_id: Optional[str] = None, raises: bool = False
    ) -> Optional[Dict[str, Any]]:
        """
        Retrieve a session-bound state for providers without a state parameter.

        Used for providers that don't support state parameter.
        """
        # Session only. An IP address is not proof of client possession
        # (shared NAT, proxies). Providers without state must retain their
        # session rather than select another browser's most recent flow from
        # the database.
        state = _original_unstash_last_state(request, **_provider_kwargs(provider_id))
        if state is None and raises:
            raise PermissionDenied()
        return state

    # Apply patches
    statekit.stash_state = db_stash_state
    statekit.unstash_state = db_unstash_state
    statekit.unstash_last_state = db_unstash_last_state

    _patched = True
    logger.info("[OAUTH] Database-backed OAuth state storage enabled")

    # Verify the patch was applied correctly (only log errors)
    if statekit.stash_state != db_stash_state:
        logger.error("[OAUTH] CRITICAL: stash_state patch not applied!")
    if statekit.unstash_state != db_unstash_state:
        logger.error("[OAUTH] CRITICAL: unstash_state patch not applied!")
    if statekit.unstash_last_state != db_unstash_last_state:
        logger.error("[OAUTH] CRITICAL: unstash_last_state patch not applied!")


def cleanup_expired_states():
    """
    Cleanup expired OAuth states.

    Call this periodically (e.g., in a management command or celery task).
    """
    try:
        from crush_lu.models import OAuthState

        expired_count = OAuthState.cleanup_expired()
        used_count = OAuthState.cleanup_old_used(hours=24)
        if expired_count or used_count:
            logger.info(
                f"Cleaned up {expired_count} expired and {used_count} old used OAuth states"
            )
    except Exception as e:
        logger.error(f"Failed to cleanup OAuth states: {e}")
