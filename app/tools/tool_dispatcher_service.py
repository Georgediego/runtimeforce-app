"""
Tool Dispatcher Service with workspace and local desktop execution.
"""
import json
import logging
from typing import Dict, Any, Optional
from app.core.interfaces.tool_executor_interface import IToolExecutor
from app.core.interfaces.workspace_driver_interface import IWorkspaceDriver
from app.tools.tool_file_executors import ToolFileExecutors
from app.tools.tool_shell_executors import ToolShellExecutors
from app.tools.tool_patch_executor import ToolPatchExecutor
from app.tools.tool_git_executors import ToolGitExecutors
from app.tools.desktop_control_service import desktop_control_service
from app.tools.browser_vision_service import browser_vision_service
from app.tools.tool_action_policy import ToolActionPolicy
from app.tools.tool_github_git import run_github_git
from app.services.workspace.workspace_group import WorkspaceResolutionError, describe_target, resolve_tool_driver

logger = logging.getLogger("runtimeforce.tools.dispatcher")

BROWSER_TOOLS = {
    "browser_launch", "browser_navigate", "browser_screenshot", "browser_inspect",
    "browser_click", "browser_fill", "browser_type", "browser_press",
    "browser_scroll", "browser_close",
}

DESKTOP_TOOLS = {
    "desktop_control_status", "desktop_screenshot", "desktop_click",
    "desktop_move", "desktop_type", "desktop_keypress", "desktop_scroll",
    "desktop_windows", "desktop_launch", "desktop_record_start",
    "desktop_record_stop", "desktop_record_status",
}

class ToolDispatcherService(IToolExecutor):
    def __init__(self, command_filter: Optional[Any] = None):
        self.command_filter = command_filter

    @classmethod
    async def dispatch(
        cls,
        name: str,
        arguments_json: str,
        driver: IWorkspaceDriver,
        user_id: str = "default_user",
    ) -> Dict[str, Any]:
        instance = cls()
        return await instance.execute(name, arguments_json, driver, user_id=user_id)

    async def execute(
        self,
        tool_name: str,
        arguments_json: str,
        driver: IWorkspaceDriver,
        user_id: str = "default_user",
    ) -> Dict[str, Any]:
        try:
            args = json.loads(arguments_json) if arguments_json else {}
            if not isinstance(args, dict):
                return {"error": "Tool arguments must be a JSON object."}
        except Exception as exc:
            return {"error": f"JSON decode error: {exc}"}

        try:
            # Multi-workspace routing: the optional `workspace` argument selects the target.
            driver = resolve_tool_driver(driver, args)
        except WorkspaceResolutionError as exc:
            return {"error": str(exc)}

        try:
            # Consequential actions (out-of-workspace access, git commits,
            # security-sensitive writes, external website interactions)
            # require the user's explicit approval.
            policy_result = await ToolActionPolicy.handle(tool_name, args, driver, user_id=user_id)
            if policy_result is not None:
                return policy_result
            if tool_name in BROWSER_TOOLS:
                return await browser_vision_service.execute(tool_name, args, user_id)
            if tool_name in DESKTOP_TOOLS:
                return await desktop_control_service.execute(tool_name, args, user_id)
            if tool_name == "github_git":
                result = await run_github_git(
                    driver, args=args.get("args", ""), cwd=args.get("cwd"),
                    run_as=args.get("run_as"), user_id=user_id,
                )
                return {**result, "workspace": describe_target(driver)}
            if tool_name == "execute_command":
                result = await ToolShellExecutors.execute_command(
                    driver, command=args.get("command", ""), cwd=args.get("cwd"),
                    password=args.get("password"), command_filter=self.command_filter
                )
                if isinstance(result, dict):
                    # Tell the model exactly where the command ran.
                    result = {**result, "workspace": describe_target(driver)}
                return result
            if tool_name == "read_workspace_file":
                return await ToolFileExecutors.read_file(driver, args.get("filepath"))
            if tool_name == "write_workspace_file":
                return await ToolFileExecutors.write_file(driver, args.get("filepath"), args.get("content", ""))
            if tool_name == "scan_workspace":
                return await ToolFileExecutors.scan_workspace(driver, args.get("pattern", "**/*"), args.get("path"))
            if tool_name == "search_grep":
                return await ToolFileExecutors.search_grep(driver, args.get("query", ""), args.get("file_pattern", "**/*"), args.get("path"))
            if tool_name == "apply_code_patch":
                return await ToolPatchExecutor.apply_code_patch(driver, args.get("filepath"), args.get("patch_content", ""))
            if tool_name == "git_status":
                return await ToolGitExecutors.git_status(driver)
            if tool_name == "git_diff":
                return await ToolGitExecutors.git_diff(driver, path=args.get("path"), staged=args.get("staged", False))
            if tool_name == "git_commit":
                return await ToolGitExecutors.git_commit(driver, message=args.get("message", ""), paths=args.get("paths"))
            if tool_name == "git_log":
                return await ToolGitExecutors.git_log(driver, n=args.get("n", 10))
            return {"error": f"Tool '{tool_name}' not found."}
        except Exception as exc:
            logger.exception("Tool execution exception for '%s'", tool_name)
            return {"error": str(exc)}
