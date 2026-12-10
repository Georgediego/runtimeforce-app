"""R7.4 QuotaTracker: provider rate-limit windows from headers and 429 messages.

Windows per provider (and model when the provider limits per model):
rpm/tpm (per minute), rpd/tpd (per day). Sources, in order of trust:
response headers, 429 error text, static defaults. Values are estimates;
reactive failover (R2) stays the safety net. Persisted in SQLite (numbers
only), shared by all tasks in the process.
"""
from __future__ import annotations

import contextvars
import logging
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Tuple

logger = logging.getLogger("runtimeforce.service.llm.quota")

WINDOWS = ("rpm", "tpm", "rpd", "tpd")
WINDOW_SECONDS = {"rpm": 60, "tpm": 60, "rpd": 86400, "tpd": 86400}
SAFE_FRACTION = 0.85
# Static fallbacks (single-request token ceilings) used until a real limit is learned.
DEFAULT_REQUEST_TOKENS = {"groq": 7000, "cerebras": 7000, "sambanova": 9000, "openrouter": 14000, "gemini": 24000}
PROVIDER_HOSTS = {
    "api.openai.com": "openai", "api.groq.com": "groq", "openrouter.ai": "openrouter",
    "api.anthropic.com": "anthropic", "generativelanguage.googleapis.com": "gemini",
    "api.cerebras.ai": "cerebras", "api.sambanova.ai": "sambanova", "api.deepseek.com": "deepseek",
    "api.x.ai": "xai", "api.mistral.ai": "mistral", "api.together.xyz": "together",
}
current_request: contextvars.ContextVar[Optional[Tuple[str, str]]] = contextvars.ContextVar(
    "runtimeforce_quota_request", default=None)

SCHEMA = """
CREATE TABLE IF NOT EXISTS quota_windows (
    provider TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    window TEXT NOT NULL,
    limit_value INTEGER,
    remaining INTEGER,
    reset_at REAL,
    source TEXT,
    updated_at REAL,
    PRIMARY KEY (provider, model, window)
);
"""


