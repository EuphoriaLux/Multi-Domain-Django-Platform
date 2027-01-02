"""Shared helpers for the Hub tests."""

from django.contrib.auth.models import Permission


def allow_social(user):
    """Grant the permission the social planning endpoints ask for."""
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="hub", codename="manage_socialpost"
        )
    )
    return user
