"""Regression: IDE 'Test' button calls POST /api/v1/workspaces/{id}/test, which used to return 404 Not Found."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.http import workspace_http_router as router_mod
from app.core.security.jwt_auth_service import require_authenticated_user


class FakeDriver:
    def __init__(self, healthy=True, entries=2, error=None):
        self.root = "/home/dm/proj"
        self._healthy, self._entries, self._error = healthy, entries, error

    async def is_healthy(self):
        return self._healthy

    async def list_dir(self, path):
        if self._error:
            raise self._error
        return [{"name": f"f{i}", "path": f"{path}/f{i}", "is_dir": False} for i in range(self._entries)]


class FakeRepo:
    def __init__(self, ws):
        self.ws = ws

    def get_workspace_by_id(self, wid, user_id):
        return self.ws if self.ws and self.ws["id"] == wid else None


class FakeManager:
    def __init__(self, driver):
        self.driver, self.invalidated = driver, []

    def invalidate_driver(self, wid):
        self.invalidated.append(wid)

    async def get_driver_by_workspace_id(self, wid, user_id):
        return self.driver


class FakeContainer:
    def __init__(self, ws, driver):
        self.workspace_repo = FakeRepo(ws)
        self.workspace_manager_service = FakeManager(driver)


def _client(monkeypatch, ws, driver, ssh_allowed=True):
    fake = FakeContainer(ws, driver)
    monkeypatch.setattr(router_mod, "container", fake)

    async def entitlements(_request):
        return {"valid": True, "features": {"ssh": ssh_allowed}}

    monkeypatch.setattr(router_mod, "_verified_entitlements", entitlements)
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[require_authenticated_user] = lambda: "u1"
    return TestClient(app), fake


def test_route_exists_and_succeeds(monkeypatch):
    client, fake = _client(monkeypatch, {"id": "w1", "type": "local", "path": "~"}, FakeDriver())
    res = client.post("/api/v1/workspaces/w1/test")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "success" and body["entries"] == 2
    assert fake.workspace_manager_service.invalidated == ["w1"]


def test_unknown_workspace_is_explicit_404(monkeypatch):
    client, _ = _client(monkeypatch, None, FakeDriver())
    res = client.post("/api/v1/workspaces/missing/test")
    assert res.status_code == 404 and res.json()["detail"] == "Workspace not found"


def test_driver_error_is_reported_not_raised(monkeypatch):
    ws = {"id": "w1", "type": "ssh", "host": "h", "username": "dm"}
    client, _ = _client(monkeypatch, ws, FakeDriver(error=FileNotFoundError("Directory ~ missing")))
    body = client.post("/api/v1/workspaces/w1/test").json()
    assert body == {"status": "error", "message": "Directory ~ missing"}


def test_ssh_blocked_by_plan(monkeypatch):
    ws = {"id": "w1", "type": "ssh", "host": "h", "username": "dm"}
    client, _ = _client(monkeypatch, ws, FakeDriver(), ssh_allowed=False)
    assert client.post("/api/v1/workspaces/w1/test").status_code == 403


def test_local_missing_dir_reports_path(monkeypatch):
    client, _ = _client(monkeypatch, {"id": "w1", "type": "local", "path": "/nope"}, FakeDriver(healthy=False))
    body = client.post("/api/v1/workspaces/w1/test").json()
    assert body["status"] == "error" and "/home/dm/proj" in body["message"]


def test_ssh_concrete_reason_is_reported(monkeypatch):
    class SSHDriver(FakeDriver):
        async def ensure_ready(self):
            raise ConnectionError("SSH authentication failed for dm@h:22 (Authentication failed.)")

    ws = {"id": "w1", "type": "ssh", "host": "h", "username": "dm"}
    client, _ = _client(monkeypatch, ws, SSHDriver())
    body = client.post("/api/v1/workspaces/w1/test").json()
    assert body == {"status": "error", "message": "SSH authentication failed for dm@h:22 (Authentication failed.)"}
