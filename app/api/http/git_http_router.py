"""
HTTP API Router for Git status, diff, commit, branch, log, push, pull, and remote operations.
"""
import contextvars
import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException, Depends, Request, Query
from pydantic import BaseModel

import re
import shlex
import os
import httpx
from app.core.security.jwt_auth_service import require_authenticated_user
from app.core.security.entitlements import require_plan_feature
from app.container import container
from app.container import get_workspace_manager, get_project_service, get_github_api, container
from fastapi.responses import JSONResponse
from app.services.git.github_api_service import GitHubApiService, GitHubApiError
from app.services.git.github_git_auth import git_auth_env
from app.services.git.github_credentials import fetch_saas_github_token, github_auth_header
from app.tools.tool_github_git import build_remote_command, wrap_run_as
from app.core.security.aes_crypto_service import AESCryptoService
from app.services.workspace.workspace_manager_service import WorkspaceManagerService
from app.services.workspace.workspace_ssh_driver import WorkspaceSSHDriver
from app.services.workspace.workspace_group import WorkspaceGroup
from app.services.git.repository_checkout import checkout_repository, github_https_url
from app.services.git.github_credentials import remember_session_bearer
from app.services.project.project_service import ProjectService
from app.services.git.git_status_service import GitStatusService
from app.services.git.git_diff_service import GitDiffService
from app.services.git.git_commit_service import GitCommitService
from app.services.git.git_branch_service import GitBranchService
from app.services.git.git_log_service import GitLogService

logger = logging.getLogger("runtimeforce.api.http.git")

# Repository selected in the Git panel (a workspace may contain several repositories).
_REPO_LINK: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("rf_git_repo_link", default=None)
REPO_LINK_HEADER = "X-RuntimeForce-Repo-Link"


async def _bind_repo_path(request: Request) -> None:
    value = (request.headers.get(REPO_LINK_HEADER) or "").strip()
    if value and not re.fullmatch(r"[A-Za-z0-9-]{1,64}", value):
        raise HTTPException(status_code=400, detail="Invalid repository link")
    _REPO_LINK.set(value or None)


router = APIRouter(prefix="/api/v1/git", tags=["git"], dependencies=[Depends(_bind_repo_path)])


class RepoScopedDriver:
    """Runs git commands inside a linked repository, as the link's user on the host."""

    def __init__(self, inner: Any, repo_path: str, run_as: Optional[str] = None, link: Optional[dict] = None):
        self.inner = inner
        self.repo_path = repo_path
        self.run_as = run_as or None
        self.link = link
        info = getattr(inner, "workspace_info", None) or {}
        self.login_user = str(info.get("username") or getattr(getattr(inner, "conn", None), "username", "") or "")

    async def execute_command(self, command: str, cwd: Optional[str] = None, **kwargs):
        if self.run_as and self.run_as != self.login_user:
            # git refuses repositories owned by another user ("dubious ownership"): run as the owner.
            script = f"cd {shlex.quote(cwd or self.repo_path)} && {command}"
            kwargs.pop("env", None)
            return await self.inner.execute_command(wrap_run_as(script, self.run_as, self.login_user), **kwargs)
        return await self.inner.execute_command(command, cwd=cwd or self.repo_path, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self.inner, name)


def _is_ssh(driver: Any) -> bool:
    return isinstance(getattr(driver, "inner", driver), WorkspaceSSHDriver)



class CommitPayload(BaseModel):
    message: str
    paths: Optional[List[str]] = None
    project_id: Optional[str] = None

class PushPullPayload(BaseModel):
    project_id: Optional[str] = None
    remote: Optional[str] = "origin"
    branch: Optional[str] = None

async def _is_github_remote(driver: Any, remote: str) -> bool:
    try:
        result = await driver.execute_command(f"git remote get-url {shlex.quote(remote)}")
        url = (result.get("stdout") or "").strip().lower()
        return bool(re.match(r"^(https?://github\.com/|git@github\.com:|ssh://git@github\.com/)", url))
    except Exception:
        return False


