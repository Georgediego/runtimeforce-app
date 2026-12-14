"""Editing existing workspaces: PATCH /api/v1/workspaces/{id}."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.http import workspace_http_router as router_mod
from app.core.security.jwt_auth_service import require_authenticated_user

PRIVATE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nnew\n-----END OPENSSH PRIVATE KEY-----"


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
        self.host, self.port = kwargs["host"], kwargs["port"]
        FakeProbe.instances.append(self)

    async def connect(self, timeout=10.0):
        if not FakeProbe.result:
            self.last_error = "SSH authentication failed"
        return FakeProbe.result

    async def close(self):
        pass


class Repo:
    def __init__(self, rows):
        self.rows = {r["id"]: dict(r) for r in rows}

    def get_workspace_by_id(self, wid, user_id):
        row = self.rows.get(wid)
        return dict(row) if row else None

    def get_all_workspaces(self, user_id, project_id):
        return [dict(r) for r in self.rows.values() if r.get("project_id") == project_id]

    def update_workspace(self, wid, user_id, **fields):
        self.rows[wid].update(fields)
        return True

    def is_ssh_key_referenced(self, key_id, user_id):
        return any(r.get("key_id") == key_id for r in self.rows.values())


class KeysRepo:
    def __init__(self):
        self.keys = {"k-old": {"private_key_enc": "enc(oldkey)", "passphrase_enc": None}}
        self.deleted = []

    def get_ssh_key(self, kid, user_id):
        return self.keys.get(kid)

    def save_ssh_key(self, kid, name, pk_enc, pp_enc, user_id):
        self.keys[kid] = {"private_key_enc": pk_enc, "passphrase_enc": pp_enc}

    def delete_ssh_key(self, kid, user_id):
        self.deleted.append(kid)
        self.keys.pop(kid, None)


class Manager:
    def __init__(self):
        self.invalidated = []

    def invalidate_driver(self, wid):
        self.invalidated.append(wid)


class Pool:
    def __init__(self):
        self.closed = []

    async def close(self, wid):
        self.closed.append(wid)


class ProjectRepo:
    def list_projects(self, user_id):
        return [{"id": "p1"}]


class Container:
    def __init__(self, rows):
        self.workspace_repo, self.ssh_keys_repo = Repo(rows), KeysRepo()
        self.workspace_manager_service, self.ssh_pool, self.project_repo = Manager(), Pool(), ProjectRepo()


SSH_ROW = {"id": "w1", "project_id": "p1", "type": "ssh", "name": "VPS", "host": "1.2.3.4", "port": 22,
           "username": "root", "path": "~", "auth_type": "password", "password_enc": "enc(oldpw)", "key_id": None}
LOCAL_ROW = {"id": "w2", "project_id": "p1", "type": "local", "name": "Local", "path": "/home/dm/a",
             "host": None, "username": None}


@pytest.fixture
def make(monkeypatch):
    def _make(rows=(SSH_ROW, LOCAL_ROW), ssh_allowed=True, max_hosts=5):
        fake = Container(rows)
        FakeProbe.result, FakeProbe.instances = True, []
        monkeypatch.setattr(router_mod, "container", fake)
        monkeypatch.setattr(router_mod, "SSHConnection", FakeProbe)
        monkeypatch.setattr(router_mod, "AESCryptoService", FakeCrypto)

        async def entitlements(_request):
            return {"valid": True, "features": {"ssh": ssh_allowed}, "limits": {"max_ssh_hosts": max_hosts}}

        monkeypatch.setattr(router_mod, "_verified_entitlements", entitlements)
        app = FastAPI()
        app.include_router(router_mod.router)
        app.dependency_overrides[require_authenticated_user] = lambda: "u1"
        return TestClient(app), fake
    return _make


def test_rename_local_without_probe(make):
    client, fake = make()
    res = client.patch("/api/v1/workspaces/w2", json={"name": "Renamed", "path": "/home/dm/b"})
    assert res.status_code == 200 and res.json()["status"] == "updated"
    assert fake.workspace_repo.rows["w2"]["path"] == "/home/dm/b"
    assert FakeProbe.instances == [] and fake.workspace_manager_service.invalidated == ["w2"]


def test_ssh_rename_only_keeps_credentials_and_skips_probe(make):
    client, fake = make()
    res = client.patch("/api/v1/workspaces/w1", json={"name": "Prod", "host": "1.2.3.4", "port": 22,
                                                     "username": "root", "auth_type": "password", "password": ""})
    assert res.status_code == 200
    row = fake.workspace_repo.rows["w1"]
    assert row["name"] == "Prod" and row["password_enc"] == "enc(oldpw)"
    assert FakeProbe.instances == []


def test_ssh_host_change_reuses_stored_password_and_probes(make):
    client, fake = make()
    res = client.patch("/api/v1/workspaces/w1", json={"host": "5.6.7.8"})
    assert res.status_code == 200
    assert FakeProbe.instances[0].kwargs["password"] == "oldpw"
    assert fake.workspace_repo.rows["w1"]["host"] == "5.6.7.8"
    assert fake.ssh_pool.closed == ["w1"]


def test_new_password_is_encrypted(make):
    client, fake = make()
    assert client.patch("/api/v1/workspaces/w1", json={"password": "newpw"}).status_code == 200
    assert fake.workspace_repo.rows["w1"]["password_enc"] == "enc(newpw)"


def test_switch_to_key_stores_key_and_clears_password(make):
    client, fake = make()
    res = client.patch("/api/v1/workspaces/w1", json={"auth_type": "key", "private_key": PRIVATE_KEY})
    assert res.status_code == 200
    row = fake.workspace_repo.rows["w1"]
    assert row["password_enc"] is None and row["key_id"] in fake.ssh_keys_repo.keys
    body = res.json()["workspace"]
    assert "password_enc" not in body and body["has_key"] is True and body["has_password"] is False


def test_replaced_key_is_deleted_when_unreferenced(make):
    row = dict(SSH_ROW, auth_type="key", password_enc=None, key_id="k-old")
    client, fake = make(rows=(row,))
    assert client.patch("/api/v1/workspaces/w1", json={"private_key": PRIVATE_KEY}).status_code == 200
    assert fake.ssh_keys_repo.deleted == ["k-old"]


def test_failed_probe_does_not_save(make):
    client, fake = make()
    FakeProbe.result = False
    res = client.patch("/api/v1/workspaces/w1", json={"password": "bad"})
    assert res.status_code == 400 and "authentication failed" in res.json()["detail"]
    assert fake.workspace_repo.rows["w1"]["password_enc"] == "enc(oldpw)"


def test_host_limit_excludes_edited_workspace(make):
    client, _ = make(max_hosts=1)
    assert client.patch("/api/v1/workspaces/w1", json={"host": "9.9.9.9"}).status_code == 200


def test_unknown_and_empty_name(make):
    client, _ = make()
    assert client.patch("/api/v1/workspaces/nope", json={"name": "x"}).status_code == 404
    assert client.patch("/api/v1/workspaces/w2", json={"name": "  "}).status_code == 400


def test_list_hides_ciphertext(make):
    client, fake = make()
    fake.workspace_repo.get_all_workspaces = lambda user_id, project_id: [dict(SSH_ROW)]
    router_mod.container.project_repo.get_active_project = lambda uid: {"id": "p1"}
    ws = client.get("/api/v1/workspaces?project_id=p1").json()["workspaces"][0]
    assert "password_enc" not in ws and ws["has_password"] is True
