import asyncio

import pytest

from app.tools.desktop_control_service import DesktopControlService


def test_desktop_control_is_disarmed_by_default(monkeypatch):
    service = DesktopControlService()
    monkeypatch.setattr(service, "_platform_status", lambda: {"supported": True})
    status = service.status("user-1")
    assert status["supported"] is True
    assert status["armed"] is False


def test_desktop_actions_require_explicit_local_arming(monkeypatch):
    service = DesktopControlService()
    monkeypatch.setattr(service, "_platform_status", lambda: {"supported": True})
    with pytest.raises(PermissionError, match="not armed"):
        asyncio.run(service.execute("desktop_click", {"x": 10, "y": 10}, "user-1"))
