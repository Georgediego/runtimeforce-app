"""Several workspaces (local + SSH) connected to one project at the same time."""
import asyncio

import pytest
from fastapi import HTTPException

from app.services.workspace import workspace_group as group_mod
from app.services.workspace.workspace_group import (
    WorkspaceGroup, WorkspaceResolutionError, describe_workspaces, resolve_tool_driver,
)
from app.services.workspace.workspace_manager_service import WorkspaceManagerService
from app.tools.tool_dispatcher_service import ToolDispatcherService
from app.api.http import workspace_http_router as router_mod

LOCAL = {"id": "ws-local-0001", "name": "Laptop", "type": "local", "path": "/home/dm/proj", "project_id": "p1", "is_active": 1}
SSH = {"id": "ws-ssh-0002", "name": "VPS", "type": "ssh", "host": "149.33.7.188", "port": 22,
       "username": "root", "path": "/home", "project_id": "p1", "is_active": 0}
OTHER = {"id": "ws-other-0003", "name": "Other", "type": "local", "path": "/tmp", "project_id": "p2", "is_active": 1}


class FakeDriver:
    def __init__(self, ws):
        self.workspace_info = ws
        self.root = ws.get("path")
        self.calls = []

    async def read_file(self, path):
        self.calls.append(("read", path))
        return f"{self.workspace_info['name']}:{path}"

    async def write_file(self, path, content):
        self.calls.append(("write", path))

    async def execute_command(self, command, cwd=None, timeout=30.0, password=None, env=None):
        self.calls.append(("exec", command, cwd))
        return {"exit_code": 0, "stdout": self.workspace_info["name"], "stderr": ""}

    async def list_dir(self, path):
        return []

    async def is_healthy(self):
        return True

    async def close(self):
        self.calls.append(("close",))


def _group():
    local, ssh = FakeDriver(LOCAL), FakeDriver(SSH)
    return WorkspaceGroup([(LOCAL, local), (SSH, ssh)], primary_id=LOCAL["id"]), local, ssh


# ---------- WorkspaceGroup ----------

def test_group_delegates_to_primary_and_resolves_members():
    group, local, ssh = _group()
    assert group.root == "/home/dm/proj"
    assert asyncio.run(group.read_file("a.txt")) == "Laptop:a.txt"
    assert group.resolve("VPS") is ssh
    assert group.resolve("vps") is ssh
    assert group.resolve("ws-ssh-0002") is ssh
    assert group.resolve("149.33.7.188") is ssh
    assert group.resolve(None) is local


def test_unknown_workspace_lists_connected_ones():
    group, _, _ = _group()
    with pytest.raises(WorkspaceResolutionError) as exc:
        group.resolve("prod")
    assert "'Laptop'" in str(exc.value) and "'VPS'" in str(exc.value)


def test_resolve_tool_driver_pops_routing_argument():
    group, _, ssh = _group()
    args = {"command": "uptime", "workspace": "VPS"}
    assert resolve_tool_driver(group, args) is ssh
    assert args == {"command": "uptime"}


def test_single_driver_rejects_foreign_workspace():
    single = FakeDriver(SSH)
    assert resolve_tool_driver(single, {"workspace": "VPS"}) is single
    with pytest.raises(WorkspaceResolutionError):
        resolve_tool_driver(single, {"workspace": "Laptop"})


def test_prompt_describes_ssh_target_and_forbids_asking_for_credentials():
    group, _, _ = _group()
    text = describe_workspaces(group)
    assert "target=root@149.33.7.188" in text and "type=SSH" in text
    assert "name='Laptop'" in text and "[PRIMARY]" in text
    assert "never ask the user for host, login, password or keys" in text
    assert "never invent command output" in text and "NEW non-interactive shell" in text
    assert "`workspace` argument" in text
    single_text = describe_workspaces(FakeDriver(SSH))
    assert "target=root@149.33.7.188" in single_text and "`workspace` argument" not in single_text


# ---------- tool dispatcher ----------

def test_dispatcher_runs_command_on_selected_workspace(monkeypatch):
    group, local, ssh = _group()

    async def no_policy(*args, **kwargs):
        return None

    monkeypatch.setattr("app.tools.tool_dispatcher_service.ToolActionPolicy.handle", no_policy)
    res = asyncio.run(ToolDispatcherService.dispatch(
        "execute_command", '{"command": "uptime", "workspace": "VPS"}', group))
    assert res["stdout"] == "VPS" and ssh.calls and not local.calls

    res = asyncio.run(ToolDispatcherService.dispatch("execute_command", '{"command": "ls"}', group))
    assert res["stdout"] == "Laptop"

    res = asyncio.run(ToolDispatcherService.dispatch(
        "execute_command", '{"command": "ls", "workspace": "nope"}', group))
    assert "not connected" in res["error"]


# ---------- manager ----------

