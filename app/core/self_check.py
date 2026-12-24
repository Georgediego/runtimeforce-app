"""R5 startup self-check and /health probes.

Reports only states and counts: never key values, paths to secrets, or prompt text.
"""
from __future__ import annotations

import os
import resource
import threading
import time
from typing import Any, Dict, List

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FATAL, WARN, OK = "fail", "warn", "ok"


def _check(name: str, fn) -> Dict[str, Any]:
    started = time.monotonic()
    try:
        state, detail = fn()
    except Exception as exc:  # a probe must never crash /health
        state, detail = FATAL, f"{type(exc).__name__}: {str(exc)[:200]}"
    return {"name": name, "state": state, "detail": detail, "ms": round((time.monotonic() - started) * 1000, 1)}


def run_self_check(container: Any) -> Dict[str, Any]:
    db = getattr(container, "db_manager", None)

    def database():
        conn = db.get_connection()
        tables = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        size_mb = os.path.getsize(db.db_path) / 1e6 if os.path.exists(db.db_path) else 0
        return (OK if tables else FATAL), f"{tables} tables, {size_mb:.1f} MB"

    def data_dir():
        directory = os.path.dirname(db.db_path)
        probe = os.path.join(directory, f".write-probe-{os.getpid()}")
        with open(probe, "w") as handle:
            handle.write("ok")
        os.remove(probe)
        return OK, "writable"

    def encryption_key():
        key = getattr(db, "_master_key", b"") or b""
        return (OK, "loaded") if len(key) == 32 else (FATAL, "master key missing or invalid")

    def provider_config():
        conn = db.get_connection()
        keys = conn.execute("SELECT count(DISTINCT provider) FROM provider_keys").fetchone()[0]
        if keys:
            return OK, f"{keys} provider(s) configured"
        return WARN, "no provider keys yet: add one in Settings → Providers"

    def ui_files():
        missing = [p for p in ("templates/index.html", "static/js", "static/css/tailwind.css", "static/css/tokens.css", "static/vendor/lucide.min.js") if not os.path.exists(os.path.join(APP_DIR, p))]
        return (FATAL, f"missing: {', '.join(missing)}") if missing else (OK, "present")

    def process():
        fds = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else -1
        rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        return OK, f"threads {threading.active_count()}, open files {fds}, peak RSS {rss_mb:.0f} MB"

    checks: List[Dict[str, Any]] = [
        _check("database", database),
        _check("data_dir", data_dir),
        _check("encryption_key", encryption_key),
        _check("provider_config", provider_config),
        _check("ui_files", ui_files),
        _check("process", process),
    ]
    states = {c["state"] for c in checks}
    status = "fail" if FATAL in states else ("degraded" if WARN in states else "ok")
    return {"status": status, "service": "runtimeforce-app", "checks": checks}


def fatal_summary(report: Dict[str, Any]) -> str:
    failed = [f"{c['name']}: {c['detail']}" for c in report["checks"] if c["state"] == FATAL]
    return "RuntimeForce cannot start. " + "; ".join(failed)
