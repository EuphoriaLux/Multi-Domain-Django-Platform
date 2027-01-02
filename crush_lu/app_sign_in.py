"""The sign-in buttons on the first page of our phone app.

The app shows the same buttons as the website's sign-in page (``names``) and opens
the browser at ``/api/mobile/<platform>/auth/handoff/?…&provider=google``. That goes
straight on to Google (``start``), without the sign-in page and the "Continue" page
of ``/accounts/google/login/`` in between: the member has chosen already.

The "Continue" page keeps other websites from starting a sign-in in a member's
browser (issue #542). Here they could: Chrome says "cross-site" for a page that an app
opened, too, so nothing tells the two apart. They gain nothing by it. This only signs in
(``AuthProcess.LOGIN``) and never links an account, the provider signs in its own user,
and the code goes to our app, which drops one that it did not ask for.
"""

from allauth.socialaccount.providers.base import AuthProcess
from allauth.socialaccount.templatetags.socialaccount import get_providers

from .facebook_sign_in import keep_in_browser


def _providers(request):
    """LuxID first, then by name, as on the website's sign-in page."""
    found = {}
    for provider in get_providers({"request": request}):
        is_luxid = "luxid" in (provider.id, getattr(provider.app, "provider_id", ""))
        found.setdefault("luxid" if is_luxid else provider.id, provider)
    return dict(sorted(found.items(), key=lambda item: item[0] != "luxid"))


def names(request):
    return list(_providers(request))


def start(request, next_url):
    """On to the provider that was tapped in the app, and to ``next_url`` from there.

    None if the sign-in page has to do it. ``anew`` comes after signing out in the
    app: who is signed in in this browser doesn't count, and neither does the only
    account that Google or Microsoft know here.
    """
    name = request.GET.get("provider")
    anew = "anew" in request.GET
    if not name or (request.user.is_authenticated and not anew):
        return None
    provider = _providers(request).get(name)
    if provider is None:
        return None
    auth_params = provider.get_auth_params()
    if anew and name in ("google", "microsoft"):
        auth_params["prompt"] = "select_account"
    response = provider.redirect(
        request, AuthProcess.LOGIN, next_url=next_url, auth_params=auth_params
    )
    return keep_in_browser(request, response)
