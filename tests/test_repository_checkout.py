"""Checkout of a linked GitHub repository into workspace folders (real git, local 'remote')."""
import asyncio
import os
import shlex
import subprocess

import pytest

from app.api.http import git_http_router as git_router
from app.services.git import repository_checkout
from app.services.git.repository_checkout import checkout_repository, github_https_url
from app.services.workspace.workspace_group import WorkspaceGroup

URL = "https://github.com/Georgediego/FreelanceBot.git"


def _git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """A bare repository standing in for github.com/Georgediego/FreelanceBot."""
    work = tmp_path / "seed"
    work.mkdir()
    _git("init", "-q", "-b", "main", cwd=work)
    (work / "bot.py").write_text("print('bot')\n")
    _git("add", ".", cwd=work)
    _git("commit", "-q", "-m", "init", cwd=work)
    bare = tmp_path / "FreelanceBot.git"
    _git("clone", "-q", "--bare", str(work), str(bare))
    redirect = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{bare}.insteadOf",
        "GIT_CONFIG_VALUE_0": URL,
    }

    async def fake_github_git(driver, args, cwd=None, run_as=None, user_id="u"):
        command = "git " + args
        r = subprocess.run(["bash", "-c", command], cwd=cwd or str(tmp_path), capture_output=True, text=True,
                           env={**os.environ, **redirect})
        return {"exit_code": r.returncode, "stdout": r.stdout, "stderr": r.stderr}

    monkeypatch.setattr(repository_checkout, "run_github_git", fake_github_git)
    return bare


class LocalShellDriver:
    def __init__(self, root):
        self.root = str(root)
        self.workspace_info = {"id": "local", "type": "local", "path": str(root)}
        self.commands = []

    async def execute_command(self, command, cwd=None, timeout=30.0, **kwargs):
        self.commands.append(command)
        r = subprocess.run(["bash", "-c", command], cwd=cwd or self.root, capture_output=True, text=True)
        return {"exit_code": r.returncode, "stdout": r.stdout, "stderr": r.stderr}


def test_missing_folder_is_cloned(tmp_path, remote):
    target = tmp_path / "FLHunterBot"
    result = asyncio.run(checkout_repository(LocalShellDriver(tmp_path), URL, str(target)))
    assert result["status"] == "cloned" and (target / "bot.py").exists()


def test_non_empty_folder_keeps_files_and_checks_out_default_branch(tmp_path, remote):
    target = tmp_path / "FLHunterBot"
    target.mkdir()
    (target / "Telegram").write_text("local notes\n")
    result = asyncio.run(checkout_repository(LocalShellDriver(tmp_path), URL, str(target)))
    assert result["status"] == "initialized" and result["branch"] == "main"
    assert (target / "bot.py").exists() and (target / "Telegram").read_text() == "local notes\n"
    branch = subprocess.run(["git", "-C", str(target), "rev-parse", "--abbrev-ref", "@{u}"], capture_output=True, text=True)
    assert branch.stdout.strip() == "origin/main"


def test_existing_checkout_is_reported_and_other_repo_refused(tmp_path, remote):
    target = tmp_path / "FLHunterBot"
    asyncio.run(checkout_repository(LocalShellDriver(tmp_path), URL, str(target)))
    again = asyncio.run(checkout_repository(LocalShellDriver(tmp_path), URL, str(target)))
    assert again["status"] == "exists"
    other = asyncio.run(checkout_repository(
        LocalShellDriver(tmp_path), "https://github.com/someone/else", str(target)))
    assert other["status"] == "error" and "another repository" in other["error"]


def test_file_and_bad_input_are_refused(tmp_path, remote):
    (tmp_path / "afile").write_text("x")
    driver = LocalShellDriver(tmp_path)
    assert asyncio.run(checkout_repository(driver, URL, str(tmp_path / "afile")))["status"] == "error"
    assert asyncio.run(checkout_repository(driver, URL, "~"))["status"] == "error"
    assert asyncio.run(checkout_repository(driver, "https://gitlab.com/a/b", str(tmp_path / "x")))["status"] == "error"
    assert asyncio.run(checkout_repository(driver, URL, str(tmp_path / "x"), run_as="bad;user"))["status"] == "error"


def test_ssh_target_runs_as_requested_user():
    class SSHDriver:
        conn = type("Conn", (), {"username": "root", "host": "h"})()
        workspace_info = {"id": "ssh", "type": "ssh", "username": "root"}
        root = "/home"
        commands = []

        async def ensure_ready(self):
            pass

        def _resolve(self, path):
            return path

        async def execute_command(self, command, **kwargs):
            self.commands.append(command)
            return {"exit_code": 0, "stdout": "MISSING\n", "stderr": ""}

    captured = {}

    async def fake_github_git(driver, args, cwd=None, run_as=None, user_id="u"):
        captured.update(args=args, run_as=run_as)
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    original = repository_checkout.run_github_git
    repository_checkout.run_github_git = fake_github_git
    try:
        driver = SSHDriver()
        result = asyncio.run(checkout_repository(driver, URL, "~/FreelanceBot", run_as="flhunterbot"))
    finally:
        repository_checkout.run_github_git = original
    assert result["status"] == "cloned" and result["path"] == "FreelanceBot"
    assert driver.commands[0].startswith("su - flhunterbot -c ")
    assert captured == {"args": f"clone {URL} FreelanceBot", "run_as": "flhunterbot"}


