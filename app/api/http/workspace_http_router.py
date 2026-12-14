"""
HTTP API Router for Workspaces, File Tree Children, File Operations, and Shell Command Execution.
"""
import asyncio
import logging
import uuid
import getpass
import os
import socket
from fastapi import APIRouter, Query, HTTPException, Depends, Request
from typing import Optional
from pydantic import BaseModel
from app.container import container
from app.core.security.jwt_auth_service import require_authenticated_user
from app.core.security.entitlements import require_plan_feature
from app.services.workspace.workspace_tree_service import WorkspaceTreeService
from app.services.workspace.workspace_file_service import WorkspaceFileService
from app.services.ssh.ssh_connection_pool import SSHConnection
from app.services.workspace.workspace_group import WorkspaceGroup
from app.core.security.aes_crypto_service import AESCryptoService

logger = logging.getLogger("runtimeforce.workspace_http")
router = APIRouter(prefix="/api/v1/workspaces", tags=["Workspaces"])

class ExecuteCommandPayload(BaseModel):
    command: str
    cwd: Optional[str] = None
    password: Optional[str] = None
    project_id: Optional[str] = None
    session_id: Optional[str] = None
    workspace_id: Optional[str] = None

SECRET_FIELDS = ("password_enc",)


def _public_workspace(ws: Optional[dict]) -> Optional[dict]:
    if not ws:
        return ws
    public = {k: v for k, v in ws.items() if k not in SECRET_FIELDS}
    public["has_password"] = bool(ws.get("password_enc"))
    public["has_key"] = bool(ws.get("key_id"))
    return public


def _get_active_project_id(user_id: str) -> str:
    active_proj = container.project_repo.get_active_project(user_id)
    return active_proj.get("id", "") if active_proj else ""

async def _verified_entitlements(request: Request):
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    token = token or request.cookies.get("access_token", "").strip() or request.cookies.get("jwt_token", "").strip()
    entitlements = await container.license_service.get_entitlements(token)
    if not entitlements.get("valid"):
        raise HTTPException(status_code=403, detail="Account entitlements could not be verified")
    return entitlements


async def _ensure_ssh_workspace_allowed(user_id: str, project_id: str, request: Request):
    workspace = container.workspace_repo.get_workspace_by_project_id(project_id, user_id)
    is_ssh = bool(workspace and str(workspace.get("type") or "").lower() == "ssh")
    if not workspace:
        project = container.project_repo.get_project(project_id, user_id)
        is_ssh = bool(project and (project.get("ssh_host") or "").strip())
    if not is_ssh:
        return
    entitlements = await _verified_entitlements(request)
    features = entitlements.get("features") or {}
    if features.get("ssh") is not True:
        raise HTTPException(status_code=403, detail="SSH workspaces are not enabled for this plan")


async def _resolve_request_driver(
    user_id: str, project_id: str, request: Request, workspace_id: Optional[str] = None
):
    """Driver for an HTTP request: a specific project workspace, or the project's primary one."""
    manager = container.workspace_manager_service
    if workspace_id:
        ws = container.workspace_repo.get_workspace_by_id(workspace_id, user_id)
        if not ws or ws.get("project_id") != project_id:
            raise HTTPException(status_code=404, detail="Workspace not found in this project")
        if str(ws.get("type") or "").lower() == "ssh":
            entitlements = await _verified_entitlements(request)
            if (entitlements.get("features") or {}).get("ssh") is not True:
                raise HTTPException(status_code=403, detail="SSH workspaces are not enabled for this plan")
        return await manager.get_project_workspace_driver(user_id, project_id, workspace_id)
    await _ensure_ssh_workspace_allowed(user_id, project_id, request)
    driver = await manager.get_driver_for_project(user_id, project_id)
    return driver.primary if isinstance(driver, WorkspaceGroup) else driver


def _driver_workspace_id(driver) -> Optional[str]:
    return (getattr(driver, "workspace_info", None) or {}).get("id")


