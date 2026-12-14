"""
github_git tool: clone / fetch / pull / push / ls-remote against GitHub with the account
connected in RuntimeForce, in any workspace (local or SSH) and optionally as another user.

The token never appears in a command line, a file or the model context:
- SSH workspaces: the auth header is sent over the command's stdin and exported inside the
  shell that runs git (also across `su - USER -c` / `sudo -u USER`).
- Local workspaces: the header is passed in the process environment.
Git reads it from GIT_CONFIG_* for https://github.com/ only, so it cannot leak to other hosts,
and it is not stored in .git/config.
"""
from __future__ import annotations

import shlex
from typing import Any, Dict, List, Optional

from app.services.git.github_credentials import get_github_token, github_auth_header

ALLOWED_SUBCOMMANDS = {"clone", "fetch", "pull", "push", "ls-remote"}
# Options that run programs or change git config could exfiltrate the header.
FORBIDDEN_OPTIONS = ("-c", "--config", "--config-env", "--upload-pack", "--receive-pack", "--exec")
UPLOAD_PACK_SHORT = {"clone", "fetch", "ls-remote"}  # here "-u" means --upload-pack
GIT_ENV_KEYS = ("GIT_TERMINAL_PROMPT", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")
_USER_PATTERN_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def _error(message: str) -> Dict[str, Any]:
    return {"success": False, "exit_code": 2, "stdout": "", "stderr": message}


def parse_git_args(args: str) -> List[str]:
    try:
        tokens = shlex.split(str(args or ""))
    except ValueError as exc:
        raise ValueError(f"Cannot parse git arguments: {exc}")
    if tokens and tokens[0] == "git":
        tokens = tokens[1:]
    if not tokens or tokens[0] not in ALLOWED_SUBCOMMANDS:
        raise ValueError(f"github_git supports: {', '.join(sorted(ALLOWED_SUBCOMMANDS))}. Use execute_command for other git commands.")
    for token in tokens[1:]:
        name = token.split("=", 1)[0]
        if name in FORBIDDEN_OPTIONS or (token.startswith("-c") and not token.startswith("--")):
            raise ValueError(f"Option '{token}' is not allowed in github_git.")
        if tokens[0] in UPLOAD_PACK_SHORT and (token == "-u" or (token.startswith("-u") and not token.startswith("--"))):
            raise ValueError("Option '-u' (--upload-pack) is not allowed in github_git.")
    return tokens


def valid_user(user: str) -> bool:
    return bool(user) and user[0] not in "-." and set(user) <= _USER_PATTERN_CHARS


def build_remote_command(
    git_tokens: List[str], cwd: Optional[str], run_as: Optional[str], login_user: str, with_auth: bool
) -> str:
    """Shell command for an SSH workspace; the auth header (if any) is read from stdin."""
    git_cmd = "git " + " ".join(shlex.quote(t) for t in git_tokens)
    steps = []
    if with_auth:
        steps.append(
            "IFS= read -r RF_GH_AUTH && export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 "
            "GIT_CONFIG_KEY_0=http.https://github.com/.extraheader GIT_CONFIG_VALUE_0=\"$RF_GH_AUTH\" "
            "&& unset RF_GH_AUTH"
        )
    else:
        steps.append("export GIT_TERMINAL_PROMPT=0")
    if cwd:
        steps.append(f"cd {shlex.quote(cwd)}")
    steps.append(git_cmd)
    return wrap_run_as(" && ".join(steps), run_as, login_user)


def wrap_run_as(script: str, run_as: Optional[str], login_user: str) -> str:
    """Run a shell script as another user on the host (su from root, sudo -n otherwise)."""
    if run_as and run_as != login_user:
        if login_user == "root":
            return f"su - {run_as} -c {shlex.quote(script)}"
        return f"sudo -n -u {run_as} -H bash -c {shlex.quote(script)}"
    return f"bash -c {shlex.quote(script)}"


def _scrub(text: str, secrets: List[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


async def run_github_git(
    driver: Any,
    args: str,
    cwd: Optional[str] = None,
    run_as: Optional[str] = None,
    user_id: str = "default_user",
) -> Dict[str, Any]:
    try:
        tokens = parse_git_args(args)
    except ValueError as exc:
        return _error(str(exc))
    run_as = str(run_as or "").strip() or None
    if run_as and not valid_user(run_as):
        return _error(f"Invalid user name: {run_as!r}")

    info = getattr(driver, "workspace_info", None) or {}
    token = await get_github_token(user_id, info.get("project_id"))
    header = github_auth_header(token) if token else None
    secrets = [token or "", header or ""]

    conn = getattr(driver, "conn", None)
    if conn is not None:
        login_user = str(info.get("username") or getattr(conn, "username", "") or "")
        command = build_remote_command(tokens, cwd, run_as, login_user, with_auth=bool(header))
        result = await driver.execute_command(
            command, timeout=600.0, stdin_data=(header + "\n") if header else None,
        )
    else:
        git_cmd = "git " + " ".join(shlex.quote(t) for t in tokens)
        env = {"GIT_TERMINAL_PROMPT": "0"}
        if header:
            env.update({
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": header,
            })
        if run_as:
            git_cmd = (
                f"sudo -n --preserve-env={','.join(GIT_ENV_KEYS)} -u {run_as} -H "
                + git_cmd
            )
        result = await driver.execute_command(git_cmd, cwd=cwd, timeout=600.0, env=env)

    result = dict(result or {})
    result["stdout"] = _scrub(str(result.get("stdout") or ""), secrets)
    result["stderr"] = _scrub(str(result.get("stderr") or ""), secrets)
    result["github_auth"] = "connected account" if header else "none (GitHub is not connected in RuntimeForce)"
    if not header and int(result.get("exit_code") or 0) != 0:
        result["hint"] = (
            "No GitHub credentials available. Ask the user to connect GitHub in Project Settings → "
            "Git & GitHub (or set a project token); do not ask for a password in chat."
        )
    return result
