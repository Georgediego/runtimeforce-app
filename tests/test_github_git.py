"""github_git tool and Git panel repository selection."""
import asyncio
import os
import shlex
import stat
import subprocess

import pytest

from app.api.http import git_http_router as git_router
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.git import github_credentials
from app.services.git.github_credentials import github_auth_header
from app.tools import tool_github_git
from app.tools.tool_github_git import build_remote_command, parse_git_args, run_github_git
from app.tools.tool_registry_manifest import AGENT_TOOLS_MANIFEST

TOKEN = "ghp_SECRET_TOKEN_123"
HEADER = github_auth_header(TOKEN)


# ---------------------------------------------------------------- argument policy

@pytest.mark.parametrize("args", [
    "clone https://github.com/Georgediego/FreelanceBot.git FreelanceBot",
    "git clone --depth 1 https://github.com/o/r.git",
    "pull origin main",
    "push -u origin dev",
    "fetch --all",
    "ls-remote https://github.com/o/r.git",
])
def test_allowed_git_args(args):
    assert parse_git_args(args)


@pytest.mark.parametrize("args", [
    "status",
    "config --global credential.helper store",
    "clone -c http.extraheader=x https://github.com/o/r.git",
    "clone --config core.sshCommand=evil https://github.com/o/r.git",
    "clone --upload-pack=/tmp/evil https://github.com/o/r.git",
    "clone -u /tmp/evil https://github.com/o/r.git",
    "fetch --upload-pack /tmp/evil",
    "push --receive-pack=/tmp/evil origin main",
])
def test_rejected_git_args(args):
    with pytest.raises(ValueError):
        parse_git_args(args)


def test_remote_command_keeps_token_out_of_argv_and_runs_as_user():
    command = build_remote_command(
        ["clone", "https://github.com/o/r.git"], "/home/flhunterbot", "flhunterbot", "root", with_auth=True,
    )
    assert command.startswith("su - flhunterbot -c ")
    assert "read -r RF_GH_AUTH" in command and "cd /home/flhunterbot" in command
    assert TOKEN not in command and "basic" not in command
    non_root = build_remote_command(["pull"], None, "flhunterbot", "admin", with_auth=False)
    assert non_root.startswith("sudo -n -u flhunterbot -H bash -c ")