class Repo:
    def __init__(self, rows):
        self.rows = rows

    def get_workspace_by_project_id(self, project_id, user_id):
        rows = sorted((r for r in self.rows if r["project_id"] == project_id), key=lambda r: -r["is_active"])
        return dict(rows[0]) if rows else None

    def get_all_workspaces(self, user_id, project_id):
        return [dict(r) for r in self.rows if r["project_id"] == project_id]

    def get_workspace_by_id(self, wid, user_id):
        return next((dict(r) for r in self.rows if r["id"] == wid), None)


class Factory:
    def create_driver(self, ws, user_id):
        return FakeDriver(ws)


def _manager(rows):
    return WorkspaceManagerService(Repo(rows), Factory())


def test_manager_returns_group_with_primary_first():
    driver = asyncio.run(_manager([LOCAL, SSH, OTHER]).get_driver_for_project("u1", "p1"))
    assert isinstance(driver, WorkspaceGroup)
    assert [ws["id"] for ws, _ in driver.members] == [LOCAL["id"], SSH["id"]]
    assert driver.primary_id == LOCAL["id"]


def test_manager_single_workspace_keeps_plain_driver_with_info():
    driver = asyncio.run(_manager([SSH]).get_driver_for_project("u1", "p1"))
    assert not isinstance(driver, WorkspaceGroup) and driver.workspace_info["id"] == SSH["id"]


def test_manager_drops_secondary_ssh_without_plan():
    driver = asyncio.run(_manager([LOCAL, SSH]).get_driver_for_project("u1", "p1", allow_ssh=False))
    assert not isinstance(driver, WorkspaceGroup) and driver.workspace_info["id"] == LOCAL["id"]


def test_manager_rejects_workspace_from_other_project():
    manager = _manager([LOCAL, SSH, OTHER])
    assert asyncio.run(manager.get_project_workspace_driver("u1", "p1", OTHER["id"])) is None
    assert asyncio.run(manager.get_project_workspace_driver("u1", "p1", SSH["id"])).workspace_info["id"] == SSH["id"]


# ---------- HTTP driver resolution ----------

class Container:
    def __init__(self, rows):
        self.workspace_repo = Repo(rows)
        self.workspace_manager_service = _manager(rows)


def test_http_uses_primary_by_default_and_specific_workspace_on_request(monkeypatch):
    monkeypatch.setattr(router_mod, "container", Container([LOCAL, SSH, OTHER]))

    async def allowed(*args, **kwargs):
        return {"valid": True, "features": {"ssh": True}}

    async def no_check(*args, **kwargs):
        return None

    monkeypatch.setattr(router_mod, "_verified_entitlements", allowed)
    monkeypatch.setattr(router_mod, "_ensure_ssh_workspace_allowed", no_check)

    default = asyncio.run(router_mod._resolve_request_driver("u1", "p1", None))
    assert default.workspace_info["id"] == LOCAL["id"]
    specific = asyncio.run(router_mod._resolve_request_driver("u1", "p1", None, SSH["id"]))
    assert specific.workspace_info["id"] == SSH["id"]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(router_mod._resolve_request_driver("u1", "p1", None, OTHER["id"]))
    assert exc.value.status_code == 404


def test_http_specific_ssh_workspace_requires_plan(monkeypatch):
    monkeypatch.setattr(router_mod, "container", Container([LOCAL, SSH]))

    async def denied(*args, **kwargs):
        return {"valid": True, "features": {"ssh": False}}

    monkeypatch.setattr(router_mod, "_verified_entitlements", denied)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(router_mod._resolve_request_driver("u1", "p1", None, SSH["id"]))
    assert exc.value.status_code == 403


def test_identity_reports_where_terminal_commands_run(monkeypatch):
    monkeypatch.setattr(router_mod, "container", Container([SSH, LOCAL]))

    async def allowed(*args, **kwargs):
        return {"valid": True, "features": {"ssh": True}}

    async def no_check(*args, **kwargs):
        return None

    monkeypatch.setattr(router_mod, "_verified_entitlements", allowed)
    monkeypatch.setattr(router_mod, "_ensure_ssh_workspace_allowed", no_check)
    monkeypatch.setattr(router_mod, "_get_active_project_id", lambda user_id: "p1")

    ident = asyncio.run(router_mod.get_workspace_identity(request=None, project_id="p1", workspace_id=SSH["id"], user_id="u1"))
    assert ident["connected"] and ident["type"] == "ssh"
    assert (ident["username"], ident["hostname"], ident["root"]) == ("root", "149.33.7.188", "/home")

    # Without workspace_id the terminal targets the primary (active) workspace: LOCAL here.
    primary = asyncio.run(router_mod.get_workspace_identity(request=None, project_id="p1", workspace_id=None, user_id="u1"))
    assert primary["type"] == "local" and primary["root"] == "/home/dm/proj" and primary["hostname"]
