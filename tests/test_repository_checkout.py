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


# ---------------------------------------------------------------- router

class Manager:
    def __init__(self, members):
        self.members = members

    async def get_driver_for_project(self, user_id, project_id):
        return WorkspaceGroup(self.members, primary_id=self.members[0][0]["id"])

    async def get_project_workspace_driver(self, user_id, project_id, workspace_id):
        return next((d for ws, d in self.members if ws["id"] == workspace_id), None)


class Projects:
    class repo:
        @staticmethod
        def get_project(pid, uid):
            return {"id": pid, "github_remote_url": URL}

    def get_active_project(self, user_id):
        return {"id": "p1", "github_remote_url": URL}


class Request:
    headers = {"Authorization": "Bearer jwt"}


def test_checkout_endpoint_reports_each_target(tmp_path, remote):
    local = LocalShellDriver(tmp_path)
    manager = Manager([(local.workspace_info, local)])
    res = asyncio.run(git_router.checkout_github_repository(
        request=Request(), payload={"project_id": "p1", "targets": [
            {"workspace_id": "local", "path": str(tmp_path / "FLHunterBot")},
            {"workspace_id": "missing", "path": "/x"},
        ]}, user_id="u", workspace_manager=manager, project_service=Projects(),
    ))
    statuses = [(r["workspace_id"], r["status"]) for r in res["results"]]
    assert statuses == [("local", "cloned"), ("missing", "error")]


def test_panel_lists_repositories_of_all_workspaces(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    (a / "FLHunterBot" / ".git").mkdir(parents=True)
    (b / "srv" / "FreelanceBot" / ".git").mkdir(parents=True)
    da, db = LocalShellDriver(a), LocalShellDriver(b)
    da.workspace_info = {"id": "wa", "name": "Laptop", "type": "local"}
    db.workspace_info = {"id": "wb", "name": "VPS", "type": "ssh"}
    git_router._discovery_cache.clear()
    found = asyncio.run(git_router._project_repositories("u", "p1", Manager([(da.workspace_info, da), (db.workspace_info, db)])))
    assert [(r["workspace_id"], r["path"]) for r in found] == [
        ("wa", str(a / "FLHunterBot")), ("wb", str(b / "srv" / "FreelanceBot")),
    ]


def test_panel_driver_follows_workspace_header(tmp_path):
    da, db = LocalShellDriver(tmp_path), LocalShellDriver(tmp_path)
    da.workspace_info, db.workspace_info = {"id": "wa"}, {"id": "wb"}
    manager = Manager([(da.workspace_info, da), (db.workspace_info, db)])
    t1, t2 = git_router._REPO_WORKSPACE.set("wb"), git_router._REPO_PATH.set("/srv/repo")
    try:
        driver, _, _ = asyncio.run(git_router._get_project_driver("p1", "u", manager, Projects()))
    finally:
        git_router._REPO_WORKSPACE.reset(t1)
        git_router._REPO_PATH.reset(t2)
    assert driver.inner is db and driver.repo_path == "/srv/repo"
