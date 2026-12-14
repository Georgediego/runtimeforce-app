"""
Check out a GitHub repository into a folder of a workspace (local or SSH), optionally as
another user on the host. Used when a repository is linked to a project.

- missing or empty folder  -> git clone
- non-empty folder         -> git init + fetch + checkout of the default branch (git clone
                              refuses non-empty folders; untracked local files are kept)
- already a repository     -> reported as is when its origin is the same repository
Authenticated GitHub access goes through the github_git tool (token over stdin / env only).
"""
from __future__ import annotations

import getpass
import os
import re
import shlex
from typing import Any, Dict, Optional

from app.tools.tool_github_git import run_github_git, valid_user, wrap_run_as

_GITHUB_REPO = re.compile(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?$")


def github_https_url(remote_url: str) -> str:
    match = _GITHUB_REPO.match(str(remote_url or "").strip())
    if not match:
        raise ValueError("Only GitHub repositories (https://github.com/OWNER/REPO) can be checked out.")
    return f"https://github.com/{match.group(1)}.git"


# Any remote form: https://github.com/o/r, git@github.com:o/r, ssh://git@github.com/o/r and
# SSH config host aliases such as git@github.com-app:o/r or git@github-work:o/r.
_ANY_REMOTE = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^@/\s]+@)?([^:/\s]+)[:/]+([^\s]+?)(?:\.git)?/*$", re.I)


def repo_key(url: str) -> str:
    """'owner/repo' for GitHub remotes (host aliases included), the raw URL otherwise."""
    value = str(url or "").strip()
    match = _ANY_REMOTE.match(value)
    if match and "github" in match.group(1).lower():
        return match.group(2).strip("/").lower()
    return value.lower()


def _login_user(driver: Any) -> str:
    info = getattr(driver, "workspace_info", None) or {}
    conn = getattr(driver, "conn", None)
    if conn is not None:
        return str(info.get("username") or getattr(conn, "username", "") or "")
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USER", "")


async def _resolve_target(driver: Any, path: str, run_as: Optional[str]) -> str:
    path = str(path or "").strip()
    if not path or any(ch in path for ch in ("\n", "\r", "\x00")):
        raise ValueError("A target folder is required.")
    if path in ("~", "/", "~/"):
        raise ValueError("Choose a folder for the repository, not the home or root folder itself.")
    conn = getattr(driver, "conn", None)
    if path.startswith("~/") and run_as:
        return path[2:]  # relative to the run_as user's home (su -/sudo -H start there)
    if conn is not None:
        ensure_ready = getattr(driver, "ensure_ready", None)
        if ensure_ready:
            await ensure_ready()
        resolve = getattr(driver, "_resolve", None)
        return resolve(path) if resolve else path
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        root = getattr(driver, "root", None) or os.getcwd()
        expanded = os.path.join(root, expanded)
    return os.path.normpath(expanded)


async def _shell(driver: Any, script: str, run_as: Optional[str], login_user: str) -> Dict[str, Any]:
    command = wrap_run_as(script, run_as, login_user)
    return await driver.execute_command(command, timeout=120.0)


def _out(result: Dict[str, Any]) -> str:
    return "\n".join(x for x in (str(result.get("stdout") or "").strip(), str(result.get("stderr") or "").strip()) if x)


async def _absolute_path(driver: Any, target: str, run_as: Optional[str], login_user: str) -> str:
    """Absolute path of the checkout (a ~/ path for run_as is relative to that user's home)."""
    if target.startswith("/"):
        return target
    result = await _shell(driver, f"cd {shlex.quote(target)} && pwd", run_as, login_user)
    lines = str(result.get("stdout") or "").strip().splitlines()
    return lines[-1] if int(result.get("exit_code") or 0) == 0 and lines and lines[-1].startswith("/") else target


async def checkout_repository(
    driver: Any, remote_url: str, path: str, run_as: Optional[str] = None, user_id: str = "default_user",
) -> Dict[str, Any]:
    try:
        url = github_https_url(remote_url)
        run_as = str(run_as or "").strip() or None
        if run_as and not valid_user(run_as):
            raise ValueError(f"Invalid user name: {run_as!r}")
        target = await _resolve_target(driver, path, run_as)
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}

    login_user = _login_user(driver)
    q = shlex.quote(target)
    state_script = (
        f"P={q}; if [ -d \"$P/.git\" ]; then echo REPO; git -C \"$P\" remote get-url origin 2>/dev/null; "
        f"elif [ -e \"$P\" ] && [ ! -d \"$P\" ]; then echo FILE; "
        f"elif [ -d \"$P\" ] && [ -n \"$(ls -A \"$P\" 2>/dev/null)\" ]; then echo NONEMPTY; "
        f"elif [ -d \"$P\" ]; then echo EMPTY; else echo MISSING; fi"
    )
    state_result = await _shell(driver, state_script, run_as, login_user)
    lines = str(state_result.get("stdout") or "").strip().splitlines()
    state = lines[0].strip() if lines else ""
    if state not in ("REPO", "FILE", "NONEMPTY", "EMPTY", "MISSING"):
        return {"status": "error", "path": target, "error": _out(state_result) or "Could not inspect the target folder."}

    if state == "FILE":
        return {"status": "error", "path": target, "error": "The target path is a file."}
    if state == "REPO":
        origin = lines[1].strip() if len(lines) > 1 else ""
        if repo_key(origin) == repo_key(url):
            return {"status": "exists", "path": await _absolute_path(driver, target, run_as, login_user),
                    "message": "Already checked out here."}
        return {"status": "error", "path": target, "error": f"The folder is another repository (origin: {origin or 'none'})."}

    if state in ("MISSING", "EMPTY"):
        result = await run_github_git(
            driver, f"clone {shlex.quote(url)} {q}", run_as=run_as, user_id=user_id,
        )
        if int(result.get("exit_code") or 0) != 0:
            return {"status": "error", "path": target, "error": _out(result) or "git clone failed", "hint": result.get("hint")}
        return {"status": "cloned", "path": await _absolute_path(driver, target, run_as, login_user)}

    # Non-empty folder: attach it to the repository without touching existing files.
    init = await _shell(
        driver,
        f"cd {q} && git init -q && (git remote add origin {shlex.quote(url)} 2>/dev/null || git remote set-url origin {shlex.quote(url)})",
        run_as, login_user,
    )
    if int(init.get("exit_code") or 0) != 0:
        return {"status": "error", "path": target, "error": _out(init) or "git init failed"}
    fetch = await run_github_git(driver, "fetch origin", cwd=target, run_as=run_as, user_id=user_id)
    if int(fetch.get("exit_code") or 0) != 0:
        return {"status": "error", "path": target, "error": _out(fetch) or "git fetch failed", "hint": fetch.get("hint")}
    head = await run_github_git(driver, "ls-remote --symref origin HEAD", cwd=target, run_as=run_as, user_id=user_id)
    match = re.search(r"ref: refs/heads/(\S+)\s+HEAD", str(head.get("stdout") or ""))
    branch = match.group(1) if match else "main"
    checkout = await _shell(
        driver,
        f"cd {q} && git checkout -q -b {shlex.quote(branch)} --track {shlex.quote('origin/' + branch)}",
        run_as, login_user,
    )
    if int(checkout.get("exit_code") or 0) != 0:
        return {
            "status": "error", "path": target, "branch": branch,
            "error": (_out(checkout) or "git checkout failed")
            + " (files already in the folder conflict with the repository; move them away and retry)",
        }
    return {"status": "initialized", "path": await _absolute_path(driver, target, run_as, login_user), "branch": branch,
            "message": "Existing files were kept; the repository was checked out around them."}
