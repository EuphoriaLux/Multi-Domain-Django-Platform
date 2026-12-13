"""Crush Connect launch-phase helpers.

Access widens in stages through two settings:

- **PRELAUNCH** (both flags off): staff only; everyone else lands on the
  teaser / waitlist.
- **BETA** (candidate flag on, launch flag off): verified members can onboard
  and enter the Mix. Connect Week admits event-verified members, staff, and
  selected waitlist testers. Premium remains the human coach-pick layer.
- **LAUNCHED** (``CRUSH_CONNECT_LAUNCHED`` on): the candidate track is public
  and the beta flag is ignored. Connect Week does NOT open to everyone: a
  coach must still have seen the member, at an event or (where the January
  human-verification policy applies) in a LuxID + video check. Owner decision
  2026-12-13: the launch switch alone must never drop that requirement, so
  there is no second switch to remember on launch day.

``candidate_access_open()`` gates onboarding, the Mix, catalogue, and profile
surfaces. ``cycle_access_open(user)`` adds the member-specific Connect Week beta
gate. Premium coach picks use membership entitlement and are not an automated
matching workflow.
"""

from django.conf import settings


def candidate_access_open():
    """True when the candidate track (onboarding / Mix / catalogue) is
    reachable by eligible members — full launch OR the beta candidate-open phase.
    Staff bypass is handled separately at each call site."""
    return bool(
        getattr(settings, "CRUSH_CONNECT_LAUNCHED", False)
        or getattr(settings, "CRUSH_CONNECT_CANDIDATE_OPEN", False)
    )


def is_selected_beta_tester(user):
    """True if ``user`` is a hand-picked waitlist beta tester
    (``CrushConnectWaitlist.selected_as_tester``)."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    waitlist = getattr(user, "crush_connect_waitlist", None)
    return bool(waitlist and waitlist.selected_as_tester)


def is_event_verified_member(user):
    """True if ``user`` has coach-verified in-person event attendance."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    profile = getattr(user, "crushprofile", None)
    return bool(profile and profile.has_attended_event)


def cycle_access_open(user):
    """Whether this user's phase lets them reach Connect Week.

    Connect Week needs a coach to have seen the member, in every phase: staff
    and selected testers aside, that is coach-attested event attendance, or,
    where the January policy applies (global or pilot enrollment), event or
    explicit video evidence. Full launch does not lift it: before 2026-12-13
    ``CRUSH_CONNECT_LAUNCHED`` returned True here for everyone unless the
    policy switch was also on, so launching with one switch would have opened
    Connect Week to members no coach had seen. Feature-level readiness gates
    stay separate.
    """
    from crush_lu.services.connect_verification import (
        human_verification_method,
        human_verification_policy_applies,
    )

    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_staff", False) or is_selected_beta_tester(user):
        return True
    if human_verification_policy_applies(user):
        # Full launch widens the phase, not the personal verification policy.
        return candidate_access_open() and bool(human_verification_method(user))
    return is_event_verified_member(user)