def parse_duration(value: Any) -> Optional[float]:
    """'2.5s', '1m26.4s', '120ms', '7h3m', '30' (seconds), RFC3339 or epoch -> seconds from now."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", text):
        number = float(text)
        if number > 1e12:          # epoch milliseconds (OpenRouter)
            return max(0.0, number / 1000 - time.time())
        if number > 1e9:           # epoch seconds
            return max(0.0, number - time.time())
        return number
    if "T" in text and ("-" in text or ":" in text):
        try:
            return max(0.0, datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() - time.time())
        except ValueError:
            return None
    total, matched = 0.0, False
    for amount, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", text):
        matched = True
        total += float(amount) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
    return total if matched else None


def _int(value: Any) -> Optional[int]:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def parse_headers(provider: str, headers: Mapping[str, str]) -> Dict[str, Dict[str, Any]]:
    """Normalize rate-limit headers of the known shapes into windows."""
    h = {str(k).lower(): v for k, v in headers.items()}
    found: Dict[str, Dict[str, Any]] = {}

    def put(window, limit=None, remaining=None, reset=None):
        if limit is None and remaining is None:
            return
        item = found.setdefault(window, {})
        if limit is not None:
            item["limit"] = limit
        if remaining is not None:
            item["remaining"] = remaining
        if reset is not None:
            item["reset_in"] = reset

    # Anthropic: anthropic-ratelimit-{requests,tokens,input-tokens,output-tokens}-{limit,remaining,reset}
    for kind, window in (("requests", "rpm"), ("tokens", "tpm"), ("input-tokens", "tpm")):
        prefix = f"anthropic-ratelimit-{kind}-"
        if prefix + "limit" in h or prefix + "remaining" in h:
            if window == "tpm" and "tpm" in found:
                continue
            put(window, _int(h.get(prefix + "limit")), _int(h.get(prefix + "remaining")),
                parse_duration(h.get(prefix + "reset")))
    # Cerebras: x-ratelimit-{limit,remaining,reset}-{requests,tokens}-{minute,day}
    for kind in ("requests", "tokens"):
        for period, suffix in (("minute", "m"), ("day", "d")):
            limit = h.get(f"x-ratelimit-limit-{kind}-{period}")
            remaining = h.get(f"x-ratelimit-remaining-{kind}-{period}")
            if limit or remaining:
                window = ("r" if kind == "requests" else "t") + ("pm" if suffix == "m" else "pd")
                put(window, _int(limit), _int(remaining), parse_duration(h.get(f"x-ratelimit-reset-{kind}-{period}")))
    # OpenAI / Groq / DeepSeek / xAI: x-ratelimit-{limit,remaining,reset}-{requests,tokens}
    request_window = "rpd" if provider == "groq" else "rpm"  # Groq's request header is per day
    if "x-ratelimit-limit-requests" in h or "x-ratelimit-remaining-requests" in h:
        put(request_window, _int(h.get("x-ratelimit-limit-requests")), _int(h.get("x-ratelimit-remaining-requests")),
            parse_duration(h.get("x-ratelimit-reset-requests")))
    if "x-ratelimit-limit-tokens" in h or "x-ratelimit-remaining-tokens" in h:
        put("tpm", _int(h.get("x-ratelimit-limit-tokens")), _int(h.get("x-ratelimit-remaining-tokens")),
            parse_duration(h.get("x-ratelimit-reset-tokens")))
    # OpenRouter: x-ratelimit-limit / -remaining / -reset (epoch ms), requests per interval
    if "x-ratelimit-limit" in h and "x-ratelimit-limit-requests" not in h:
        put("rpm", _int(h.get("x-ratelimit-limit")), _int(h.get("x-ratelimit-remaining")),
            parse_duration(h.get("x-ratelimit-reset")))
    return found


QUOTA_ID = re.compile(r"quotaId[\"']?\s*[:=]\s*[\"']?([A-Za-z]+)", re.I)
QUOTA_VALUE = re.compile(r"quotaValue[\"']?\s*[:=]\s*[\"']?(\d+)", re.I)
LIMIT_USED = re.compile(
    r"(tokens|requests) per (minute|min|day)[^:]*:\s*Limit\s+(\d+)(?:,\s*Used\s+(\d+))?(?:,\s*Requested\s+(\d+))?", re.I)
REQUEST_TOO_LARGE = re.compile(r"Limit\s+(\d+),\s*Requested\s+(\d+)", re.I)


def parse_429(error_text: str) -> Dict[str, Dict[str, Any]]:
    """Learn windows from provider 429 / request-too-large messages."""
    text = str(error_text or "")
    found: Dict[str, Dict[str, Any]] = {}
    match = LIMIT_USED.search(text)
    if match:
        kind, period, limit, used, _requested = match.groups()
        window = ("t" if kind.lower() == "tokens" else "r") + ("pd" if period.lower() == "day" else "pm")
        found[window] = {"limit": int(limit), "remaining": max(0, int(limit) - int(used)) if used else 0}
    elif REQUEST_TOO_LARGE.search(text):
        limit, _requested = REQUEST_TOO_LARGE.search(text).groups()
        found["tpm"] = {"limit": int(limit)}
    quota_id = QUOTA_ID.search(text)
    if quota_id:  # Gemini
        name = quota_id.group(1).lower()
        window = ("t" if "token" in name else "r") + ("pd" if "perday" in name else "pm")
        value = QUOTA_VALUE.search(text)
        found[window] = {"limit": int(value.group(1)) if value else None, "remaining": 0}
    if found:
        from app.services.llm.llm_rotation_service import LLMRotationService
        wait = LLMRotationService.parse_retry_after(text)
        for item in found.values():
            if item.get("remaining") == 0 and wait:
                item["reset_in"] = wait
    return found


class QuotaTracker:
    def __init__(self, db_manager: Any = None):
        self.db = db_manager
        self._lock = threading.Lock()
        self._windows: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        self._reserved: Dict[Tuple[str, str, str], int] = {}
        if self.db is not None:
            try:
                conn = self.db.get_connection()
                conn.executescript(SCHEMA)
                conn.commit()
                for row in conn.execute("SELECT * FROM quota_windows").fetchall():
                    self._windows[(row["provider"], row["model"], row["window"])] = {
                        "limit": row["limit_value"], "remaining": row["remaining"],
                        "reset_at": row["reset_at"], "source": row["source"], "updated_at": row["updated_at"],
                    }
            except Exception:
                logger.warning("Quota table unavailable; tracking in memory only", exc_info=True)

    # ------------------------------------------------------------------ updates
    def _store(self, provider: str, model: str, windows: Dict[str, Dict[str, Any]], source: str) -> None:
        now = time.time()
        with self._lock:
            for window, values in windows.items():
                key = (provider, model, window)
                item = dict(self._windows.get(key) or {})
                if values.get("limit") is not None:
                    item["limit"] = int(values["limit"])
                if values.get("remaining") is not None:
                    item["remaining"] = int(values["remaining"])
                reset_in = values.get("reset_in")
                item["reset_at"] = now + (reset_in if reset_in is not None else WINDOW_SECONDS[window])
                item["source"], item["updated_at"] = source, now
                self._windows[key] = item
                self._reserved.pop(key, None)
                if self.db is not None:
                    try:
                        conn = self.db.get_connection()
                        conn.execute(
                            "INSERT INTO quota_windows (provider, model, window, limit_value, remaining, reset_at, source, updated_at) "
                            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(provider, model, window) DO UPDATE SET "
                            "limit_value=excluded.limit_value, remaining=excluded.remaining, reset_at=excluded.reset_at, "
                            "source=excluded.source, updated_at=excluded.updated_at",
                            (provider, model, window, item.get("limit"), item.get("remaining"), item["reset_at"], source, now))
                        conn.commit()
                    except Exception:
                        logger.debug("Could not persist quota window", exc_info=True)

    def observe_headers(self, provider: str, model: str, headers: Mapping[str, str]) -> None:
        windows = parse_headers(provider, headers)
        if windows:
            self._store(provider, model or "", windows, "headers")

    def learn_from_error(self, provider: str, model: str, error_text: str) -> bool:
        windows = parse_429(error_text)
        if windows:
            self._store(provider, model or "", windows, "429")
            logger.info("[Quota] learned %s for %s/%s from an error", sorted(windows), provider, model)
        return bool(windows)

    # ------------------------------------------------------------------ queries
    def _get(self, provider: str, model: str, window: str) -> Optional[Dict[str, Any]]:
        return self._windows.get((provider, model, window)) or self._windows.get((provider, "", window))

    def safe_request_tokens(self, provider: str, model: str = "") -> int:
        """Largest single request worth sending: learned TPM limit x 0.85, else the static default."""
        tpm = self._get(provider, model, "tpm")
        if tpm and tpm.get("limit"):
            return max(512, int(tpm["limit"] * SAFE_FRACTION))
        return DEFAULT_REQUEST_TOKENS.get(provider, 8000)

    def headroom(self, provider: str, model: str, planned_tokens: int) -> Dict[str, Any]:
        """Can a request of `planned_tokens` go now? Returns ok, wait seconds and a reason."""
        now = time.time()
        with self._lock:
            for window in WINDOWS:
                item = self._get(provider, model, window)
                if not item or item.get("remaining") is None:
                    continue
                reset_at = float(item.get("reset_at") or 0)
                if reset_at and reset_at <= now:
                    continue  # window rolled over: unknown again, allow
                key = (provider, model, window)
                remaining = int(item["remaining"]) - self._reserved.get(key, 0)
                need = planned_tokens if window in ("tpm", "tpd") else 1
                if remaining < need:
                    wait = max(1, int(reset_at - now)) if reset_at else WINDOW_SECONDS[window]
                    label = {"rpm": "requests per minute", "tpm": "tokens per minute",
                             "rpd": "requests per day", "tpd": "tokens per day"}[window]
                    return {"ok": False, "window": window, "wait": wait,
                            "reason": f"{label} quota nearly used ({max(0, remaining)} left); resets in ~{wait}s"}
        return {"ok": True, "window": None, "wait": 0, "reason": ""}

    def reserve(self, provider: str, model: str, tokens: int) -> None:
        """Shared in-process limiter: count an in-flight request against known windows."""
        with self._lock:
            for window in WINDOWS:
                if self._get(provider, model, window):
                    key = (provider, model, window)
                    self._reserved[key] = self._reserved.get(key, 0) + (tokens if window in ("tpm", "tpd") else 1)

    def release(self, provider: str, model: str, tokens: int) -> None:
        with self._lock:
            for window in WINDOWS:
                key = (provider, model, window)
                if key in self._reserved:
                    self._reserved[key] = max(0, self._reserved[key] - (tokens if window in ("tpm", "tpd") else 1))

    def snapshot(self) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            return {f"{p}/{m or '*'}/{w}": {"limit": v.get("limit"), "remaining": v.get("remaining"),
                                            "resets_in": max(0, int((v.get("reset_at") or now) - now)),
                                            "source": v.get("source")}
                    for (p, m, w), v in sorted(self._windows.items())}


_observer_installed = False


def install_http_observer(tracker: QuotaTracker) -> None:
    """Read rate-limit headers from provider responses (headers only, never bodies)."""
    global _observer_installed
    if _observer_installed:
        return
    import httpx

    original_send = httpx.AsyncClient.send

    async def send(self, request, *args, **kwargs):
        response = await original_send(self, request, *args, **kwargs)
        try:
            provider = PROVIDER_HOSTS.get(request.url.host)
            if provider:
                context = current_request.get()
                model = context[1] if context and context[0] == provider else ""
                tracker.observe_headers(provider, model, response.headers)
        except Exception:
            logger.debug("Quota header observation failed", exc_info=True)
        return response

    httpx.AsyncClient.send = send
    _observer_installed = True