def _count_unique_ssh_hosts(user_id: str, exclude_workspace_id: Optional[str] = None):
    hosts = set()
    for project in container.project_repo.list_projects(user_id):
        project_id = project.get("id")
        legacy_host = str(project.get("ssh_host") or "").strip().lower()
        if legacy_host:
            hosts.add((legacy_host, int(project.get("ssh_port") or 22)))
        if not project_id:
            continue
        for workspace in container.workspace_repo.get_all_workspaces(user_id, project_id):
            if str(workspace.get("type") or "").lower() != "ssh":
                continue
            if exclude_workspace_id and workspace.get("id") == exclude_workspace_id:
                continue
            host = str(workspace.get("host") or "").strip().lower()
            if host:
                hosts.add((host, int(workspace.get("port") or 22)))
    return hosts


@router.get("")
async def list_workspaces(
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_authenticated_user)
):
    try:
        target_project_id = project_id or _get_active_project_id(user_id)
        if not target_project_id:
            return {"workspaces": []}
        workspaces = container.workspace_repo.get_all_workspaces(user_id=user_id, project_id=target_project_id)
        return {"workspaces": [_public_workspace(w) for w in workspaces]}
    except Exception as e:
        logger.error(f"Error listing workspaces: {e}")
        return {"workspaces": []}

@router.get("/active")
async def get_active_workspace(
    project_id: Optional[str] = Query(None),
    user_id: str = Depends(require_authenticated_user)
):
    try:
        target_project_id = project_id or _get_active_project_id(user_id)
        if not target_project_id:
            return {"active": None}
        ws = container.workspace_repo.get_workspace_by_project_id(target_project_id, user_id)
        return {"active": _public_workspace(ws)}
    except Exception as e:
        logger.error(f"Error getting active workspace: {e}")
        return {"active": None}

