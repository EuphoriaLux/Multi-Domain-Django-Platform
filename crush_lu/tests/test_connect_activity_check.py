"""Check production rollback safety without opening either product."""

import pytest
from django.core.checks.registry import registry

from azureproject.checks import check_connect_activity_pin


@pytest.mark.parametrize(
    "slot,looking,dashboard,pin,warns",
    [
        ("Production", False, False, False, False),
        ("Production", True, False, False, True),
        ("Production", False, True, False, True),
        ("Production", True, True, True, False),
        ("Production", False, False, True, False),
        ("staging", False, True, False, False),
    ],
)
def test_activity_pin_deploy_check(
    settings, monkeypatch, slot, looking, dashboard, pin, warns
):
    monkeypatch.setenv("WEBSITE_HOSTNAME", "example.azurewebsites.net")
    monkeypatch.setenv("WEBSITE_SLOT_NAME", slot)
    settings.MAXLOOKING_PRODUCTION_ENABLED = looking
    settings.POWERUP_ID_DASHBOARD_ENABLED = dashboard
    settings.CRUSH_CONNECT_REQUIRE_ACTIVITY = pin
    assert check_connect_activity_pin in registry.deployment_checks
    messages = check_connect_activity_pin(None)
    if warns:
        assert [message.id for message in messages] == ["azureproject.W002"]
        assert "CRUSH_CONNECT_REQUIRE_ACTIVITY=true" in messages[0].hint
    else:
        assert messages == []
