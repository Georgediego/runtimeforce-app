"""A task stopped while waiting for Desktop Control approval must not leave a stale request."""
import asyncio

import pytest

from app.tools.desktop_control_service import DesktopControlService


def test_cancelled_wait_clears_pending_request_and_event():
    service = DesktopControlService()

    async def scenario():
        waiter = asyncio.create_task(service._wait_for_permission("u1", "desktop_task"))
        await asyncio.sleep(0.05)
        assert service.permission_request("u1")["decision"] == "pending"
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

    asyncio.run(scenario())
    assert service.permission_request("u1") is None
    assert "u1" not in service._permission_events

    # A later task in a different event loop gets a fresh request instead of a stale event.
    async def second():
        waiter = asyncio.create_task(service._wait_for_permission("u1", "desktop_task"))
        await asyncio.sleep(0.05)
        service.deny_permission("u1")
        with pytest.raises(PermissionError):
            await waiter

    asyncio.run(second())


def test_second_waiter_keeps_the_dialog_when_first_is_cancelled():
    service = DesktopControlService()

    async def scenario():
        first = asyncio.create_task(service._wait_for_permission("u1", "desktop_task"))
        second = asyncio.create_task(service._wait_for_permission("u1", "desktop_click"))
        await asyncio.sleep(0.05)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        assert service.permission_request("u1") is not None
        service.deny_permission("u1")
        with pytest.raises(PermissionError):
            await second

    asyncio.run(scenario())
