"""Confirmation-based policy for consequential agent tool actions.

The selected workspace is the default working location, not a product boundary.
File access outside it is allowed after the user approves the exact operation;
the approved operation runs through a driver scoped to that single location,
with the local user's OS permissions and without any project's stored
credentials, SSH sessions, or blanket command grants.

Git commits and writes to security-sensitive files also require approval with
the exact operation shown. Shell commands keep their own approval gate in the
workspace drivers.
"""
import os
import re
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from app.core.interfaces.workspace_driver_interface import IWorkspaceDriver
from app.services.workspace.workspace_local_driver import WorkspaceLocalDriver

FILE_PATH_TOOLS = {
    "read_workspace_file": ("filepath", "read"),
    "write_workspace_file": ("filepath", "write"),
    "apply_code_patch": ("filepath", "write"),
    "scan_workspace": ("path", "read_dir"),
    "search_grep": ("path", "read_dir"),
}

SENSITIVE_FILE_PATTERNS = (
    re.compile(r"(^|/)\.env(\.[^/]*)?$"),
    re.compile(r"(^|/)\.ssh/"),
    re.compile(r"(^|/)\.aws/"),
    re.compile(r"(^|/)\.gnupg/"),
    re.compile(r"(^|/)[^/]*credentials[^/]*$", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx)$", re.IGNORECASE),
)

PREVIEW_LIMIT = 400

