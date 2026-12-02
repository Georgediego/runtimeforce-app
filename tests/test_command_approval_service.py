import asyncio
import sqlite3

import pytest

from app.services.terminal.command_approval_service import CommandApprovalService


class SQLiteDB:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row

    def get_connection(self):
        return self.connection


def test_missing_approval_is_reported_as_expired():
    service = CommandApprovalService(SQLiteDB())

    result = asyncio.run(service.decide("stale-id", "user@example.com", "once"))

    assert result == {"status": "expired"}


def test_duplicate_decision_is_idempotent():
    service = CommandApprovalService(SQLiteDB())

    async def decide_twice():
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        service._pending["pending-1"] = {
            "pending_id": "pending-1",
            "user_id": "user@example.com",
            "session_id": "session-1",
            "project_id": "project-1",
            "workspace_id": "workspace-1",
            "target": "local",
            "command": "pwd",
            "command_hash": "hash",
            "cwd": "/workspace",
            "future": future,
        }
        first = await service.decide("pending-1", "user@example.com", "once")
        second = await service.decide("pending-1", "user@example.com", "once")
        return first, second

    first, second = asyncio.run(decide_twice())

    assert first == {"status": "approved"}
    assert second == {"status": "expired"}


def test_approval_cannot_be_decided_by_another_user():
    service = CommandApprovalService(SQLiteDB())

    async def decide_as_other_user():
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        service._pending["pending-2"] = {
            "pending_id": "pending-2",
            "user_id": "owner@example.com",
            "session_id": "session-2",
            "project_id": "",
            "workspace_id": "",
            "target": "local",
            "command": "pwd",
            "command_hash": "hash",
            "cwd": "",
            "future": future,
        }
        with pytest.raises(KeyError):
            await service.decide("pending-2", "other@example.com", "once")

    asyncio.run(decide_as_other_user())



def test_project_wide_grant_skips_future_command_prompts_until_restart():
    service = CommandApprovalService(SQLiteDB())

    async def approve_project_and_check():
        pending_task = asyncio.create_task(service.require_approval(
            "sudo apt update",
            metadata={"user_id": "user@example.com", "project_id": "project-1", "target": "local"},
        ))
        await asyncio.sleep(0)
        pending = await service.list_pending("user@example.com")
        assert len(pending) == 1
        decision = await service.decide(pending[0]["pending_id"], "user@example.com", "project_all")
        assert decision == {"status": "approved"}
        await pending_task

        # A different command in the same project no longer asks for approval.
        await service.require_approval(
            "rm -rf build",
            metadata={"user_id": "user@example.com", "project_id": "project-1", "target": "local"},
        )

        await service.close_all()
        assert ("user@example.com", "project-1") not in service._project_grants

    asyncio.run(approve_project_and_check())
