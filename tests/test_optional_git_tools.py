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


def test_workspace_scan_can_target_project_folder_without_changing_system_access():
    from app.tools.tool_file_executors import ToolFileExecutors

    class _ScanDriver(_NonGitDriver):
        root = "/"

        async def execute_command(self, command, cwd=None, **kwargs):
            self.commands.append((command, cwd))
            return {"exit_code": 0, "stdout": "./manage.py\\n./app/main.py\\n"}

    driver = _ScanDriver()
    result = asyncio.run(ToolFileExecutors.scan_workspace(
        driver, path="/home/tester/project"
    ))

    assert result["files"] == ["manage.py", "app/main.py"]
    assert result["path"] == "/home/tester/project"
    assert driver.commands[0][1] == "/home/tester/project"
    assert "-path './proc'" in driver.commands[0][0]
    assert "-path './sys'" in driver.commands[0][0]