def _resolve_project(project_id: Optional[str], user_id: str, project_service: ProjectService):
    active_project = project_service.get_active_project(user_id)
    target_id = project_id or (active_project.get("id") if active_project else None)
    if not target_id:
        raise HTTPException(status_code=404, detail="No project selected")
    project = project_service.repo.get_project(target_id, user_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return target_id, project


async def _get_project_driver(project_id: Optional[str], user_id: str, workspace_manager: WorkspaceManagerService, project_service: ProjectService):
    target_id, project = _resolve_project(project_id, user_id, project_service)
    link_id = _REPO_LINK.get()
    if link_id:
        link = container.project_repository_repo.get_link(link_id, user_id, target_id)
        if not link:
            raise HTTPException(status_code=404, detail="Repository link not found in this project")
        driver = await workspace_manager.get_project_workspace_driver(user_id, target_id, link["workspace_id"])
        if not driver:
            raise HTTPException(status_code=404, detail="The repository's workspace is no longer in this project")
        return RepoScopedDriver(driver, link["path"], link.get("run_as"), link), target_id, project
    driver = await workspace_manager.get_driver_for_project(user_id, target_id)
    if not driver:
        raise HTTPException(status_code=404, detail="No workspace connected to this project")
    if isinstance(driver, WorkspaceGroup):
        driver = driver.primary  # no repository selected: the primary workspace root
    return driver, target_id, project


def _validate_project_remote_url(url: str) -> str:
    value = (url or "").strip()
    if not value:
        return ""
    allowed = (
        value.startswith("https://github.com/")
        or value.startswith("git@github.com:")
        or value.startswith("ssh://git@github.com/")
    )
    if not allowed or any(char in value for char in (" ", "\n", "\r", ";", "|", "&")):
        raise HTTPException(status_code=400, detail="Project GitHub remote must be a valid GitHub clone URL")
    return value


async def _ensure_project_remote(driver: Any, project: dict, remote: str) -> None:
    # The selected GitHub repository is stored per project. Keep origin in
    # that project's own workspace aligned with its project settings.
    if remote != "origin":
        return
    link = getattr(driver, "link", None)
    configured_url = _validate_project_remote_url((link or {}).get("remote_url") or project.get("github_remote_url") or "")
    if not configured_url:
        return
    current = await driver.execute_command("git remote get-url origin")
    current_url = (current.get("stdout") or "").strip()
    if current.get("exit_code") == 0:
        if _same_github_repo(current_url, configured_url):
            # HTTPS works on SSH hosts too (the connected account's token is sent over stdin);
            # an existing git@github.com origin keeps using the host's SSH key.
            return
        command = f"git remote set-url origin {shlex.quote(configured_url)}"
    else:
        command = f"git remote add origin {shlex.quote(configured_url)}"
    result = await driver.execute_command(command)
    if result.get("exit_code") != 0:
        detail = (result.get("stderr") or result.get("stdout") or "Could not configure project GitHub remote").strip()
        raise HTTPException(status_code=400, detail=detail)


def _link_view(link: dict, workspaces: Dict[str, dict]) -> dict:
    ws = workspaces.get(link.get("workspace_id")) or {}
    match = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", str(link.get("remote_url") or ""))
    owner, name = (match.group(1), match.group(2)) if match else ("", str(link.get("remote_url") or ""))
    return {
        "id": link.get("id"),
        "remote_url": link.get("remote_url"),
        "repository": name,
        "full_name": f"{owner}/{name}" if owner else name,
        "workspace_id": link.get("workspace_id"),
        "workspace_name": ws.get("name") or ws.get("host") or ws.get("path") or "",
        "workspace_type": str(ws.get("type") or "local").lower(),
        "path": link.get("path"),
        "run_as": link.get("run_as"),
    }


def _project_links(user_id: str, project_id: str) -> List[dict]:
    """Linked repositories of this project only (workspaces of other projects never appear)."""
    workspaces = {w["id"]: w for w in (container.workspace_repo.get_all_workspaces(user_id, project_id) or [])}
    links = container.project_repository_repo.list_links(user_id, project_id)
    return [_link_view(link, workspaces) for link in links if link.get("workspace_id") in workspaces]


def _github_repo_key(url: str) -> str:
    url = str(url or "").strip().lower()
    for prefix in ("https://github.com/", "http://github.com/", "git@github.com:", "ssh://git@github.com/"):
        if url.startswith(prefix):
            url = url[len(prefix):]
            break
    else:
        return url
    return url.removesuffix("/").removesuffix(".git")


def _same_github_repo(a: str, b: str) -> bool:
    return bool(a) and bool(b) and _github_repo_key(a) == _github_repo_key(b)


async def _github_token_for(request: Request, project: dict, user_id: str) -> Optional[str]:
    pat_enc = project.get("github_pat_enc")
    if pat_enc:
        try:
            return AESCryptoService.decrypt(pat_enc)
        except Exception:
            pass
    return await fetch_saas_github_token(request.headers.get("Authorization", ""))


async def _run_remote_git(driver: Any, git_tokens: List[str], token: Optional[str]) -> dict:
    """push/pull with the connected GitHub account, in local and SSH workspaces alike."""
    if _is_ssh(driver):
        inner = getattr(driver, "inner", driver)
        login_user = str((getattr(inner, "workspace_info", None) or {}).get("username") or getattr(getattr(inner, "conn", None), "username", ""))
        header = github_auth_header(token) if token else None
        command = build_remote_command(
            git_tokens, getattr(driver, "repo_path", None), getattr(driver, "run_as", None), login_user, with_auth=bool(header),
        )
        # The command already switches user and directory: run it unscoped.
        result = await inner.execute_command(command, timeout=300.0, stdin_data=(header + "\n") if header else None)
        secrets = [token or "", header or ""]
    else:
        command = "git " + " ".join(shlex.quote(t) for t in git_tokens)
        env = git_auth_env(token) if token else {"GIT_TERMINAL_PROMPT": "0"}
        result = await driver.execute_command(command, timeout=300.0, env=env)
        secrets = [token or ""]
    for key in ("stdout", "stderr"):
        text = str(result.get(key) or "")
        for secret in secrets:
            if secret:
                text = text.replace(secret, "***")
        result[key] = text
    return result


async def _current_branch(driver: Any, fallback: str) -> str:
    result = await driver.execute_command("git branch --show-current")
    branch = (result.get("stdout") or "").strip()
    return branch if result.get("exit_code") == 0 and branch else fallback


@router.get("/status")
async def git_status(
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service),
):
    try:
        driver, target_id, _ = await _get_project_driver(project_id, user_id, workspace_manager, project_service)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {"is_repo": False, "entries": [], "workspace_connected": False}
        raise
    inner = getattr(driver, "inner", driver)
    link = getattr(driver, "link", None)
    base = {
        "root": getattr(inner, "root", None),
        "repo_path": getattr(driver, "repo_path", None),
        "link_id": (link or {}).get("id"),
        "links": _project_links(user_id, target_id),
    }
    if not await GitStatusService.is_repo(driver):
        return {"is_repo": False, "entries": [], **base}
    entries = await GitStatusService.status(driver)
    return {"is_repo": True, "entries": entries, **base}

