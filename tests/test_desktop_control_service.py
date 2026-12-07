import asyncio

import pytest

from app.tools.desktop_control_service import DesktopControlService


def test_desktop_control_is_disarmed_by_default(monkeypatch):
    service = DesktopControlService()
    monkeypatch.setattr(service, "_platform_status", lambda: {"supported": True})
    status = service.status("user-1")
    assert status["supported"] is True
    assert status["armed"] is False


def test_desktop_actions_create_an_approval_request_and_wait(monkeypatch):
    service = DesktopControlService()
    monkeypatch.setattr(service, "_platform_status", lambda: {"supported": True})

    async def scenario():
        task = asyncio.create_task(service.execute("desktop_click", {"x": 10, "y": 10}, "user-1"))
        request = None
        for _ in range(20):
            request = service.permission_request("user-1")
            if request:
                break
            await asyncio.sleep(0)
        assert request["action"] == "desktop_click"
        assert request["decision"] == "pending"
        service.deny_permission("user-1")
        with pytest.raises(PermissionError, match="declined"):
            await task

    asyncio.run(scenario())

def test_task_level_permission_request_waits_for_user_decision(monkeypatch):
    service = DesktopControlService()
    monkeypatch.setattr(service, "_platform_status", lambda: {"supported": True})

    async def scenario():
        task = asyncio.create_task(service.request_permission("user-1"))
        request = None
        for _ in range(20):
            request = service.permission_request("user-1")
            if request:
                break
            await asyncio.sleep(0)
        assert request["action"] == "desktop_task"
        assert request["decision"] == "pending"
        service.deny_permission("user-1")
        with pytest.raises(PermissionError, match="declined"):
            await task

    asyncio.run(scenario())


def test_wayland_session_selects_portal_backend(monkeypatch):
    import platform
    import shutil
    import subprocess
    from types import SimpleNamespace

    from app.tools.wayland_desktop_backend import WaylandDesktopBackend

    service = DesktopControlService()
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/tmp/runtimeforce-test-runtime")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/runtimeforce-test-bus")
    monkeypatch.setattr(WaylandDesktopBackend, "dependencies", staticmethod(lambda: []))
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/gst-inspect-1.0")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))

    status = service._platform_status()

    assert status["supported"] is True
    assert status["backend"] == "XDG Desktop Portal + PipeWire"


def test_wayland_desktop_tools_are_dispatched_to_portal_backend(monkeypatch):
    class FakeWaylandBackend:
        async def screenshot(self):
            return {"success": True, "backend": "portal"}

    service = DesktopControlService()
    service._armed_user = "user-1"
    service._wayland_backend = FakeWaylandBackend()
    monkeypatch.setattr(service, "_platform_status", lambda: {"supported": True})

    result = asyncio.run(service.execute("desktop_screenshot", {}, "user-1"))

    assert result == {"success": True, "backend": "portal"}

def test_wayland_pointer_coordinates_scale_from_vision_thumbnail():
    from app.tools.wayland_desktop_backend import WaylandDesktopBackend

    backend = WaylandDesktopBackend()
    backend.width = 3840
    backend.height = 2160
    backend._image_width = 1600
    backend._image_height = 900

    assert backend._scale_coordinates(800, 450) == (1920.0, 1080.0)