@router.get("/tree")
async def get_workspace_tree(
    request: Request,
    project_id: Optional[str] = Query(None),
    path: Optional[str] = Query(None),
    workspace_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("editor"))
):
    try:
        target_project_id = project_id or _get_active_project_id(user_id)
        driver = await _resolve_request_driver(user_id, target_project_id, request, workspace_id)
        if not driver:
            logger.error(f"No workspace driver found for project {target_project_id}")
            return {"tree": None}
        ensure_ready = getattr(driver, "ensure_ready", None)
        if ensure_ready and not path:
            await ensure_ready()
        target_path = path or getattr(driver, "root", "/")
        logger.info(f"Getting tree for path: {target_path}, driver type: {type(driver).__name__}")
        tree = await WorkspaceTreeService.get_tree(driver, target_path)
        logger.info(f"Tree retrieved successfully: {len(tree) if tree else 0} entries")
        return {"tree": tree, "workspace_id": _driver_workspace_id(driver)}
    except FileNotFoundError as e:
        logger.error(f"Workspace path not found: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        logger.error(f"Workspace permission denied: {e}")
        raise HTTPException(status_code=403, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting workspace tree: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/tree/children")
async def get_workspace_tree_children(
    request: Request,
    path: str = Query(...),
    project_id: Optional[str] = Query(None),
    workspace_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("editor"))
):
    try:
        target_project_id = project_id or _get_active_project_id(user_id)
        driver = await _resolve_request_driver(user_id, target_project_id, request, workspace_id)
        if not driver:
            logger.error(f"No workspace driver found for project {target_project_id}")
            return {"path": path, "children": []}
        logger.info(f"Getting tree children for path: {path}, driver type: {type(driver).__name__}")
        res = await WorkspaceTreeService.get_tree_children(driver, path)
        logger.info(f"Tree children retrieved successfully: {len(res.get('children', []))} entries")
        return res
    except FileNotFoundError as e:
        logger.error(f"Workspace path not found: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        logger.error(f"Workspace permission denied: {e}")
        raise HTTPException(status_code=403, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting tree children for path {path}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/environment")
async def get_local_environment(user_id: str = Depends(require_authenticated_user)):
    """Return the OS identity of the machine running this local IDE process."""
    try:
        username = getpass.getuser()
    except Exception:
        username = os.environ.get("USER") or os.environ.get("USERNAME") or "user"
    return {
        "username": username,
        "hostname": socket.gethostname() or "localhost",
        "home": os.path.expanduser("~"),
        "cwd": os.getcwd(),
    }


@router.get("/identity")
async def get_workspace_identity(
    request: Request,
    project_id: Optional[str] = Query(None),
    workspace_id: Optional[str] = Query(None),
    user_id: str = Depends(require_authenticated_user)
):
    """Who and where commands of the terminal run: user, host, root and home of the workspace."""
    target_project_id = project_id or _get_active_project_id(user_id)
    try:
        driver = await _resolve_request_driver(user_id, target_project_id, request, workspace_id)
    except HTTPException as exc:
        return {"connected": False, "error": exc.detail}
    if not driver:
        return {"connected": False}
    info = getattr(driver, "workspace_info", None) or {}
    ws_type = str(info.get("type") or "local").lower()
    identity = {
        "connected": True,
        "workspace_id": info.get("id"),
        "name": info.get("name"),
        "type": ws_type,
    }
    if ws_type == "ssh":
        conn = getattr(driver, "conn", None)
        identity.update({
            "username": info.get("username") or getattr(conn, "username", ""),
            "hostname": info.get("host") or getattr(conn, "host", ""),
        })
        try:
            ensure_ready = getattr(driver, "ensure_ready", None)
            if ensure_ready:
                await asyncio.wait_for(ensure_ready(), timeout=15.0)
        except Exception as exc:
            identity["error"] = str(exc) or exc.__class__.__name__
        identity["root"] = getattr(driver, "root", None) or info.get("path") or "~"
        identity["home"] = getattr(driver, "_home", None)
    else:
        try:
            username = getpass.getuser()
        except Exception:
            username = os.environ.get("USER") or "user"
        identity.update({
            "username": username,
            "hostname": socket.gethostname() or "localhost",
            "root": getattr(driver, "root", None) or info.get("path") or os.path.expanduser("~"),
            "home": os.path.expanduser("~"),
        })
    return identity


@router.get("/file")
async def read_workspace_file(
    request: Request,
    path: str = Query(...),
    project_id: Optional[str] = Query(None),
    workspace_id: Optional[str] = Query(None),
    user_id: str = Depends(require_plan_feature("editor"))
):
    try:
        target_project_id = project_id or _get_active_project_id(user_id)
        driver = await _resolve_request_driver(user_id, target_project_id, request, workspace_id)
        if not driver:
            raise HTTPException(status_code=404, detail="No workspace connected for this project")
        content = await WorkspaceFileService.read_file(driver, path)
        return {"path": path, "content": content}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error reading file {path}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/file")
async def save_workspace_file(
    payload: dict,
    request: Request,
    user_id: str = Depends(require_plan_feature("editor"))
):
    try:
        path = payload.get("path")
        content = payload.get("content", "")
        project_id = payload.get("project_id") or _get_active_project_id(user_id)
        if not path:
            raise HTTPException(status_code=400, detail="File path is required")
        driver = await _resolve_request_driver(user_id, project_id, request, payload.get("workspace_id"))
        if not driver:
            raise HTTPException(status_code=404, detail="No workspace connected for this project")
        await WorkspaceFileService.write_file(driver, path, content)
        return {"status": "success", "path": path}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error writing file: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/execute")
async def execute_command(
    payload: ExecuteCommandPayload,
    request: Request,
    user_id: str = Depends(require_plan_feature("terminal"))
):
    try:
        target_project_id = payload.project_id or _get_active_project_id(user_id)
        driver = await _resolve_request_driver(user_id, target_project_id, request, payload.workspace_id)
        if not driver:
            raise HTTPException(status_code=404, detail="No workspace connected for this project")
        with container.command_approval_service.context(session_id=payload.session_id or "", project_id=target_project_id):
            res = await driver.execute_command(payload.command, cwd=payload.cwd, password=payload.password)
        return res
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error executing command '{payload.command}': {e}")
        raise HTTPException(status_code=500, detail=str(e))

WORKSPACE_TEST_TIMEOUT_SECONDS = 20.0


@router.post("/{workspace_id}/test")
async def test_workspace_connection(
    workspace_id: str,
    request: Request,
    user_id: str = Depends(require_authenticated_user)
):
    """Verify that a workspace is reachable and its root directory is listable."""
    ws = container.workspace_repo.get_workspace_by_id(workspace_id, user_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")

    ws_type = str(ws.get("type") or "local").lower()
    if ws_type == "ssh":
        entitlements = await _verified_entitlements(request)
        if (entitlements.get("features") or {}).get("ssh") is not True:
            raise HTTPException(status_code=403, detail="SSH workspaces are not enabled for this plan")

    # Always test with fresh credentials and a fresh driver.
    container.workspace_manager_service.invalidate_driver(workspace_id)
    try:
        driver = await container.workspace_manager_service.get_driver_by_workspace_id(workspace_id, user_id)
        if not driver:
            return {"status": "error", "message": f"Unsupported workspace type: {ws_type}"}

        async def _probe():
            ensure_ready = getattr(driver, "ensure_ready", None)
            if ensure_ready:
                await ensure_ready()
            elif not await driver.is_healthy():
                raise FileNotFoundError(f"Workspace directory does not exist: {getattr(driver, 'root', ws.get('path'))}")
            root = getattr(driver, "root", None) or ws.get("path") or "~"
            entries = await driver.list_dir(root)
            return getattr(driver, "root", root), len(entries)

        root, count = await asyncio.wait_for(_probe(), timeout=WORKSPACE_TEST_TIMEOUT_SECONDS)
        target = f"{ws.get('username') or ws.get('ssh_user') or ''}@{ws.get('host') or ws.get('ssh_host') or ''}" if ws_type == "ssh" else "local"
        logger.info(f"Workspace test succeeded: id={workspace_id} type={ws_type} root={root} entries={count}")
        return {
            "status": "success",
            "type": ws_type,
            "target": target,
            "root": root,
            "entries": count,
            "message": f"Connected ({ws_type}), {count} entries in {root}",
        }
    except asyncio.TimeoutError:
        logger.warning(f"Workspace test timed out: id={workspace_id}")
        return {"status": "error", "message": f"Timed out after {int(WORKSPACE_TEST_TIMEOUT_SECONDS)}s"}
    except Exception as e:
        logger.warning(f"Workspace test failed: id={workspace_id} type={ws_type}: {e}")
        return {"status": "error", "message": str(e) or e.__class__.__name__}


@router.post("/{workspace_id}/activate")
async def activate_workspace_by_path_id(
    workspace_id: str,
    user_id: str = Depends(require_authenticated_user)
):
    try:
        container.workspace_repo.set_active_workspace(workspace_id, user_id)
        return {"status": "activated", "workspace_id": workspace_id}
    except Exception as e:
        logger.error(f"Error activating workspace {workspace_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/activate")
async def activate_workspace_payload(
    payload: dict,
    user_id: str = Depends(require_authenticated_user)
):
    try:
        ws_id = payload.get("workspace_id") or payload.get("id")
        if ws_id:
            container.workspace_repo.set_active_workspace(ws_id, user_id)
        return {"status": "activated", "workspace_id": ws_id}
    except Exception as e:
        logger.error(f"Error activating workspace: {e}")
        raise HTTPException(status_code=500, detail=str(e))

SSH_CREATE_TEST_TIMEOUT_SECONDS = 15.0


async def _prepare_ssh_credentials(payload: dict, user_id: str, existing: Optional[dict] = None) -> None:
    """Replace plaintext SSH secrets in the payload with stored encrypted references.
    The connection is verified first so a workspace is never saved with unusable credentials."""
    password = str(payload.pop("password", "") or "")
    private_key = str(payload.pop("private_key", "") or "").strip()
    passphrase = str(payload.pop("passphrase", "") or "")
    auth_type = str(payload.get("auth_type") or ("key" if private_key else "password")).lower()
    payload["auth_type"] = auth_type

    try:
        payload["port"] = int(payload.get("port") or 22)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="SSH port must be a number")

    reuse_password = False
    if existing and auth_type == "password" and not password and existing.get("password_enc") \
            and str(existing.get("auth_type") or "password").lower() == "password":
        password = AESCryptoService.decrypt(existing["password_enc"])
        reuse_password = True
    if existing and auth_type == "key" and not private_key and not payload.get("key_id") and existing.get("key_id"):
        payload["key_id"] = existing["key_id"]

    if auth_type == "key":
        if private_key and "PRIVATE KEY" not in private_key:
            raise HTTPException(status_code=400, detail="Paste the PRIVATE key (-----BEGIN ... PRIVATE KEY-----), not the public key")
        if not private_key and not payload.get("key_id"):
            raise HTTPException(status_code=400, detail="SSH private key is required for key authentication")
    elif not password:
        raise HTTPException(status_code=400, detail="SSH password is required for password authentication")

    stored_key, stored_pp = None, None
    if auth_type == "key" and not private_key:
        record = container.ssh_keys_repo.get_ssh_key(payload["key_id"], user_id)
        if not record:
            raise HTTPException(status_code=400, detail="Selected SSH key was not found")
        stored_key = AESCryptoService.decrypt(record["private_key_enc"])
        stored_pp = AESCryptoService.decrypt(record["passphrase_enc"]) if record.get("passphrase_enc") else None

    probe = SSHConnection(
        workspace_id=f"probe-{uuid.uuid4()}",
        host=str(payload.get("host") or "").strip(),
        port=payload["port"],
        username=str(payload.get("username") or "").strip(),
        password=password if auth_type == "password" else None,
        private_key=(private_key or stored_key) if auth_type == "key" else None,
        passphrase=(passphrase or stored_pp) if auth_type == "key" else None,
    )
    try:
        ok = await asyncio.wait_for(probe.connect(timeout=10.0), timeout=SSH_CREATE_TEST_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        ok, probe.last_error = False, f"Timed out connecting to {probe.host}:{probe.port}"
    finally:
        await probe.close()
    if not ok:
        raise HTTPException(status_code=400, detail=f"SSH connection test failed: {probe.last_error or 'unknown error'}")

    if auth_type == "key":
        if private_key:
            key_id = str(uuid.uuid4())
            container.ssh_keys_repo.save_ssh_key(
                key_id,
                f"{payload.get('name') or payload.get('host')} key",
                AESCryptoService.encrypt(private_key),
                AESCryptoService.encrypt(passphrase) if passphrase else None,
                user_id,
            )
            payload["key_id"] = key_id
        payload["password_enc"] = None
    else:
        payload["password_enc"] = existing["password_enc"] if reuse_password else AESCryptoService.encrypt(password)
        payload["key_id"] = None


@router.post("")
async def create_workspace(
    payload: dict,
    request: Request,
    user_id: str = Depends(require_authenticated_user)
):
    try:
        ws_id = payload.get("id") or str(uuid.uuid4())
        target_project_id = payload.get("project_id") or _get_active_project_id(user_id)
        if not target_project_id or not container.project_repo.get_project(target_project_id, user_id):
            raise HTTPException(status_code=404, detail="Project not found")
        payload["project_id"] = target_project_id
        if "activate" in payload:
            payload["is_active"] = bool(payload.pop("activate"))

        if str(payload.get("type") or "").lower() != "ssh":
            for secret in ("password", "private_key", "passphrase"):
                payload.pop(secret, None)

        if str(payload.get("type") or "").lower() == "ssh":
            entitlements = await _verified_entitlements(request)
            features = entitlements.get("features") or {}
            if features.get("ssh") is not True:
                raise HTTPException(status_code=403, detail="SSH workspaces are not enabled for this plan")
            current_hosts = _count_unique_ssh_hosts(user_id)
            host_key = (str(payload.get("host") or "").strip().lower(), int(payload.get("port") or 22))
            if host_key[0] and host_key not in current_hosts:
                max_ssh_hosts = max(0, int((entitlements.get("limits") or {}).get("max_ssh_hosts", 0) or 0))
                if len(current_hosts) >= max_ssh_hosts:
                    raise HTTPException(status_code=403, detail="SSH host limit reached for this plan")
            await _prepare_ssh_credentials(payload, user_id)

        success = container.workspace_repo.create_workspace(ws_id, user_id, **payload)
        return {"status": "created" if success else "failed", "workspace_id": ws_id}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating workspace: {e}")
        raise HTTPException(status_code=500, detail=str(e))

SSH_CONNECTION_FIELDS = ("host", "port", "username", "auth_type", "password", "private_key", "passphrase")


@router.patch("/{workspace_id}")
async def update_workspace(
    workspace_id: str,
    payload: dict,
    request: Request,
    user_id: str = Depends(require_authenticated_user)
):
    """Edit an existing workspace. Empty secret fields keep the stored credentials."""
    ws = container.workspace_repo.get_workspace_by_id(workspace_id, user_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    ws_type = str(ws.get("type") or "local").lower()

    updates: dict = {}
    if "name" in payload:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Workspace name cannot be empty")
        updates["name"] = name
    if "path" in payload:
        path = str(payload.get("path") or "").strip()
        if ws_type == "local" and not path:
            raise HTTPException(status_code=400, detail="Path is required")
        updates["path"] = path or "~"

    try:
        if ws_type == "ssh":
            connection_changed = False
            for field in SSH_CONNECTION_FIELDS:
                if field not in payload:
                    continue
                value = payload.get(field)
                if field in ("password", "private_key", "passphrase"):
                    if value:
                        connection_changed = True
                    continue
                if field == "port":
                    try:
                        value = int(value or 22)
                    except (TypeError, ValueError):
                        raise HTTPException(status_code=400, detail="SSH port must be a number")
                else:
                    value = str(value or "").strip()
                if value != (ws.get(field) if field != "port" else int(ws.get("port") or 22)):
                    connection_changed = True

            if connection_changed:
                merged = {
                    "name": updates.get("name", ws.get("name")),
                    "host": str(payload.get("host", ws.get("host")) or "").strip(),
                    "port": payload.get("port", ws.get("port") or 22),
                    "username": str(payload.get("username", ws.get("username")) or "").strip(),
                    "auth_type": payload.get("auth_type") or ws.get("auth_type") or "password",
                    "password": payload.get("password") or "",
                    "private_key": payload.get("private_key") or "",
                    "passphrase": payload.get("passphrase") or "",
                }
                if not merged["host"] or not merged["username"]:
                    raise HTTPException(status_code=400, detail="Host and Username are required for SSH")

                entitlements = await _verified_entitlements(request)
                if (entitlements.get("features") or {}).get("ssh") is not True:
                    raise HTTPException(status_code=403, detail="SSH workspaces are not enabled for this plan")
                try:
                    host_key = (merged["host"].lower(), int(merged["port"] or 22))
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="SSH port must be a number")
                other_hosts = _count_unique_ssh_hosts(user_id, exclude_workspace_id=workspace_id)
                if host_key not in other_hosts:
                    max_ssh_hosts = max(0, int((entitlements.get("limits") or {}).get("max_ssh_hosts", 0) or 0))
                    if len(other_hosts) >= max_ssh_hosts:
                        raise HTTPException(status_code=403, detail="SSH host limit reached for this plan")

                await _prepare_ssh_credentials(merged, user_id, existing=ws)
                for field in ("host", "port", "username", "auth_type", "password_enc", "key_id"):
                    updates[field] = merged.get(field)

        if updates.get("path", ws.get("path")) != ws.get("path") or any(k in updates for k in ("host", "username")):
            for other in container.workspace_repo.get_all_workspaces(user_id, ws.get("project_id")):
                if other.get("id") == workspace_id:
                    continue
                if (other.get("path"), other.get("host"), other.get("username")) == (
                    updates.get("path", ws.get("path")), updates.get("host", ws.get("host")),
                    updates.get("username", ws.get("username")),
                ):
                    raise HTTPException(status_code=409, detail="Another workspace in this project already uses this path and host")

        if not updates:
            return {"status": "unchanged", "workspace": _public_workspace(ws)}

        container.workspace_repo.update_workspace(workspace_id, user_id, **updates)
        container.workspace_manager_service.invalidate_driver(workspace_id)
        await container.ssh_pool.close(workspace_id)

        old_key = ws.get("key_id")
        if old_key and "key_id" in updates and updates["key_id"] != old_key:
            if not container.workspace_repo.is_ssh_key_referenced(old_key, user_id):
                container.ssh_keys_repo.delete_ssh_key(old_key, user_id)

        updated = container.workspace_repo.get_workspace_by_id(workspace_id, user_id)
        logger.info(f"Workspace updated: id={workspace_id} fields={sorted(k for k in updates if k != 'password_enc')}")
        return {"status": "updated", "workspace": _public_workspace(updated)}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating workspace {workspace_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/{workspace_id}")
async def delete_workspace(
    workspace_id: str,
    user_id: str = Depends(require_authenticated_user)
):
    try:
        container.workspace_repo.delete_workspace(workspace_id, user_id)
        container.project_repository_repo.delete_for_workspace(workspace_id, user_id)
        container.workspace_manager_service.invalidate_driver(workspace_id)
        await container.ssh_pool.close(workspace_id)
        return {"status": "deleted"}
    except Exception as e:
        logger.error(f"Error deleting workspace: {e}")
        raise HTTPException(status_code=500, detail=str(e))