@router.post("/init")
async def git_init(
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service),
):
    driver, _, project = await _get_project_driver(project_id, user_id, workspace_manager, project_service)
    result = await GitCommitService.init_repo(driver)
    if result.get("success"):
        await _ensure_project_remote(driver, project, "origin")
    return result

@router.get("/diff")
async def git_diff(
    path: Optional[str] = None,
    staged: bool = False,
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service),
):
    try:
        driver, _, _ = await _get_project_driver(project_id, user_id, workspace_manager, project_service)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {"is_repo": False, "diff": ""}
        raise
    if not driver or not await GitStatusService.is_repo(driver):
        return {"is_repo": False, "diff": ""}
    diff_text = await GitDiffService.diff(driver, path=path, staged=staged)
    return {"is_repo": True, "diff": diff_text}

@router.post("/commit")
async def git_commit(
    payload: CommitPayload,
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service),
):
    driver, _, _ = await _get_project_driver(payload.project_id, user_id, workspace_manager, project_service)
    if not driver or not await GitStatusService.is_repo(driver):
        raise HTTPException(status_code=400, detail="Not a git repository")
    return await GitCommitService.commit(driver, message=payload.message, paths=payload.paths)

@router.post("/push")
async def git_push(
    payload: PushPullPayload,
    request: Request,
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service)
):
    driver, target_project_id, active_proj = await _get_project_driver(payload.project_id, user_id, workspace_manager, project_service)
    remote = payload.remote or "origin"
    await _ensure_project_remote(driver, active_proj, remote)
    branch_fallback = active_proj.get("git_branch_main") or "main"
    branch = payload.branch or await _current_branch(driver, branch_fallback)
    if not re.match(r"^[A-Za-z0-9._/-]{1,200}$", remote) or not re.match(r"^[A-Za-z0-9._/-]{1,200}$", branch):
        raise HTTPException(status_code=400, detail="Invalid remote or branch name")

    token = await _github_token_for(request, active_proj, user_id) if await _is_github_remote(driver, remote) else None
    res = await _run_remote_git(driver, ["push", remote, branch], token)
    return {
        "success": res.get("exit_code") == 0,
        "stdout": res.get("stdout", ""),
        "stderr": res.get("stderr", ""),
        "branch": branch,
        "remote": remote
    }

