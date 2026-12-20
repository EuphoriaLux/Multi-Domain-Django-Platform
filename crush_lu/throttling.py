"""
Custom rate limiting / throttling classes for Crush.lu authentication endpoints.

These throttles are designed to prevent brute-force attacks on sensitive endpoints
like login, signup, and phone verification while allowing legitimate users to proceed.

Usage:
    Apply to views using the @throttle_classes decorator or throttle_classes attribute:

    from crush_lu.throttling import LoginRateThrottle

    @api_view(['POST'])
    @throttle_classes([LoginRateThrottle])
    def login_view(request):
        ...

Rates are configured in settings.py under REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']
"""

from rest_framework.throttling import SimpleRateThrottle

from crush_lu.oauth_statekit import get_client_ip


class ClientIPThrottleMixin:
    """Key throttles on the bare client IP.

    Azure's X-Forwarded-For is ``IP:PORT`` and the port changes with every
    TCP connection, so DRF's default ``get_ident`` (the whole header) hands
    each new connection a fresh bucket. Same normalisation as the
    ``@ratelimit`` decorator.
    """

    def get_ident(self, request):
        return get_client_ip(request) or "unknown"


class LoginRateThrottle(ClientIPThrottleMixin, SimpleRateThrottle):
    """
    Throttle for login attempts.
    Uses IP address as the cache key to prevent brute-force attacks.
    Default: 5 attempts per minute (configured in settings.py)
    """

    scope = "login"

    def get_cache_key(self, request, view):
        # Use IP address for anonymous login attempts
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class SignupRateThrottle(ClientIPThrottleMixin, SimpleRateThrottle):
    """
    Throttle for signup/registration attempts.
    Stricter than login to prevent mass account creation.
    Default: 3 attempts per minute (configured in settings.py)
    """

    scope = "signup"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class PhoneVerificationRateThrottle(ClientIPThrottleMixin, SimpleRateThrottle):
    """
    Throttle for phone verification attempts.
    Prevents abuse of SMS sending functionality.
    Default: 3 attempts per minute (configured in settings.py)
    """

    scope = "phone_verify"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class QuizPinRateThrottle(ClientIPThrottleMixin, SimpleRateThrottle):
    """
    Throttle for quiz projector PIN verification attempts.

    The display_token on QuizEvent is a short string (4 chars in
    practice), so an unrate-limited verify endpoint would let a script
    brute-force its way onto a projector display. Limit by IP to keep
    the attack surface narrow without breaking legitimate retries when
    a coach mistypes.

    Default: 5 attempts per minute (configured in settings.py).
    """

    scope = "quiz_pin"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class PasswordResetRateThrottle(ClientIPThrottleMixin, SimpleRateThrottle):
    """
    Throttle for password reset requests.
    Prevents email enumeration and spam via password reset emails.
    Default: 3 attempts per hour (configured in settings.py)
    """

    scope = "password_reset"

    def get_cache_key(self, request, view):
        # A member can recover the same account on either new host. Keep
        # reset requests in the shared email budget. Submitting the new
        # password does not send a reset email, so give those posts their
        # own equally limited bucket shared by the two products. Other hosts
        # (including Crush) retain their original key on every path.
        scope = self.scope
        if getattr(request, "urlconf", None) in {
            "azureproject.urls_maxlooking",
            "powerup_identity.urls",
        } and request.path_info.startswith("/accounts/password/reset/key/"):
            scope = "password_reset_completion"
        return self.cache_format % {
            "scope": scope,
            "ident": self.get_ident(request),
        }


def ratelimit_view(throttle_classes):
    """
    Decorator to apply rate limiting to Django views (not DRF views).

    This wraps a standard Django view with DRF throttling logic.

    Usage:
        @ratelimit_view([LoginRateThrottle])
        def my_view(request):
            ...

    Returns 429 Too Many Requests if rate limit exceeded.
    """
    from functools import wraps
    from django.http import HttpResponse

    def decorator(view_func):
        @wraps(view_func)
        def wrapped_view(request, *args, **kwargs):
            # Check each throttle
            for throttle_class in throttle_classes:
                throttle = throttle_class()
                if not throttle.allow_request(request, None):
                    wait = throttle.wait()
                    response = HttpResponse(
                        f"Rate limit exceeded. Try again in {int(wait)} seconds.",
                        status=429,
                        content_type="text/plain",
                    )
                    response["Retry-After"] = str(int(wait))
                    return response
            return view_func(request, *args, **kwargs)

        return wrapped_view

    return decorator
