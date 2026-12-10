"""R6 diagnostics bundle: one JSON document George can paste into a chat.

Contents: versions, health self-check, provider states and cooldowns, token
usage, recent warnings/errors from the log, and the traces of the last tasks.
No prompt or file contents are collected on purpose; everything that is
collected passes through `Redactor`, which removes

* every known secret value (provider keys of all users, the master key in
  raw/hex/base64 form, values of secret-looking environment variables), and
* anything that looks like a credential (API-key prefixes, bearer tokens,
  JWTs, PEM blocks, key=value pairs with secret-looking names, credentials
  in URLs, long opaque tokens).
"""
from __future__ import annotations

import base64
import collections
import json
import logging
import os
import platform
import re
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger("runtimeforce.support.diagnostics")

REDACTED = "[REDACTED]"
SECRET_NAME = re.compile(r"key|secret|token|passw|credential|auth|cookie|session|private|signature|dsn", re.I)
PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\b(?:sk|pk|rk)-(?:proj-|ant-|or-v1-|live_|test_)?[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\b(?:gsk|xai|csk|hf|ghp|gho|ghu|ghs|github_pat|glpat|ya29)[_\-.][A-Za-z0-9_\-.]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9_\-.=+/]{12,}"),
    re.compile(r"(?i)(\b[\w.\-]*(?:key|secret|token|passw\w*|credential|auth\w*|signature)[\w.\-]*\b[\"']?\s*[:=]\s*[\"']?)([^\s\"',;&}]{6,})"),
    re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"(?i)([?&](?:key|api_key|apikey|token|access_token|sig|signature|secret)=)[^&\s\"']+"),
    re.compile(r"\b[A-Fa-f0-9]{40,}\b"),
    re.compile(r"\b[A-Za-z0-9+_\-]{40,}={0,2}"),
]


class Redactor:
    def __init__(self, secrets: Iterable[str] = ()):
        values = {str(s) for s in secrets if s and len(str(s)) >= 6}
        self._secrets = sorted(values, key=len, reverse=True)
        self._home = os.path.expanduser("~")

    def text(self, value: Any) -> str:
        text = str(value)
        if self._home and len(self._home) > 1:
            text = text.replace(self._home, "~")
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, REDACTED)
        for pattern in PATTERNS:
            if pattern.groups:  # group 1 is the visible label (name=, scheme://, ?key=)
                text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
            else:
                text = pattern.sub(REDACTED, text)
        return text

    def value(self, value: Any, key: str = "") -> Any:
        if key and SECRET_NAME.search(key) and isinstance(value, (str, bytes)) and value:
            return REDACTED
        if isinstance(value, dict):
            return {self.text(k): self.value(v, str(k)) for k, v in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [self.value(v) for v in value]
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return self.text(value)


class RecentLogHandler(logging.Handler):
    """Keeps the last warnings and errors in memory for the bundle."""

    def __init__(self, capacity: int = 200):
        super().__init__(level=logging.WARNING)
        self.records: collections.deque = collections.deque(maxlen=capacity)
        self._format = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self._format.format(record)
            if record.exc_info:
                line += " | " + logging.Formatter().formatException(record.exc_info).splitlines()[-1]
            self.records.append(line[:2000])
        except Exception:
            pass


_recent_logs = RecentLogHandler()
_install_lock = threading.Lock()


def install_log_capture() -> RecentLogHandler:
    with _install_lock:
        root = logging.getLogger()
        if _recent_logs not in root.handlers:
            root.addHandler(_recent_logs)
    return _recent_logs


def _known_secrets(container: Any) -> List[str]:
    secrets: List[str] = []
    db = getattr(container, "db_manager", None)
    master = getattr(db, "_master_key", b"") or b""
    if master:
        secrets += [master.hex(), base64.b64encode(master).decode(), base64.urlsafe_b64encode(master).decode()]
        try:
            secrets.append(master.decode("utf-8"))
        except UnicodeDecodeError:
            pass
    key_service = getattr(container, "byok_key_service", None)
    if db is not None and key_service is not None:
        try:
            users = [r[0] for r in db.get_connection().execute("SELECT DISTINCT user_id FROM provider_keys").fetchall()]
            for user in users:
                secrets += [v for v in (key_service.get_decrypted_keys(user) or {}).values() if isinstance(v, str)]
        except Exception:
            logger.debug("Could not load provider keys for redaction", exc_info=True)
    secrets += [v for k, v in os.environ.items() if SECRET_NAME.search(k) and v]
    return secrets


def _versions() -> Dict[str, Any]:
    app_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    commit = ""
    try:
        commit = subprocess.run(["git", "-C", app_dir, "rev-parse", "--short", "HEAD"], capture_output=True,
                                text=True, timeout=5).stdout.strip()
    except Exception:
        pass
    versions = {"python": sys.version.split()[0], "platform": platform.platform(), "commit": commit}
    try:
        from app.main import get_app_version
        versions["app"] = get_app_version()
    except Exception:
        pass
    for module in ("litellm", "fastapi", "httpx", "sqlcipher3"):
        try:
            from importlib.metadata import version
            versions[module] = version(module if module != "sqlcipher3" else "sqlcipher3-binary")
        except Exception:
            versions[module] = None
    return versions


def _recent_traces(container: Any, sessions: int = 5, per_session: int = 60) -> List[Dict[str, Any]]:
    db = getattr(container, "db_manager", None)
    if db is None:
        return []
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT session_id, max(id) AS last_id FROM session_traces GROUP BY session_id ORDER BY last_id DESC LIMIT ?",
        (sessions,),
    ).fetchall()
    result = []
    for row in rows:
        session_id = row[0]
        traces = conn.execute(
            "SELECT badge, text, timestamp FROM session_traces WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, per_session),
        ).fetchall()
        result.append({
            "task": f"task-{len(result) + 1}",  # the real chat id is not included
            "events": [{"badge": t[0], "text": str(t[1])[:500], "at": t[2]} for t in reversed(traces)],
        })
    return result


def build_bundle(container: Any) -> Dict[str, Any]:
    from app.core.self_check import run_self_check

    redactor = Redactor(_known_secrets(container))
    sections: Dict[str, Any] = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "bundle_version": 1}

    def add(name, fn):
        try:
            sections[name] = fn()
        except Exception as exc:
            sections[name] = {"unavailable": f"{type(exc).__name__}: {exc}"}

    add("versions", _versions)
    add("health", lambda: run_self_check(container))
    add("providers", lambda: container.llm_rotation_service.get_status())
    add("usage", lambda: container.agent_loop_coordinator._usage_meter.snapshot())
    add("quotas", lambda: container.quota_tracker.snapshot())
    add("routing_metrics", lambda: container.agent_loop_coordinator._telemetry.summary())
    add("memory", lambda: {**container.memory_compaction_service.graph_size(),
                           "db_mb": round(os.path.getsize(container.db_manager.db_path) / 1e6, 2)})
    add("recent_log", lambda: list(_recent_logs.records)[-100:])
    add("recent_tasks", lambda: _recent_traces(container))
    return redactor.value(sections)


def bundle_text(container: Any) -> str:
    return json.dumps(build_bundle(container), ensure_ascii=False, indent=2, default=str)
