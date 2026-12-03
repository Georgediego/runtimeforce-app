import asyncio

from app.tools.tool_git_executors import ToolGitExecutors


class _NonGitDriver:
    def __init__(self):
        self.commands = []

    async def execute_command(self, command, **kwargs):
        self.commands.append(command)
        return {"exit_code": 128, "stdout": "", "stderr": "fatal: not a git repository"}

    async def read_file(self, path):
        raise NotImplementedError

    async def write_file(self, path, content):
        raise NotImplementedError

    async def list_dir(self, path):
        raise NotImplementedError

    async def is_healthy(self):
        return True

    async def close(self):
        return None


def test_git_status_reports_optional_non_repository_without_error():
    driver = _NonGitDriver()
    result = asyncio.run(ToolGitExecutors.git_status(driver))

    assert result["available"] is False
    assert result["initialized"] is False
    assert "not initialized" in result["message"].lower()
    assert driver.commands == ["git rev-parse --is-inside-work-tree"]


def test_git_commit_never_runs_git_add_outside_repository():
    driver = _NonGitDriver()
    result = asyncio.run(ToolGitExecutors.git_commit(driver, "should not run"))

    assert result["initialized"] is False
    assert len(driver.commands) == 1
    assert driver.commands[0] == "git rev-parse --is-inside-work-tree"
