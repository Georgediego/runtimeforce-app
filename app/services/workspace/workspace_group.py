"""
Multi-workspace support: a project can have several workspaces (local and SSH) connected at once.

WorkspaceGroup behaves like the primary workspace driver for every IWorkspaceDriver call, so
existing callers keep working unchanged. Callers that know about several workspaces use
resolve() to pick a specific member by id or name.
"""
import logging
from typing import Any, Dict, List, Optional, Tuple

from app.core.interfaces.workspace_driver_interface import IWorkspaceDriver
from app.services.agent.execution_claim_verifier import FRESH_SHELL_NOTE

logger = logging.getLogger("runtimeforce.service.workspace.group")

WorkspaceMember = Tuple[Dict[str, Any], IWorkspaceDriver]


class WorkspaceResolutionError(LookupError):
    """Raised when a requested workspace is not connected to the project."""


def workspace_label(ws: Dict[str, Any]) -> str:
    return str(ws.get("name") or ws.get("host") or ws.get("path") or ws.get("id") or "workspace")


def workspace_target(ws: Dict[str, Any]) -> str:
    if str(ws.get("type") or "local").lower() == "ssh":
        port = int(ws.get("port") or 22)
        suffix = "" if port == 22 else f":{port}"
        return f"{ws.get('username') or '?'}@{ws.get('host') or '?'}{suffix}"
    return "this computer"


class WorkspaceGroup(IWorkspaceDriver):
    def __init__(self, members: List[WorkspaceMember], primary_id: Optional[str] = None):
        if not members:
            raise ValueError("WorkspaceGroup needs at least one workspace")
        self.members: List[WorkspaceMember] = list(members)
        ids = [str(ws.get("id")) for ws, _ in self.members]
        self.primary_id = str(primary_id) if primary_id and str(primary_id) in ids else ids[0]

    # ----- selection -------------------------------------------------------
    @property
    def primary(self) -> IWorkspaceDriver:
        return self.resolve(None)

    @property
    def primary_info(self) -> Dict[str, Any]:
        return self.resolve_member(None)[0]

    def resolve_member(self, ref: Optional[str]) -> WorkspaceMember:
        if ref is None or str(ref).strip() == "":
            ref = self.primary_id
        needle = str(ref).strip()
        lowered = needle.lower()
        for ws, driver in self.members:
            if str(ws.get("id")) == needle:
                return ws, driver
        matches = [(ws, d) for ws, d in self.members if workspace_label(ws).lower() == lowered]
        if not matches:
            matches = [
                (ws, d) for ws, d in self.members
                if str(ws.get("id", "")).startswith(needle) and len(needle) >= 6
                or str(ws.get("host") or "").lower() == lowered
            ]
        if len(matches) == 1:
            return matches[0]
        available = ", ".join(f"'{workspace_label(ws)}'" for ws, _ in self.members)
        if len(matches) > 1:
            raise WorkspaceResolutionError(f"Workspace '{needle}' is ambiguous. Use the workspace id. Connected: {available}")
        raise WorkspaceResolutionError(f"Workspace '{needle}' is not connected to this project. Connected: {available}")

    def resolve(self, ref: Optional[str]) -> IWorkspaceDriver:
        return self.resolve_member(ref)[1]

    # ----- IWorkspaceDriver: delegate to the primary workspace ------------
    @property
    def root(self) -> str:
        return getattr(self.primary, "root", "")

    async def read_file(self, path: str) -> str:
        return await self.primary.read_file(path)

    async def write_file(self, path: str, content: str) -> None:
        await self.primary.write_file(path, content)

    async def execute_command(
        self,
        command: str,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        password: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        return await self.primary.execute_command(command, cwd=cwd, timeout=timeout, password=password, env=env)

    async def list_dir(self, path: str) -> List[Dict[str, Any]]:
        return await self.primary.list_dir(path)

    async def is_healthy(self) -> bool:
        return await self.primary.is_healthy()

    async def close(self) -> None:
        for _, driver in self.members:
            try:
                await driver.close()
            except Exception as exc:
                logger.debug(f"Workspace close failed: {exc}")

    def __getattr__(self, name: str) -> Any:
        # Approval channel, metadata and other driver attributes come from the primary.
        if name in ("members", "primary_id"):
            raise AttributeError(name)
        return getattr(self.primary, name)


def as_members(driver: Optional[IWorkspaceDriver]) -> List[WorkspaceMember]:
    """Uniform view of a single driver or a group."""
    if driver is None:
        return []
    if isinstance(driver, WorkspaceGroup):
        return list(driver.members)
    info = dict(getattr(driver, "workspace_info", None) or {})
    conn = getattr(driver, "conn", None)
    if not info and conn is not None:
        # SSH driver without metadata: describe it from the live connection.
        info = {"type": "ssh", "host": getattr(conn, "host", ""), "port": getattr(conn, "port", 22),
                "username": getattr(conn, "username", ""), "name": getattr(conn, "host", "")}
    return [(info, driver)]


def resolve_tool_driver(driver: IWorkspaceDriver, args: Dict[str, Any]) -> IWorkspaceDriver:
    """Pick the workspace a tool call targets and remove the routing argument from args."""
    ref = args.pop("workspace", None)
    if isinstance(driver, WorkspaceGroup):
        return driver.resolve(ref)
    if ref:
        info = getattr(driver, "workspace_info", None) or {}
        names = {str(info.get("id") or ""), workspace_label(info).lower(), str(info.get("host") or "").lower()}
        if str(ref).strip() not in names and str(ref).strip().lower() not in names:
            raise WorkspaceResolutionError(
                f"Workspace '{ref}' is not connected to this project. Connected: '{workspace_label(info)}'"
            )
    return driver


def describe_target(driver: Optional[IWorkspaceDriver]) -> str:
    """Short 'name (user@host)' label for the workspace a tool actually ran in."""
    members = as_members(driver.primary if isinstance(driver, WorkspaceGroup) else driver)
    if not members:
        return ""
    ws = members[0][0]
    return f"{workspace_label(ws)} ({workspace_target(ws)})"


def describe_workspaces(driver: Optional[IWorkspaceDriver]) -> str:
    """System-prompt block: which machines the agent can act on right now."""
    members = as_members(driver)
    if not members:
        return ""
    primary_id = driver.primary_id if isinstance(driver, WorkspaceGroup) else None
    lines = ["### CONNECTED WORKSPACES (verified by RuntimeForce, usable right now):"]
    for ws, member in members:
        ws_type = str(ws.get("type") or "local").lower()
        is_primary = primary_id is None or str(ws.get("id")) == primary_id
        root = getattr(member, "root", None) or ws.get("path") or "~"
        lines.append(
            f"- name='{workspace_label(ws)}' id={ws.get('id') or '-'} type={ws_type.upper()} "
            f"target={workspace_target(ws)} root={root}" + (" [PRIMARY]" if is_primary else "")
        )
    lines.append(
        "Credentials are stored and connected by RuntimeForce: never ask the user for host, login, "
        "password or keys of a listed workspace. In an SSH workspace every tool runs on that host "
        "and '~' is the remote home."
    )
    lines.append(FRESH_SHELL_NOTE)
    lines.append("Report only real tool results (stdout/stderr/exit code); never invent command output.")
    if len(members) > 1:
        lines.append(
            "Pass the `workspace` argument (name or id) to target a workspace; default is PRIMARY. "
            "One task may combine workspaces."
        )
    lines.append(
        "Use relative paths inside a root (no '/workspace' mount). Paths outside a root need the "
        "absolute path and user approval."
    )
    return "\n".join(lines)
