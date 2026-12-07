"""Confirmation-based policy for out-of-workspace access, git commits, and sensitive writes."""
import asyncio
import json
import sqlite3
import subprocess

import pytest

from app.services.terminal.command_approval_service import CommandApprovalService
from app.services.workspace.workspace_local_driver import WorkspaceLocalDriver
from app.tools.tool_dispatcher_service import ToolDispatcherService


class SQLiteDB:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row

    def get_connection(self):
        return self.connection


def _driver(root, service):
    driver = WorkspaceLocalDriver(str(root))
    driver.command_approval_service = service
    driver.command_approval_metadata = {
        "user_id": "user-1", "workspace_id": "ws-1", "project_id": "p-1", "target": "local",
    }
    return driver


async def _dispatch_with_decision(service, driver, tool, args, choice, session_id="s-1"):
    """Run a tool call while a simulated user answers every pending approval."""
    prompts = []

    async def answer():
        while True:
            pending = await service.list_pending("user-1")
            for item in pending:
                prompts.append(item)
                await service.decide(item["pending_id"], "user-1", choice)
            await asyncio.sleep(0.01)

    with service.context(session_id=session_id, project_id="p-1"):
        answerer = asyncio.create_task(answer())
        try:
            result = await ToolDispatcherService.dispatch(tool, json.dumps(args), driver, user_id="user-1")
        finally:
            answerer.cancel()
            await asyncio.gather(answerer, return_exceptions=True)
    return result, prompts


@pytest.fixture
def dirs(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "other"
    workspace.mkdir()
    outside.mkdir()
    (outside / "notes.txt").write_text("outside data")
    return workspace, outside


def test_read_outside_workspace_runs_only_after_approval(dirs):
    workspace, outside = dirs
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)

    result, prompts = asyncio.run(_dispatch_with_decision(
        service, driver, "read_workspace_file", {"filepath": str(outside / "notes.txt")}, "once",
    ))

    assert result["content"] == "outside data"
    assert result["outside_workspace"] is True
    assert len(prompts) == 1
    assert prompts[0]["kind"] == "action"
    assert str(outside / "notes.txt") in prompts[0]["command"]


def test_denied_outside_write_does_not_touch_disk(dirs):
    workspace, outside = dirs
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)
    target = outside / "new.txt"

    result, prompts = asyncio.run(_dispatch_with_decision(
        service, driver, "write_workspace_file", {"filepath": str(target), "content": "x"}, "deny",
    ))

    assert result["error_code"] == "ACTION_NOT_APPROVED"
    assert not target.exists()
    # The absolute path must never be silently re-rooted inside the workspace.
    assert not (workspace / str(target).lstrip("/")).exists()
    assert "Content preview" in prompts[0]["command"]


def test_approved_outside_write_lands_at_the_exact_path(dirs):
    workspace, outside = dirs
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)
    target = outside / "nested" / "out.txt"

    result, _ = asyncio.run(_dispatch_with_decision(
        service, driver, "write_workspace_file", {"filepath": str(target), "content": "hello"}, "once",
    ))

    assert result["success"] is True
    assert target.read_text() == "hello"


def test_relative_traversal_is_treated_as_outside_workspace(dirs):
    workspace, outside = dirs
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)

    result, prompts = asyncio.run(_dispatch_with_decision(
        service, driver, "read_workspace_file", {"filepath": "../other/notes.txt"}, "deny",
    ))

    assert result["error_code"] == "ACTION_NOT_APPROVED"
    assert len(prompts) == 1


def test_inside_workspace_file_access_needs_no_approval(dirs):
    workspace, _ = dirs
    (workspace / "a.txt").write_text("inside")
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)

    result, prompts = asyncio.run(_dispatch_with_decision(
        service, driver, "read_workspace_file", {"filepath": "a.txt"}, "deny",
    ))

    assert result["content"] == "inside"
    assert prompts == []


def test_sensitive_write_inside_workspace_requires_approval(dirs):
    workspace, _ = dirs
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)

    result, prompts = asyncio.run(_dispatch_with_decision(
        service, driver, "write_workspace_file", {"filepath": ".env", "content": "K=V"}, "deny",
    ))

    assert result["error_code"] == "ACTION_NOT_APPROVED"
    assert not (workspace / ".env").exists()
    assert prompts[0]["action"] == "write_sensitive_file"