# Clicks and key presses can submit forms, post content, or trigger purchases.
EXTERNAL_BROWSER_ACTIONS = {"browser_click", "browser_press"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


class ActionDenied(Exception):
    """Raised when a gated action was not approved."""


def external_origin(url: str) -> Optional[str]:
    """Return scheme://host[:port] for non-local http(s) pages, otherwise None."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return None
    if host in LOCAL_HOSTS or host.endswith(".localhost"):
        return None
    return f"{parts.scheme}://{parts.netloc.lower()}"


def _approval_channel(driver: IWorkspaceDriver):
    return getattr(driver, "command_approval_service", None), dict(
        getattr(driver, "command_approval_metadata", {}) or {}
    )


def _preview(text: str) -> str:
    text = str(text or "")
    return text if len(text) <= PREVIEW_LIMIT else text[:PREVIEW_LIMIT] + f"... ({len(text)} chars)"


def is_sensitive_path(path: str) -> bool:
    normalized = str(path or "").replace("\\", "/")
    return any(pattern.search(normalized) for pattern in SENSITIVE_FILE_PATTERNS)


def resolve_outside_workspace(driver: IWorkspaceDriver, raw_path: Optional[str]) -> Optional[str]:
    """Return the real target path when it lies outside a local workspace root."""
    if not raw_path or not isinstance(driver, WorkspaceLocalDriver):
        return None
    root = driver.root
    expanded = os.path.expanduser(str(raw_path).strip())
    if expanded in ("", ".", "/workspace") or expanded.startswith("/workspace/"):
        return None
    candidate = expanded if os.path.isabs(expanded) else os.path.join(root, expanded)
    real = os.path.realpath(os.path.abspath(candidate))
    try:
        inside = os.path.commonpath((root, real)) == root
    except ValueError:
        inside = False
    return None if inside else real


async def _require(driver: IWorkspaceDriver, action: str, description: str, grant_key: Optional[str] = None):
    service, metadata = _approval_channel(driver)
    if service is None:
        raise ActionDenied(
            f"'{action}' requires user approval, but no approval channel is available. The action was not performed."
        )
    try:
        await service.require_action_approval(action, description, metadata, grant_key=grant_key)
    except PermissionError as exc:
        raise ActionDenied(str(exc)) from exc


def _denied(tool_name: str, exc: Exception) -> Dict[str, Any]:
    return {
        "success": False,
        "error_code": "ACTION_NOT_APPROVED",
        "error": f"{tool_name}: {exc}",
    }


class ToolActionPolicy:
    """Decide whether a tool call needs approval and run approved out-of-workspace operations."""

    @staticmethod
    async def handle(
        tool_name: str, args: Dict[str, Any], driver: IWorkspaceDriver, user_id: str = "default_user",
    ) -> Optional[Dict[str, Any]]:
        """Return a tool result when the policy handled or refused the call, otherwise None."""
        try:
            if tool_name in EXTERNAL_BROWSER_ACTIONS:
                from app.tools.browser_vision_service import browser_vision_service

                url = browser_vision_service.current_url(user_id)
                origin = external_origin(url)
                if origin:
                    action = (
                        f"click {args.get('selector')}" if tool_name == "browser_click"
                        else f"press {args.get('key')} in {args.get('selector')}"
                    )
                    await _require(
                        driver, "external_browser_action",
                        f"Interact with an external website (may submit data or be visible to others):\n"
                        f"{action}\nPage: {url}",
                        grant_key=origin,
                    )
                return None
            if tool_name in FILE_PATH_TOOLS:
                arg_name, mode = FILE_PATH_TOOLS[tool_name]
                outside = resolve_outside_workspace(driver, args.get(arg_name))
                if outside:
                    return await ToolActionPolicy._run_outside_workspace(tool_name, mode, outside, args, driver)
                if mode == "write" and is_sensitive_path(str(args.get(arg_name) or "")):
                    await _require(
                        driver, "write_sensitive_file",
                        f"Modify a security-sensitive file in the workspace:\n{args.get(arg_name)}",
                    )
                return None
            if tool_name == "git_commit":
                return await ToolActionPolicy._run_git_commit(args, driver)
        except ActionDenied as exc:
            return _denied(tool_name, exc)
        return None

    @staticmethod
    async def _run_outside_workspace(
        tool_name: str, mode: str, target: str, args: Dict[str, Any], driver: IWorkspaceDriver,
    ) -> Dict[str, Any]:
        from app.tools.tool_file_executors import ToolFileExecutors
        from app.tools.tool_patch_executor import ToolPatchExecutor

        root = getattr(driver, "root", "")
        if mode == "read":
            await _require(
                driver, "read_outside_workspace",
                f"Read a file outside the workspace ({root}):\n{target}",
                grant_key=os.path.dirname(target),
            )
        elif mode == "read_dir":
            await _require(
                driver, "read_outside_workspace",
                f"List or search files outside the workspace ({root}):\n{target}",
                grant_key=target,
            )
        else:
            detail = (
                f"\n\nContent preview:\n{_preview(args.get('content', ''))}"
                if tool_name == "write_workspace_file"
                else f"\n\nPatch preview:\n{_preview(args.get('patch_content', ''))}"
            )
            sensitive = " (security-sensitive file)" if is_sensitive_path(target) else ""
            await _require(
                driver, "write_outside_workspace",
                f"Write a file outside the workspace ({root}){sensitive}:\n{target}{detail}",
            )

        # Scope the capability to exactly the approved location. The scoped driver
        # carries no project credentials, SSH session, or command grants.
        if mode == "read_dir":
            scoped = WorkspaceLocalDriver(target)
            if tool_name == "scan_workspace":
                return await ToolFileExecutors.scan_workspace(scoped, args.get("pattern", "**/*"), None)
            return await ToolFileExecutors.search_grep(scoped, args.get("query", ""), args.get("file_pattern", "**/*"), None)

        scoped = WorkspaceLocalDriver(os.path.dirname(target))
        name = os.path.basename(target)
        if tool_name == "read_workspace_file":
            try:
                content = await scoped.read_file(name)
            except FileNotFoundError:
                return {"error": f"File '{target}' not found.", "path": target}
            if chr(0) in content:
                content = "[Binary file]"
            return {"path": target, "content": content, "status": "success", "outside_workspace": True}
        if tool_name == "write_workspace_file":
            content = args.get("content", "")
            await scoped.write_file(name, content)
            return {
                "success": True, "path": target, "outside_workspace": True,
                "bytes_written": len(str(content).encode("utf-8")),
            }
        result = await ToolPatchExecutor.apply_code_patch(scoped, name, args.get("patch_content", ""))
        result["path"] = target
        result["outside_workspace"] = True
        return result

    @staticmethod
    async def _run_git_commit(args: Dict[str, Any], driver: IWorkspaceDriver) -> Dict[str, Any]:
        from app.tools.tool_git_executors import ToolGitExecutors

        message = str(args.get("message", ""))
        paths = args.get("paths")
        staging = (
            "Stage only: " + ", ".join(str(p) for p in paths)
            if isinstance(paths, list) and paths else "Stage: all changes (git add -A)"
        )
        root = getattr(driver, "root", None) or getattr(driver, "root_path", None) or "connected workspace"
        await _require(
            driver, "git_commit",
            f"Create a git commit in {root}\n{staging}\nMessage: {_preview(message)}",
        )
        service, _ = _approval_channel(driver)
        # The exact commit was approved above; do not prompt again for the
        # git add / git commit shell commands that implement it.
        with service.context(preapproved_action=True):
            return await ToolGitExecutors.git_commit(driver, message=message, paths=paths)
