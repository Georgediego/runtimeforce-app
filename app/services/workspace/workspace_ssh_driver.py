"""
IWorkspaceDriver implementation for remote host execution over SSH with forced English locale.
"""
import logging
import shlex
from typing import Dict, Any, List, Optional
from app.core.interfaces.workspace_driver_interface import IWorkspaceDriver
from app.services.ssh.ssh_connection_pool import SSHConnection
from app.services.ssh.ssh_sftp_service import SSHSFTPService

logger = logging.getLogger("runtimeforce.workspace.ssh_driver")

LOCALE_PREFIX = "export LC_ALL=C.UTF-8 LANG=C.UTF-8 LANGUAGE=en_US:en; "


class WorkspaceSSHDriver(IWorkspaceDriver):
    def __init__(self, conn: SSHConnection, root_path: str = "/"):
        self.conn = conn
        self._raw_root = (root_path or "~").rstrip("/") or "/"
        self._home: Optional[str] = None
        # Public attribute used by routers; resolved lazily after connect.
        self.root = self._raw_root

    async def _ensure_connected(self) -> None:
        if not await self.conn.is_active():
            if not await self.conn.connect():
                reason = getattr(self.conn, "last_error", None) or f"Failed to connect to SSH {self.conn.host}"
                logger.error(f"SSH connection failed for {self.conn.username}@{self.conn.host}:{self.conn.port}: {reason}")
                raise ConnectionError(reason)
            logger.info(f"SSH connection established: {self.conn.username}@{self.conn.host}:{self.conn.port}")
        if self._home is None:
            self._home = getattr(self.conn, "_rf_home", None)
        if self._home is None:
            res = await self.conn.execute('printf %s "$HOME"')
            home = (res.get("stdout") or "").strip()
            if res.get("exit_code") != 0 or not home.startswith("/"):
                home = f"/home/{self.conn.username}" if self.conn.username != "root" else "/root"
                logger.warning(f"Could not resolve remote $HOME, assuming {home}")
            self._home = home
            setattr(self.conn, "_rf_home", home)
        if self.root == self._raw_root:
            self.root = self._resolve(self._raw_root, base="/")

    def _expand_home(self, path: str) -> str:
        if path == "~":
            return self._home or "~"
        if path.startswith("~/"):
            return f"{self._home}/{path[2:]}" if self._home else path
        return path

    def _resolve(self, path: Optional[str], base: Optional[str] = None) -> str:
        """Return an absolute remote path; '~' and relative paths are resolved explicitly
        because neither single-quoted shell args nor SFTP expand them."""
        p = (path or "").strip() or "."
        p = self._expand_home(p)
        if p.startswith("/"):
            return p
        root = base if base is not None else self.root
        if p == ".":
            return root
        return f"{root.rstrip('/')}/{p}" if root != "/" else f"/{p}"

    async def read_file(self, path: str) -> str:
        await self._ensure_connected()
        return await SSHSFTPService.read_file(self.conn, self._resolve(path))

    async def write_file(self, path: str, content: str) -> None:
        await self._ensure_connected()
        await SSHSFTPService.write_file(self.conn, self._resolve(path), content)

    async def execute_command(
        self,
        command: str,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        password: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        stdin_data: Optional[str] = None,
    ) -> Dict[str, Any]:
        approval_service = getattr(self, "command_approval_service", None)
        if approval_service:
            await approval_service.require_approval(
                command,
                getattr(self, "command_approval_metadata", {}),
                cwd=cwd,
            )
        await self._ensure_connected()
        work_dir = self._resolve(cwd) if cwd else self.root
        env_prefix = LOCALE_PREFIX
        if env:
            exports = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in env.items() if k.isidentifier())
            if exports:
                env_prefix += f"export {exports}; "
        return await self.conn.execute(
            command, cwd=work_dir, timeout=timeout, password=password, env_prefix=env_prefix, stdin_data=stdin_data,
        )

    async def list_dir(self, path: str) -> List[Dict[str, Any]]:
        await self._ensure_connected()
        full = self._resolve(path)
        q = shlex.quote(full)
        # One round-trip: existence/permission checks plus typed listing (GNU find).
        cmd = (
            f"{LOCALE_PREFIX}"
            f"if [ ! -d {q} ]; then echo __RF_NOT_DIR__; exit 2; fi; "
            f"if [ ! -r {q} ] || [ ! -x {q} ]; then echo __RF_NO_PERM__; exit 3; fi; "
            f"find {q} -mindepth 1 -maxdepth 1 -printf '%Y\\t%f\\n' 2>/dev/null"
        )
        res = await self.conn.execute(cmd, timeout=30.0)
        out = res.get("stdout", "") or ""
        code = res.get("exit_code", -1)

        if "__RF_NOT_DIR__" in out:
            raise FileNotFoundError(f"Directory {full} does not exist on {self.conn.host}")
        if "__RF_NO_PERM__" in out:
            raise PermissionError(f"Directory {full} is not readable by {self.conn.username}")
        if code not in (0, 1):
            raise ConnectionError(f"SSH list_dir failed for {full}: exit_code={code}, stderr={res.get('stderr', '')}")

        base = full.rstrip("/") or ""
        entries: List[Dict[str, Any]] = []
        for line in out.splitlines():
            if "\t" not in line:
                continue
            kind, name = line.split("\t", 1)
            if not name:
                continue
            entries.append({
                "name": name,
                "path": f"{base}/{name}",
                "is_dir": kind == "d",
            })
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        logger.info(f"SSH list_dir succeeded for {full}: found {len(entries)} entries")
        return entries

    async def ensure_ready(self) -> None:
        """Connect and resolve the root; raises with the concrete failure reason."""
        await self._ensure_connected()

    async def is_healthy(self) -> bool:
        try:
            await self._ensure_connected()
            return await self.conn.is_active()
        except Exception:
            return False

    async def close(self) -> None:
        await self.conn.close()