def test_github_url_forms():
    assert github_https_url("git@github.com:Georgediego/FreelanceBot.git") == URL
    assert github_https_url("https://github.com/Georgediego/FreelanceBot") == URL


# ---------------------------------------------------------------- links (router + storage)

import sqlite3

from app.repository.db_connection import SCHEMA
from app.repository.project_repository_db_repository import ProjectRepositoryDBRepository


class MemoryDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def get_connection(self):
        return self.conn


class WorkspaceRepo:
    def __init__(self, rows):
        self.rows = rows

    def get_all_workspaces(self, user_id, project_id):
        return [dict(r) for r in self.rows if r["project_id"] == project_id]


class FakeContainer:
    def __init__(self, workspaces):
        self.workspace_repo = WorkspaceRepo(workspaces)
        self.project_repository_repo = ProjectRepositoryDBRepository(MemoryDB())


class Manager:
    def __init__(self, members):
        self.members = members

    async def get_driver_for_project(self, user_id, project_id):
        return WorkspaceGroup(self.members, primary_id=self.members[0][0]["id"])

    async def get_project_workspace_driver(self, user_id, project_id, workspace_id):
        return next((d for ws, d in self.members if ws["id"] == workspace_id and ws.get("project_id", "p1") == project_id), None)


class Projects:
    class repo:
        @staticmethod
        def get_project(pid, uid):
            return {"id": pid, "github_remote_url": URL}

    def get_active_project(self, user_id):
        return {"id": "p1", "github_remote_url": URL}


class Request:
    headers = {"Authorization": "Bearer jwt"}


LOCAL_WS = {"id": "wl", "name": "FLHunterBot", "type": "local", "project_id": "p1"}
SSH_WS = {"id": "ws", "name": "SSH Server", "type": "ssh", "project_id": "p1", "username": "root"}
OTHER_WS = {"id": "wo", "name": "Other project", "type": "local", "project_id": "p2"}


def test_storage_is_scoped_by_user_and_project():
    repo = ProjectRepositoryDBRepository(MemoryDB())
    a = repo.upsert_link("u", "p1", URL, "wl", "/home/dm/FLHunterBot", None)
    assert repo.upsert_link("u", "p1", URL, "wl", "/home/dm/FLHunterBot", None) == a  # same target: one link
    repo.upsert_link("u", "p1", "https://github.com/o/other.git", "wl", "/home/dm/other", None)
    repo.upsert_link("u", "p2", URL, "wo", "/tmp/x", None)
    repo.upsert_link("someone", "p1", URL, "wl", "/home/dm/FLHunterBot", None)
    assert len(repo.list_links("u", "p1")) == 2 and len(repo.list_links("u", "p2")) == 1
    assert repo.get_link(a, "u", "p2") is None and repo.get_link(a, "someone", "p1") is None
    assert repo.delete_link(a, "u", "p2") is False and repo.delete_link(a, "u", "p1") is True
    repo.delete_for_workspace("wl", "u")
    assert repo.list_links("u", "p1") == []


def test_links_only_show_workspaces_of_the_project(monkeypatch):
    fake = FakeContainer([LOCAL_WS, SSH_WS, OTHER_WS])
    monkeypatch.setattr(git_router, "container", fake)
    fake.project_repository_repo.upsert_link("u", "p1", URL, "wl", "/home/dm/FLHunterBot", None)
    fake.project_repository_repo.upsert_link("u", "p1", "https://github.com/o/api.git", "ws", "/home/flhunterbot/api", "flhunterbot")
    fake.project_repository_repo.upsert_link("u", "p1", URL, "wo", "/tmp/leak", None)  # stale: workspace of another project
    links = git_router._project_links("u", "p1")
    assert [(l["repository"], l["workspace_name"], l["run_as"]) for l in links] == [
        ("FreelanceBot", "FLHunterBot", None), ("api", "SSH Server", "flhunterbot"),
    ]


def test_linked_repository_commands_run_as_its_user(monkeypatch):
    fake = FakeContainer([LOCAL_WS, SSH_WS])
    monkeypatch.setattr(git_router, "container", fake)
    link_id = fake.project_repository_repo.upsert_link(
        "u", "p1", URL, "ws", "/home/flhunterbot/FreelanceBot", "flhunterbot")

    class SSHDriver:
        conn = type("Conn", (), {"username": "root"})()
        workspace_info = SSH_WS
        root = "/home"
        commands = []

        async def execute_command(self, command, cwd=None, **kwargs):
            self.commands.append((command, cwd))
            return {"exit_code": 0, "stdout": "true\n", "stderr": ""}

    ssh = SSHDriver()
    manager = Manager([(SSH_WS, ssh)])
    token = git_router._REPO_LINK.set(link_id)
    try:
        driver, _, _ = asyncio.run(git_router._get_project_driver("p1", "u", manager, Projects()))
        asyncio.run(driver.execute_command("git status --porcelain"))
    finally:
        git_router._REPO_LINK.reset(token)
    command, cwd = ssh.commands[-1]
    assert command == "su - flhunterbot -c 'cd /home/flhunterbot/FreelanceBot && git status --porcelain'" and cwd is None