def test_remote_script_exports_github_header_inside_the_target_shell(tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_git = fake_bin / "git"
    fake_git.write_text(
        "#!/bin/sh\n"
        "echo \"args=$*\"\n"
        "echo \"key=$GIT_CONFIG_KEY_0\"\n"
        "echo \"value=$GIT_CONFIG_VALUE_0\"\n"
        "echo \"prompt=$GIT_TERMINAL_PROMPT\"\n"
    )
    fake_git.chmod(fake_git.stat().st_mode | stat.S_IEXEC)
    command = build_remote_command(["ls-remote", "https://github.com/o/r.git"], str(tmp_path), None, "root", True)
    result = subprocess.run(
        ["bash", "-c", command], input=HEADER + "\n", capture_output=True, text=True,
        env={"PATH": f"{fake_bin}:{os.environ['PATH']}"},
    )
    assert result.returncode == 0, result.stderr
    assert "args=ls-remote https://github.com/o/r.git" in result.stdout
    assert "key=http.https://github.com/.extraheader" in result.stdout
    assert f"value={HEADER}" in result.stdout
    assert "prompt=0" in result.stdout


# ---------------------------------------------------------------- tool execution

class FakeSSHDriver:
    def __init__(self, output=""):
        self.conn = type("Conn", (), {"username": "root", "host": "h"})()
        self.workspace_info = {"id": "w", "project_id": "p1", "username": "root", "type": "ssh"}
        self.calls = []
        self.output = output

    async def execute_command(self, command, cwd=None, timeout=30.0, password=None, env=None, stdin_data=None):
        self.calls.append({"command": command, "stdin": stdin_data, "env": env})
        return {"exit_code": 0, "stdout": self.output, "stderr": ""}


def test_ssh_clone_sends_header_over_stdin_and_scrubs_output(monkeypatch):
    async def token(user_id, project_id=None):
        assert project_id == "p1"
        return TOKEN

    monkeypatch.setattr(tool_github_git, "get_github_token", token)
    driver = FakeSSHDriver(output=f"leaked {TOKEN}")
    result = asyncio.run(run_github_git(
        driver, "clone https://github.com/Georgediego/FreelanceBot.git", run_as="flhunterbot",
    ))
    call = driver.calls[0]
    assert call["stdin"] == HEADER + "\n"
    assert TOKEN not in call["command"] and HEADER not in call["command"]
    assert call["command"].startswith("su - flhunterbot -c ")
    assert TOKEN not in result["stdout"] and result["github_auth"] == "connected account"


def test_local_clone_uses_process_environment(monkeypatch):
    async def token(user_id, project_id=None):
        return TOKEN

    class LocalDriver:
        workspace_info = {"project_id": "p1", "type": "local"}
        calls = []

        async def execute_command(self, command, cwd=None, timeout=30.0, password=None, env=None):
            self.calls.append((command, env))
            return {"exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(tool_github_git, "get_github_token", token)
    driver = LocalDriver()
    asyncio.run(run_github_git(driver, "pull origin main"))
    command, env = driver.calls[0]
    assert command == "git pull origin main" and env["GIT_CONFIG_VALUE_0"] == HEADER


def test_without_connected_github_the_model_gets_a_hint(monkeypatch):
    async def none(user_id, project_id=None):
        return None

    monkeypatch.setattr(tool_github_git, "get_github_token", none)

    class Failing(FakeSSHDriver):
        async def execute_command(self, command, **kwargs):
            self.calls.append({"command": command, **kwargs})
            return {"exit_code": 128, "stdout": "", "stderr": "fatal: could not read Username"}

    result = asyncio.run(run_github_git(Failing(), "clone https://github.com/o/private.git"))
    assert "Git & GitHub" in result["hint"] and result["exit_code"] == 128


def test_credentials_use_session_bearer_and_cache(monkeypatch):
    calls = []

    async def fetch(bearer):
        calls.append(bearer)
        return TOKEN

    monkeypatch.setattr(github_credentials, "fetch_saas_github_token", fetch)
    monkeypatch.setattr(github_credentials, "_project_pat", lambda user_id, project_id: None)
    github_credentials._token_cache.clear()
    github_credentials.remember_session_bearer("u-cache", "Bearer jwt-1")
    assert asyncio.run(github_credentials.get_github_token("u-cache")) == TOKEN
    assert asyncio.run(github_credentials.get_github_token("u-cache")) == TOKEN
    assert calls == ["jwt-1"]


def test_tool_is_offered_for_clone_requests():
    prompt = "Склонируй репозиторий https://github.com/Georgediego/FreelanceBot.git от flhunterbot"
    tools = AgentLoopCoordinator._select_tools_for_request(AGENT_TOOLS_MANIFEST, prompt, "auto", True, False)
    assert "github_git" in {t["function"]["name"] for t in tools}
    plain = AgentLoopCoordinator._select_tools_for_request(AGENT_TOOLS_MANIFEST, "покажи whoami", "auto", True, False)
    assert "github_git" not in {t["function"]["name"] for t in plain}


# ---------------------------------------------------------------- Git panel

class PanelDriver:
    root = "/home"

    def __init__(self, repos):
        self.repos = repos
        self.calls = []

    async def execute_command(self, command, cwd=None, **kwargs):
        self.calls.append((command, cwd))
        if command.startswith("git rev-parse"):
            return {"exit_code": 0 if cwd in self.repos else 128, "stdout": "", "stderr": ""}
        if command.startswith("git status"):
            return {"exit_code": 0, "stdout": " M bot.py\n", "stderr": ""}
        if command.startswith(("find ", "for d in ")):
            return {"exit_code": 0, "stdout": "".join(f"{r}/.git\n" for r in self.repos), "stderr": ""}
        return {"exit_code": 1, "stdout": "", "stderr": ""}


class Manager:
    def __init__(self, driver):
        self.driver = driver

    async def get_driver_for_project(self, user_id, project_id):
        return self.driver


class Projects:
    class repo:
        @staticmethod
        def get_project(pid, uid):
            return {"id": pid}

    def get_active_project(self, user_id):
        return {"id": "p1"}


def _status(driver, repo_path=None):
    git_router._discovery_cache.clear()
    token = git_router._REPO_PATH.set(repo_path)
    try:
        return asyncio.run(git_router.git_status(
            project_id="p1", user_id="u", workspace_manager=Manager(driver), project_service=Projects(),
        ))
    finally:
        git_router._REPO_PATH.reset(token)


def test_panel_lists_repositories_below_a_non_repo_root():
    driver = PanelDriver(["/home/flhunterbot/FreelanceBot"])
    data = _status(driver)
    assert data["is_repo"] is False and [r["path"] for r in data["repositories"]] == ["/home/flhunterbot/FreelanceBot"]
    assert data["root"] == "/home"


def test_panel_runs_git_in_the_selected_repository():
    driver = PanelDriver(["/home/flhunterbot/FreelanceBot"])
    data = _status(driver, "/home/flhunterbot/FreelanceBot")
    assert data["is_repo"] is True and data["entries"]
    git_calls = [(c, cwd) for c, cwd in driver.calls if c.startswith("git ")]
    assert git_calls and all(cwd == "/home/flhunterbot/FreelanceBot" for _, cwd in git_calls)


def test_repo_header_rejects_control_characters():
    class Req:
        headers = {"X-RuntimeForce-Repo": "/home/x\nrm -rf /"}

    with pytest.raises(Exception):
        asyncio.run(git_router._bind_repo_path(Req()))


def test_same_github_repo_matches_https_and_ssh_forms():
    assert git_router._same_github_repo("git@github.com:Georgediego/FreelanceBot.git", "https://github.com/Georgediego/FreelanceBot")
    assert not git_router._same_github_repo("https://github.com/a/b", "https://github.com/a/c")


def test_discovery_searches_root_and_home_in_a_real_shell(tmp_path):
    root, home = tmp_path / "home", tmp_path / "rootuser"
    (root / "flhunterbot" / "FreelanceBot" / ".git").mkdir(parents=True)
    (home / "Other" / ".git").mkdir(parents=True)

    class ShellDriver:
        conn = object()  # SSH workspace: the login user's home is searched too

        def __init__(self):
            self.root = str(root)

        async def execute_command(self, command, cwd=None, **kwargs):
            r = subprocess.run(["bash", "-c", f"cd {shlex.quote(cwd)} && {command}"], capture_output=True, text=True,
                               env={"HOME": str(home), "PATH": os.environ["PATH"]})
            return {"exit_code": r.returncode, "stdout": r.stdout, "stderr": r.stderr}

    repos = asyncio.run(git_router._discover_repositories(ShellDriver()))
    assert repos == sorted([str(root / "flhunterbot" / "FreelanceBot"), str(home / "Other")])

    class LocalDriver(ShellDriver):
        conn = None  # local workspace: only the root

    assert asyncio.run(git_router._discover_repositories(LocalDriver())) == [str(root / "flhunterbot" / "FreelanceBot")]


def test_discovery_error_is_reported_not_hidden():
    class Broken(PanelDriver):
        async def execute_command(self, command, cwd=None, **kwargs):
            if command.startswith("git rev-parse"):
                return {"exit_code": 128, "stdout": "", "stderr": ""}
            return {"exit_code": 1, "stdout": "", "stderr": "Permission denied"}

    # A failing workspace is skipped (logged) instead of hiding the repositories of the others.
    data = _status(Broken([]))
    assert data["is_repo"] is False and data["repositories"] == []
