"""Regression tests for the SSH workspace driver: '~' resolution, single-round-trip listing,
password kwarg compatibility and sudo password via stdin."""
import asyncio
import os
import shlex
import subprocess

import pytest

from app.services.ssh import ssh_connection_pool as pool_mod
from app.services.workspace import workspace_ssh_driver as drv_mod


class FakeConn:
    """Runs 'remote' commands in a local bash with a fake HOME."""

    host = "test-host"
    port = 22
    username = "dm"

    def __init__(self, home: str):
        self.home = home
        self.calls = []

    async def is_active(self):
        return True

    async def connect(self):
        return True

    async def close(self):
        pass

    async def execute(self, command, cwd=None, timeout=30.0, password=None, env_prefix="", stdin_data=None):
        self.calls.append({"command": command, "cwd": cwd, "password": password})
        full = f"{env_prefix}cd {shlex.quote(cwd)} && {command}" if cwd else f"{env_prefix}{command}"
        r = subprocess.run(["bash", "-c", full], capture_output=True, text=True,
                           env={"HOME": self.home, "PATH": os.environ["PATH"]})
        return {"exit_code": r.returncode, "stdout": r.stdout, "stderr": r.stderr}


@pytest.fixture
def remote_home(tmp_path):
    proj = tmp_path / "proj"
    (proj / "sub dir").mkdir(parents=True)
    (proj / "it's.txt").write_text("x")
    (proj / "a.py").write_text("print(1)")
    os.symlink(proj / "sub dir", proj / "link")
    return str(tmp_path)


def test_tilde_root_is_resolved_and_listed(remote_home):
    conn = FakeConn(remote_home)
    driver = drv_mod.WorkspaceSSHDriver(conn, root_path="~")

    async def run():
        root = await driver.list_dir("~")
        assert driver.root == remote_home
        assert [e["name"] for e in root] == ["proj"]
        entries = {e["name"]: e["is_dir"] for e in await driver.list_dir("proj")}
        assert entries == {"link": True, "sub dir": True, "a.py": False, "it's.txt": False}

    asyncio.run(run())


def test_missing_dir_raises(remote_home):
    driver = drv_mod.WorkspaceSSHDriver(FakeConn(remote_home), root_path="~")
    with pytest.raises(FileNotFoundError):
        asyncio.run(driver.list_dir("missing"))


def test_execute_command_accepts_password_and_env(remote_home):
    conn = FakeConn(remote_home)
    driver = drv_mod.WorkspaceSSHDriver(conn, root_path="~")

    async def run():
        r = await driver.execute_command("pwd", cwd="proj", password="pw")
        assert r["stdout"].strip() == f"{remote_home}/proj"
        assert conn.calls[-1]["password"] == "pw"
        r = await driver.execute_command("echo $FOO", env={"FOO": "a b"})
        assert r["stdout"].strip() == "a b"

    asyncio.run(run())


def test_sudo_password_goes_through_stdin_not_argv():
    class Ch:
        def shutdown_write(self):
            pass

        def recv_exit_status(self):
            return 0

    class Stream:
        def __init__(self, data=b""):
            self.data, self.channel, self.written = data, Ch(), ""

        def read(self):
            return self.data

        def write(self, x):
            self.written += x

        def flush(self):
            pass

    class Client:
        def __init__(self):
            self.cmd, self.stdin = None, Stream()

        def exec_command(self, cmd, timeout=None):
            self.cmd = cmd
            return self.stdin, Stream(b"out"), Stream()

    conn = pool_mod.SSHConnection("w", "h", 22, "u")
    conn.client = Client()

    async def active():
        return True

    conn.is_active = active
    res = asyncio.run(conn.execute("sudo ufw status", cwd="/srv/my app", password="p'w"))
    assert conn.client.cmd == "cd '/srv/my app' && sudo -S -p '' ufw status"
    assert conn.client.stdin.written == "p'w\n"
    assert "p'w" not in conn.client.cmd
    assert res["exit_code"] == 0


def test_connect_without_credentials_reports_reason():
    conn = pool_mod.SSHConnection("w", "h", 22, "u")
    assert asyncio.run(conn.connect()) is False
    assert "No SSH password or private key" in conn.last_error


def test_connect_without_host_reports_reason():
    conn = pool_mod.SSHConnection("w", "", 22, "u", password="x")
    assert asyncio.run(conn.connect()) is False
    assert conn.last_error == "SSH host is not configured for this workspace"


def test_connect_refused_reports_host_and_port():
    conn = pool_mod.SSHConnection("w", "127.0.0.1", 1, "u", password="x")
    assert asyncio.run(conn.connect(timeout=2)) is False
    assert conn.last_error.startswith("Cannot connect to 127.0.0.1:1")
