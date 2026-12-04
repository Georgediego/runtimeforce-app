from typing import Dict, Any, Optional, List
from app.core.interfaces.workspace_driver_interface import IWorkspaceDriver


class ToolGitExecutors:
    NOT_INITIALIZED = {
        "available": False,
        "initialized": False,
        "message": "Git is not initialized for this workspace. Filesystem and terminal tools remain available.",
    }

    @staticmethod
    async def _is_repository(driver: IWorkspaceDriver) -> bool:
        result = await driver.execute_command("git rev-parse --is-inside-work-tree")
        return result.get("exit_code") == 0 and result.get("stdout", "").strip() == "true"

    @staticmethod
    async def git_status(driver: IWorkspaceDriver) -> Dict[str, Any]:
        if not await ToolGitExecutors._is_repository(driver):
            return dict(ToolGitExecutors.NOT_INITIALIZED)
        res = await driver.execute_command("git status --porcelain")
        if res.get("exit_code") != 0:
            return {"available": False, "initialized": True, "error": res.get("stderr") or "Git status failed"}
        entries = []
        for line in res.get("stdout", "").splitlines():
            if len(line) >= 4:
                entries.append({"path": line[3:].strip(), "status": line[:2].strip()})
        return {"available": True, "initialized": True, "entries": entries, "count": len(entries)}

    @staticmethod
    async def git_diff(driver: IWorkspaceDriver, path: Optional[str] = None, staged: bool = False) -> Dict[str, Any]:
        if not await ToolGitExecutors._is_repository(driver):
            return dict(ToolGitExecutors.NOT_INITIALIZED)
        cmd = "git diff"
        if staged:
            cmd += " --cached"
        if path:
            cmd += f" -- '{path}'"
        res = await driver.execute_command(cmd)
        return {
            "available": res.get("exit_code") == 0,
            "initialized": True,
            "diff": res.get("stdout", "") if res.get("exit_code") == 0 else "",
            **({"error": res.get("stderr")} if res.get("exit_code") != 0 else {}),
        }

    @staticmethod
    async def git_commit(driver: IWorkspaceDriver, message: str, paths: Optional[List[str]] = None) -> Dict[str, Any]:
        if not await ToolGitExecutors._is_repository(driver):
            return dict(ToolGitExecutors.NOT_INITIALIZED)
        if paths:
            quoted = " ".join(f"'{p}'" for p in paths)
            await driver.execute_command(f"git add -- {quoted}")
        else:
            await driver.execute_command("git add -A")

        safe_msg = message.replace("'", "'\\''")
        res = await driver.execute_command(f"git commit -m '{safe_msg}'")
        return {"available": True, "initialized": True, "success": res.get("exit_code") == 0,
                "stdout": res.get("stdout", ""), "stderr": res.get("stderr", "")}

    @staticmethod
    async def git_log(driver: IWorkspaceDriver, n: int = 10) -> Dict[str, Any]:
        if not await ToolGitExecutors._is_repository(driver):
            return dict(ToolGitExecutors.NOT_INITIALIZED)
        res = await driver.execute_command(f"git log --oneline -n {max(1, min(int(n), 100))} 2>/dev/null")
        commits = []
        if res.get("exit_code") == 0 and res.get("stdout"):
            for line in res.get("stdout", "").splitlines():
                parts = line.strip().split(" ", 1)
                commits.append({"hash": parts[0], "message": parts[1] if len(parts) > 1 else ""})
        return {"available": res.get("exit_code") == 0, "initialized": True, "commits": commits}
