"""
Tool Shell Executors with Sudo Password Support and Security Filter.
"""
from typing import Dict, Any, Optional
from app.core.interfaces.workspace_driver_interface import IWorkspaceDriver
from app.services.agent.execution_claim_verifier import guard_shell_command, state_only_note

class ToolShellExecutors:
    @staticmethod
    async def execute_command(
        driver: IWorkspaceDriver,
        command: str,
        cwd: Optional[str] = None,
        password: Optional[str] = None,
        command_filter: Optional[Any] = None
    ) -> Dict[str, Any]:
        # Commands that need an interactive terminal would "succeed" with no effect in the
        # fresh non-interactive shell of each call; refuse them with a precise explanation.
        blocked = guard_shell_command(command)
        if blocked:
            return blocked
        # Every shell command is gated by the workspace driver's approval service.
        # Risk classification must never bypass the interactive approval flow.
        result = await driver.execute_command(command, cwd=cwd, password=password)
        note = state_only_note(command)
        if note and isinstance(result, dict):
            result = {**result, "note": note}
        return result