def test_session_grant_for_outside_reads_covers_the_same_directory(dirs):
    workspace, outside = dirs
    (outside / "second.txt").write_text("two")
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)

    async def run():
        _, first = await _dispatch_with_decision(
            service, driver, "read_workspace_file", {"filepath": str(outside / "notes.txt")}, "session",
        )
        result, second = await _dispatch_with_decision(
            service, driver, "read_workspace_file", {"filepath": str(outside / "second.txt")}, "deny",
        )
        return first, second, result

    first, second, result = asyncio.run(run())
    assert len(first) == 1
    assert second == []
    assert result["content"] == "two"


def test_action_approvals_reject_persistent_scopes(dirs):
    workspace, outside = dirs
    service = CommandApprovalService(SQLiteDB())

    async def run():
        with service.context(session_id="s-1"):
            task = asyncio.create_task(service.require_action_approval(
                "write_outside_workspace", "Write /x", {"user_id": "user-1"},
            ))
            await asyncio.sleep(0.01)
            pending = (await service.list_pending("user-1"))[0]
            with pytest.raises(ValueError):
                await service.decide(pending["pending_id"], "user-1", "always")
            with pytest.raises(ValueError):
                await service.decide(pending["pending_id"], "user-1", "project_all")
            await service.decide(pending["pending_id"], "user-1", "deny")
            with pytest.raises(PermissionError):
                await task

    asyncio.run(run())


def test_git_commit_requires_one_approval_showing_the_exact_commit(dirs):
    workspace, _ = dirs
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=workspace, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=workspace, check=True)
    (workspace / "f.txt").write_text("1")
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)

    result, prompts = asyncio.run(_dispatch_with_decision(
        service, driver, "git_commit", {"message": "feat: add f", "paths": ["f.txt"]}, "once",
    ))

    assert len(prompts) == 1
    assert prompts[0]["action"] == "git_commit"
    assert "Message: feat: add f" in prompts[0]["command"]
    assert "Stage only: f.txt" in prompts[0]["command"]
    log = subprocess.run(["git", "log", "--oneline"], cwd=workspace, capture_output=True, text=True).stdout
    assert "feat: add f" in log


def test_gated_action_without_approval_channel_fails_closed(dirs):
    workspace, outside = dirs
    driver = WorkspaceLocalDriver(str(workspace))

    result = asyncio.run(ToolDispatcherService.dispatch(
        "write_workspace_file", json.dumps({"filepath": str(outside / "x.txt"), "content": "x"}), driver,
    ))

    assert result["error_code"] == "ACTION_NOT_APPROVED"
    assert not (outside / "x.txt").exists()


class _FakePage:
    def __init__(self, url):
        self.url = url


@pytest.mark.parametrize("url,expected", [
    ("http://127.0.0.1:5173/", None),
    ("http://localhost:3000/app", None),
    ("http://app.localhost/", None),
    ("about:blank", None),
    ("https://shop.example.com/cart", "https://shop.example.com"),
])
def test_external_origin_classification(url, expected):
    from app.tools.tool_action_policy import external_origin
    assert external_origin(url) == expected


def test_external_site_click_requires_approval_and_local_click_does_not(dirs, monkeypatch):
    from app.tools import browser_vision_service as browser_module

    workspace, _ = dirs
    service = CommandApprovalService(SQLiteDB())
    driver = _driver(workspace, service)
    executed = []

    async def fake_execute(name, args, user_id):
        executed.append((name, args))
        return {"success": True}

    monkeypatch.setattr(browser_module.browser_vision_service, "execute", fake_execute)
    sessions = browser_module.browser_vision_service._sessions

    async def run():
        sessions["user-1"] = {"page": _FakePage("https://shop.example.com/checkout")}
        denied, prompts = await _dispatch_with_decision(
            service, driver, "browser_click", {"selector": "#buy"}, "deny",
        )
        sessions["user-1"] = {"page": _FakePage("http://127.0.0.1:8080/")}
        local, local_prompts = await _dispatch_with_decision(
            service, driver, "browser_click", {"selector": "#buy"}, "deny",
        )
        return denied, prompts, local, local_prompts

    try:
        denied, prompts, local, local_prompts = asyncio.run(run())
    finally:
        sessions.pop("user-1", None)

    assert denied["error_code"] == "ACTION_NOT_APPROVED"
    assert "https://shop.example.com/checkout" in prompts[0]["command"]
    assert "click #buy" in prompts[0]["command"]
    assert local == {"success": True}
    assert local_prompts == []
    assert executed == [("browser_click", {"selector": "#buy"})]
