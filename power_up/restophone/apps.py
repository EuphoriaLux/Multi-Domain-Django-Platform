from django.apps import AppConfig


class RestophoneConfig(AppConfig):
    """Restophone — table-to-table WebRTC phones, part of the Power-Up submodule family."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "power_up.restophone"
    label = "restophone"
    verbose_name = "Restophone Table Phones"
