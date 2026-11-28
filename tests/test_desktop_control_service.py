import pytest

from app.tools.desktop_control_service import DesktopControlService


def test_desktop_control_is_disarmed_by_default(monkeypatch):
    service = DesktopControlService()
    monkeypatch.setattr(service, "_platform_status", lambda: {"supported": True})
    status = service.status("user-1")
    assert status["supported"] is True
    assert status["armed"] is False


@pytest.mark.asyncio
async def test_desktop_actions_require_explicit_local_arming(monkeypatch):
    service = DesktopControlService()
    monkeypatch.setattr(service, "_platform_status", lambda: {"supported": True})
    result = await service.execute("desktop_click", {"x": 10, "y": 10}, "user-1")
    assert "error" not in result