@router.post("/pull")
async def git_pull(
    payload: PushPullPayload,
    request: Request,
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service)
):
    driver, target_project_id, active_proj = await _get_project_driver(payload.project_id, user_id, workspace_manager, project_service)
    remote = payload.remote or "origin"
    await _ensure_project_remote(driver, active_proj, remote)
    branch_fallback = active_proj.get("git_branch_main") or "main"
    branch = payload.branch or await _current_branch(driver, branch_fallback)
    if not re.match(r"^[A-Za-z0-9._/-]{1,200}$", remote) or not re.match(r"^[A-Za-z0-9._/-]{1,200}$", branch):
        raise HTTPException(status_code=400, detail="Invalid remote or branch name")


    token = await _github_token_for(request, active_proj, user_id) if await _is_github_remote(driver, remote) else None
    res = await _run_remote_git(driver, ["pull", remote, branch], token)
    return {
        "success": res.get("exit_code") == 0,
        "stdout": res.get("stdout", ""),
        "stderr": res.get("stderr", ""),
        "branch": branch,
        "remote": remote
    }

@router.get("/log")
async def git_log(
    n: int = 10,
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service),
):
    try:
        driver, _, _ = await _get_project_driver(project_id, user_id, workspace_manager, project_service)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {"is_repo": False, "commits": []}
        raise
    if not driver or not await GitStatusService.is_repo(driver):
        return {"is_repo": False, "commits": []}
    commits = await GitLogService.log(driver, n=n)
    return {"is_repo": True, "commits": commits}

@router.get("/branches")
async def git_branches(
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service),
):
    try:
        driver, _, _ = await _get_project_driver(project_id, user_id, workspace_manager, project_service)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {"is_repo": False, "branches": []}
        raise
    if not driver or not await GitStatusService.is_repo(driver):
        return {"is_repo": False, "branches": []}
    branches = await GitBranchService.branches(driver)
    return {"is_repo": True, "branches": branches}

async def _get_github_token_and_project(
    project_id: Optional[str],
    user_id: str,
    project_service: ProjectService,
    request: Request,
) -> str:
    target_project_id, project = _resolve_project(project_id, user_id, project_service)

    pat_enc = project.get("github_pat_enc")
    if pat_enc:
        try:
            decrypted_pat = AESCryptoService.decrypt(pat_enc)
            if decrypted_pat:
                return decrypted_pat
        except Exception:
            logger.warning("Could not decrypt project GitHub token for project %s", target_project_id)

    token = await fetch_saas_github_token(request.headers.get("Authorization", ""))
    if token:
        return token

    raise HTTPException(status_code=409, detail={"error": "github_not_connected"})