def test_link_of_another_project_is_refused(monkeypatch):
    fake = FakeContainer([LOCAL_WS, OTHER_WS])
    monkeypatch.setattr(git_router, "container", fake)
    foreign = fake.project_repository_repo.upsert_link("u", "p2", URL, "wo", "/tmp/x", None)
    token = git_router._REPO_LINK.set(foreign)
    try:
        with pytest.raises(Exception) as exc:
            asyncio.run(git_router._get_project_driver("p1", "u", Manager([(LOCAL_WS, LocalShellDriver("/tmp"))]), Projects()))
    finally:
        git_router._REPO_LINK.reset(token)
    assert getattr(exc.value, "status_code", None) == 404


def test_checkout_links_and_unlink(tmp_path, remote, monkeypatch):
    fake = FakeContainer([LOCAL_WS])
    monkeypatch.setattr(git_router, "container", fake)
    local = LocalShellDriver(tmp_path)
    local.workspace_info = LOCAL_WS
    manager = Manager([(LOCAL_WS, local)])
    res = asyncio.run(git_router.checkout_github_repository(
        request=Request(), payload={"project_id": "p1", "targets": [
            {"workspace_id": "wl", "path": str(tmp_path / "FLHunterBot")},
            {"workspace_id": "missing", "path": "/x"},
        ]}, user_id="u", workspace_manager=manager, project_service=Projects(),
    ))
    assert [(r["workspace_id"], r["status"]) for r in res["results"]] == [("wl", "cloned"), ("missing", "error")]
    assert [(l["workspace_id"], l["path"]) for l in res["links"]] == [("wl", str(tmp_path / "FLHunterBot"))]
    link_id = res["links"][0]["id"]
    out = asyncio.run(git_router.unlink_repository(link_id, project_id="p1", user_id="u", project_service=Projects()))
    assert out["links"] == [] and (tmp_path / "FLHunterBot" / "bot.py").exists()  # files stay


def test_origin_follows_the_link_not_the_project(tmp_path, remote, monkeypatch):
    target = tmp_path / "api"
    asyncio.run(checkout_repository(LocalShellDriver(tmp_path), URL, str(target)))
    scoped = git_router.RepoScopedDriver(LocalShellDriver(tmp_path), str(target), None, {"remote_url": URL})
    other_project_repo = {"github_remote_url": "https://github.com/someone/else.git"}
    asyncio.run(git_router._ensure_project_remote(scoped, other_project_repo, "origin"))
    origin = subprocess.run(["git", "-C", str(target), "remote", "get-url", "origin"], capture_output=True, text=True)
    assert origin.stdout.strip() == URL


def test_ssh_host_alias_origin_is_the_same_repository(tmp_path, remote):
    # ~/.ssh/config aliases such as github.com-app must not look like another repository.
    target = tmp_path / "runtimeforce-app"
    target.mkdir()
    _git("init", "-q", cwd=target)
    _git("remote", "add", "origin", "git@github.com-app:Georgediego/FreelanceBot.git", cwd=target)
    result = asyncio.run(checkout_repository(LocalShellDriver(tmp_path), URL, str(target)))
    assert result["status"] == "exists"


def test_alias_origin_is_never_rewritten_by_the_panel(tmp_path):
    target = tmp_path / "repo"
    target.mkdir()
    _git("init", "-q", cwd=target)
    _git("remote", "add", "origin", "git@github.com-app:Georgediego/runtimeforce-app.git", cwd=target)
    scoped = git_router.RepoScopedDriver(
        LocalShellDriver(tmp_path), str(target), None, {"remote_url": "https://github.com/Georgediego/runtimeforce-app.git"})
    asyncio.run(git_router._ensure_project_remote(scoped, {}, "origin"))
    origin = subprocess.run(["git", "-C", str(target), "remote", "get-url", "origin"], capture_output=True, text=True)
    assert origin.stdout.strip() == "git@github.com-app:Georgediego/runtimeforce-app.git"


@pytest.mark.parametrize("a,b,same", [
    ("git@github.com-app:Georgediego/runtimeforce-app.git", "https://github.com/Georgediego/runtimeforce-app.git", True),
    ("git@github-work:o/r", "https://github.com/O/R", True),
    ("ssh://git@github.com/o/r.git", "git@github.com:o/r", True),
    ("git@github.com-app:o/r.git", "https://github.com/o/other.git", False),
    ("git@gitlab.com:o/r.git", "https://github.com/o/r.git", False),
])
def test_remote_forms(a, b, same):
    assert git_router._same_github_repo(a, b) is same
