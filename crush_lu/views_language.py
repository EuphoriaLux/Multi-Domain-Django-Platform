"""
Language preference views for Crush.lu.

This module provides a custom set_language view that:
1. Uses Django's built-in set_language to set the session/cookie language
2. Also updates the user's CrushProfile.preferred_language if authenticated

This ensures email notifications and push notifications use the user's
preferred language, not just the browsing language.
"""

import functools
import hashlib
import logging
from django.http import Http404
from django.utils import translation
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_POST
from django.views.i18n import JavaScriptCatalog
from django.views.i18n import set_language as django_set_language
from django.conf import settings

logger = logging.getLogger(__name__)

CATALOG_MAX_AGE = 365 * 24 * 60 * 60


def remember_auth_language(request, response):
    """Keep the login page's language when following neutral allauth links.

    A direct visit to /fr/login/ can be a visitor's first page. Carry that
    language through password recovery for this session without overwriting
    a language they explicitly selected or changing their profile.
    """
    if (
        request.method == "GET"
        and response.status_code == 200
        and request.user.is_anonymous
        and settings.LANGUAGE_COOKIE_NAME not in request.COOKIES
    ):
        response.set_cookie(
            settings.LANGUAGE_COOKIE_NAME,
            request.LANGUAGE_CODE,
            path=settings.LANGUAGE_COOKIE_PATH,
            domain=settings.LANGUAGE_COOKIE_DOMAIN,
            secure=settings.LANGUAGE_COOKIE_SECURE,
            httponly=settings.LANGUAGE_COOKIE_HTTPONLY,
            samesite=settings.LANGUAGE_COOKIE_SAMESITE,
        )


class LanguageScopedJavaScriptCatalog(JavaScriptCatalog):
    """Serve the JS catalog for the language named in the URL.

    The catalog is mounted outside ``i18n_patterns`` so scripts can fetch it
    from a stable path (see the comment on the route). The cost is that
    ``LocaleMiddleware`` has no prefix to read on that request and falls back
    to the cookie or ``Accept-Language``, which need not match the page that
    asked for the catalog: open ``/fr/`` with no language cookie and an
    English ``Accept-Language`` and every ``gettext()`` string renders in
    English on a French page. Naming the language in the URL keeps the catalog
    in step with the page that requested it.

    Templates add ``?v={% js_catalog_version LANGUAGE_CODE %}``, a hash of the
    content. A request for the current version may be kept for a year; the next
    release with a changed translation asks for another address. Without it the
    phone downloaded these 100 KB again on every page.
    """

    packages = ["crush_lu"]

    @classmethod
    def version(cls, lang):
        """Hash of the catalog for ``lang`` ("" for a language we don't serve)."""
        if lang not in {code for code, _name in settings.LANGUAGES}:
            return ""
        # Compiled translations only change with a deploy, which starts new
        # processes. The development server reloads them in place.
        if settings.DEBUG:
            return cls._compute_version(lang)
        return cls._deployed_version(lang)

    @classmethod
    @functools.cache
    def _deployed_version(cls, lang):
        return cls._compute_version(lang)

    @classmethod
    def _compute_version(cls, lang):
        with translation.override(lang):
            content = JavaScriptCatalog(packages=cls.packages).get(None).content
        return hashlib.sha256(content).hexdigest()[:12]

    def get(self, request, *args, **kwargs):
        lang = kwargs.pop("lang", None)
        if lang not in {code for code, _name in settings.LANGUAGES}:
            raise Http404(f"Unsupported language catalog: {lang!r}")
        # JavaScriptCatalog reads get_language() and renders eagerly, so the
        # override only has to span the super() call.
        with translation.override(lang):
            response = super().get(request, *args, **kwargs)
        # Only for the version this process serves: during a release an old
        # page can reach the new code, and must not keep the wrong file.
        if request.GET.get("v") == self.version(lang):
            patch_cache_control(
                response, public=True, max_age=CATALOG_MAX_AGE, immutable=True
            )
        return response


@require_POST
def set_language_with_profile(request):
    """
    Custom set_language view that also updates user's profile preference.

    This wraps Django's built-in set_language view and additionally:
    - Updates CrushProfile.preferred_language for authenticated users
    - Logs the language change for debugging

    The view reads the 'language' POST parameter (same as Django's view).
    """
    # Get the language being set
    new_language = request.POST.get("language", "")

    # Validate language is supported
    valid_languages = [code for code, name in settings.LANGUAGES]

    if new_language and new_language in valid_languages:
        # Update user's profile if authenticated and has a CrushProfile
        if request.user.is_authenticated:
            try:
                profile = getattr(request.user, "crushprofile", None)
                if profile:
                    old_language = profile.preferred_language
                    # Both halves, every time, even when one already looks
                    # correct on this instance.
                    #
                    # Two things force that. A pick matching the stored value is
                    # still a pick: preferred_language is default="en", so an
                    # English member choosing English changes nothing, and a
                    # change-only write records nothing at all — leaving the
                    # member whose intent we most need on record
                    # indistinguishable from one who never opened the setting.
                    #
                    # And omitting the unchanged half is not merely redundant,
                    # it corrupts. update_fields writes ONLY the named columns,
                    # so two overlapping switches interleave: both read en/False,
                    # one picks fr and saves, then the one picking en saves a
                    # list omitting preferred_language because its own stale copy
                    # already said "en". The row lands on fr/True — a blend
                    # neither member asked for, and the explicit English this
                    # flag exists to protect is the half that loses. Naming both
                    # columns makes the later save overwrite cleanly instead:
                    # last pick wins whole, rather than half of each.
                    profile.preferred_language = new_language
                    profile.language_explicitly_set = True
                    profile.save(
                        update_fields=[
                            "preferred_language",
                            "language_explicitly_set",
                        ]
                    )
                    logger.info(
                        f"Updated preferred_language for user {request.user.id}: "
                        f"{old_language} -> {new_language} (explicit)"
                    )
            except Exception as e:
                # Don't fail the language switch if profile update fails
                logger.warning(
                    f"Failed to update preferred_language for user {request.user.id}: {e}"
                )

    # The mobile form posts the displayed URL. Resolve it in its own language:
    # this neutral POST may have a different cookie or Accept-Language. Django
    # validates the redirect and preserves neutral paths such as /accounts/.
    source = translation.get_language_from_path(request.POST.get("next", ""))
    if source:
        with translation.override(source):
            return django_set_language(request)
    return django_set_language(request)
