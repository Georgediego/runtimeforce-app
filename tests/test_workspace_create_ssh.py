"""Regression: SSH workspaces created from the UI were saved without credentials
(plaintext 'password'/'private_key' were dropped; repository only stores password_enc/key_id)."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.http import workspace_http_router as router_mod
from app.core.security.jwt_auth_service import require_authenticated_user

PRIVATE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"


class FakeCrypto:
    @classmethod
    def encrypt(cls, plaintext):
        return f"enc({plaintext})"

    @classmethod
    def decrypt(cls, encoded):
        return encoded[4:-1]


class FakeProbe:
    result = True
    instances = []

    def __init__(self, **kwargs):
        self.kwargs, self.last_error = kwargs, None
        FakeProbe.instances.append(self)
        self.host, self.port = kwargs["host"], kwargs["port"]

    async def connect(self, timeout=10.0):
        if not FakeProbe.result:
            self.last_error = "SSH authentication failed for root@h:22 (Authentication failed.)"
        return FakeProbe.result

    async def close(self):
        pass


class Repo:
    def __init__(self):
        self.created = None

    def create_workspace(self, wid, user_id, **kwargs):
        self.created = kwargs
        return True

    def get_all_workspaces(self, user_id, project_id):
        return []


class KeysRepo:
    def __init__(self):
        self.saved = []

    def save_ssh_key(self, kid, name, pk_enc, pp_enc, user_id):
        self.saved.append((kid, pk_enc, pp_enc))

    def get_ssh_key(self, kid, user_id):
        return None


class ProjectRepo:
    def get_project(self, pid, user_id):
        return {"id": pid}

    def get_active_project(self, user_id):
        return {"id": "p1"}

    def list_projects(self, user_id):
        return []


class Container:
    def __init__(self):
        self.workspace_repo, self.ssh_keys_repo, self.project_repo = Repo(), KeysRepo(), ProjectRepo()


@pytest.fixture
def setup(monkeypatch):
    fake = Container()
    FakeProbe.result, FakeProbe.instances = True, []
    monkeypatch.setattr(router_mod, "container", fake)
    monkeypatch.setattr(router_mod, "SSHConnection", FakeProbe)
    monkeypatch.setattr(router_mod, "AESCryptoService", FakeCrypto)

    async def entitlements(_request):
        return {"valid": True, "features": {"ssh": True}, "limits": {"max_ssh_hosts": 5}}

    monkeypatch.setattr(router_mod, "_verified_entitlements", entitlements)
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[require_authenticated_user] = lambda: "u1"
    return TestClient(app), fake


def _payload(**over):
    base = {"name": "VPS", "type": "ssh", "host": "h", "port": 22, "username": "root",
            "auth_type": "password", "password": "secret", "private_key": "", "passphrase": "",
            "path": "~", "project_id": "p1", "activate": True}
    base.update(over)
    return base


def test_password_is_encrypted_and_plaintext_dropped(setup):
    client, fake = setup
    assert client.post("/api/v1/workspaces", json=_payload()).status_code == 200
    saved = fake.workspace_repo.created
    assert saved["password_enc"] == "enc(secret)" and saved["key_id"] is None
    assert "password" not in saved and "private_key" not in saved and "passphrase" not in saved
    assert saved["is_active"] is True and "activate" not in saved


def test_private_key_is_stored_and_referenced(setup):
    client, fake = setup
    res = client.post("/api/v1/workspaces", json=_payload(auth_type="key", password="", private_key=PRIVATE_KEY, passphrase="pp"))
    assert res.status_code == 200
    kid, pk_enc, pp_enc = fake.ssh_keys_repo.saved[0]
    assert fake.workspace_repo.created["key_id"] == kid
    assert pk_enc == f"enc({PRIVATE_KEY})" and pp_enc == "enc(pp)"
    assert FakeProbe.instances[0].kwargs["private_key"] == PRIVATE_KEY


def test_failed_connection_is_not_saved(setup):
    client, fake = setup
    FakeProbe.result = False
    res = client.post("/api/v1/workspaces", json=_payload())
    assert res.status_code == 400 and "authentication failed" in res.json()["detail"]
    assert fake.workspace_repo.created is None


def test_public_key_instead_of_private_is_rejected(setup):
    client, fake = setup
    res = client.post("/api/v1/workspaces", json=_payload(auth_type="key", password="", private_key="ssh-rsa AAAA user"))
    assert res.status_code == 400 and "PRIVATE key" in res.json()["detail"]
    assert fake.workspace_repo.created is None


def test_missing_password_is_rejected(setup):
    client, _ = setup
    assert client.post("/api/v1/workspaces", json=_payload(password="")).status_code == 400