@router.post("/github/checkout")
async def checkout_github_repository(
    request: Request,
    payload: dict,
    user_id: str = Depends(require_plan_feature("git")),
    workspace_manager: WorkspaceManagerService = Depends(get_workspace_manager),
    project_service: ProjectService = Depends(get_project_service),
):
    """Check the project's GitHub repository out into chosen folders of its workspaces."""
    target_id, project = _resolve_project(payload.get("project_id"), user_id, project_service)
    remote_url = (payload.get("remote_url") or project.get("github_remote_url") or "").strip()
    if not remote_url:
        raise HTTPException(status_code=400, detail="Select a GitHub repository first")
    targets = payload.get("targets") or []
    if not isinstance(targets, list) or not targets:
        raise HTTPException(status_code=400, detail="Choose at least one workspace folder")
    remember_session_bearer(user_id, request.headers.get("Authorization", ""))

    results = []
    for target in targets[:10]:
        target = target if isinstance(target, dict) else {}
        workspace_id = str(target.get("workspace_id") or "")
        entry = {"workspace_id": workspace_id}
        driver = await workspace_manager.get_project_workspace_driver(user_id, target_id, workspace_id)
        if not driver:
            results.append({**entry, "status": "error", "error": "Workspace not found in this project"})
            continue
        info = getattr(driver, "workspace_info", None) or {}
        if str(info.get("type") or "").lower() == "ssh" and not await _ssh_allowed(request):
            results.append({**entry, "status": "error", "error": "SSH workspaces are not enabled for this plan"})
            continue
        approval = getattr(driver, "command_approval_service", None)
        try:
            # The user started this exact operation from Project Settings.
            if approval is not None:
                with approval.context(preapproved_action=True):
                    result = await checkout_repository(
                        driver, remote_url, target.get("path"), target.get("run_as"), user_id,
                    )
            else:
                result = await checkout_repository(driver, remote_url, target.get("path"), target.get("run_as"), user_id)
        except Exception as exc:
            logger.error("Checkout failed in workspace %s: %s", workspace_id, exc)
            result = {"status": "error", "error": str(exc) or exc.__class__.__name__}
        logger.info("Repository checkout: workspace=%s path=%s status=%s", workspace_id, result.get("path"), result.get("status"))
        if result.get("status") in ("cloned", "initialized", "exists") and result.get("path"):
            result["link_id"] = container.project_repository_repo.upsert_link(
                user_id, target_id, github_https_url(remote_url), workspace_id, result["path"],
                (str(target.get("run_as") or "").strip() or None),
            )
        results.append({**entry, **result})
    return {"results": results, "links": _project_links(user_id, target_id)}


@router.get("/repositories")
async def list_linked_repositories(
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("git")),
    project_service: ProjectService = Depends(get_project_service),
):
    target_id, _ = _resolve_project(project_id, user_id, project_service)
    return {"links": _project_links(user_id, target_id)}


@router.delete("/repositories/{link_id}")
async def unlink_repository(
    link_id: str,
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("git")),
    project_service: ProjectService = Depends(get_project_service),
):
    """Forget a link; the checked-out files stay where they are."""
    target_id, _ = _resolve_project(project_id, user_id, project_service)
    if not container.project_repository_repo.delete_link(link_id, user_id, target_id):
        raise HTTPException(status_code=404, detail="Repository link not found in this project")
    return {"status": "unlinked", "links": _project_links(user_id, target_id)}


async def _ssh_allowed(request: Request) -> bool:
    from app.api.http.workspace_http_router import _verified_entitlements

    entitlements = await _verified_entitlements(request)
    return (entitlements.get("features") or {}).get("ssh") is True


@router.get("/github/repos")
async def list_github_repos(
    request: Request,
    project_id: Optional[str] = None,
    user_id: str = Depends(require_plan_feature("git")),
    project_service: ProjectService = Depends(get_project_service),
    github_api: GitHubApiService = Depends(get_github_api)
):
    try:
        token = await _get_github_token_and_project(project_id, user_id, project_service, request)
        repos = await github_api.list_repos(token)
        return {"repos": repos}
    except GitHubApiError as e:
        status_map = {
            "github_token_invalid": 401,
            "github_rate_limited": 429,
            "github_not_found": 404,
            "invalid_repo_name": 400,
            "github_unavailable": 502
        }
        status_code = status_map.get(e.code, 500)
        return JSONResponse(status_code=status_code, content={"error": e.code})
    except HTTPException as he:
        if he.status_code == 409:
            return JSONResponse(status_code=409, content={"error": "github_not_connected"})
        raise he

@router.get("/github/repos/{owner}/{repo}/branches")
async def list_github_branches(
    owner: str,
    repo: str,
    request: Request,
    project_id: Optional[str] = None,
    user_id: str = Depends(require_plan_feature("git")),
    project_service: ProjectService = Depends(get_project_service),
    github_api: GitHubApiService = Depends(get_github_api)
):
    try:
        token = await _get_github_token_and_project(project_id, user_id, project_service, request)
        result = await github_api.list_branches(token, owner, repo)
        return result
    except GitHubApiError as e:
        status_map = {
            "github_token_invalid": 401,
            "github_rate_limited": 429,
            "github_not_found": 404,
            "invalid_repo_name": 400,
            "github_unavailable": 502
        }
        status_code = status_map.get(e.code, 500)
        return JSONResponse(status_code=status_code, content={"error": e.code})
    except HTTPException as he:
        if he.status_code == 409:
            return JSONResponse(status_code=409, content={"error": "github_not_connected"})
        raise he
