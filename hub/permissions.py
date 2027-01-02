"""Access rules for Hub endpoints that plain staff status must not open.

Every active Crush Coach is ``is_staff`` (``crush_lu.signals
.manage_coach_staff_status``), so ``IsAdminUser`` alone lets each of them
through. Anything that publishes on the Crush.lu accounts needs more than that.
"""

from rest_framework.permissions import IsAdminUser

MANAGE_SOCIAL_PERMISSION = "hub.manage_socialpost"


def can_manage_social(user) -> bool:
    """May plan, approve and schedule posts on the Crush.lu accounts.

    Superusers always may. Anyone else needs the permission, granted per user
    in the Django admin ("Can plan and publish posts on the Crush.lu accounts").
    """
    return bool(
        user
        and user.is_authenticated
        and user.is_staff
        and user.has_perm(MANAGE_SOCIAL_PERMISSION)
    )


class CanManageSocial(IsAdminUser):
    message = "You are not allowed to manage the Crush.lu social accounts."

    def has_permission(self, request, view):
        return super().has_permission(request, view) and can_manage_social(request.user)
