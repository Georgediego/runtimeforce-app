"""Offline use through server-signed, time-limited entitlement tokens.

While online, runtimeforce.dev returns an ``offline_token`` with every
entitlements response: an RS256 JWT carrying the plan's features and limits,
bound to the access token it was issued for, and expiring after the plan's
offline grace period (never past the paid period).

The app pins the server's public key the first time it is online and stores
the newest token per access token. When the server can't be reached, the app
accepts a stored token only if its signature verifies with the pinned key, it
is unexpired, and it was issued for the access token presented now. Nothing
unsigned is ever trusted offline.
"""
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import jwt

logger = logging.getLogger("runtimeforce.security.offline")

PUBLIC_KEY_URL = "https://runtimeforce.dev/api/v1/billing/offline-public-key"
TOKEN_TYPE = "offline_entitlements"
AUDIENCE = "runtimeforce-app"
ISSUER = "runtimeforce.dev"
MAX_STORED_TOKENS = 8
_LOCK = threading.Lock()


def _state_dir() -> Path:
    from app.repository.db_connection import get_default_db_path

    return Path(os.path.dirname(get_default_db_path()))


def _key_path() -> Path:
    return _state_dir() / "offline_public_key.pem"


def _tokens_path() -> Path:
    return _state_dir() / "offline_entitlements.json"


def access_token_hash(access_token: str) -> str:
    return hashlib.sha256(access_token.encode("utf-8")).hexdigest()


def _write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    os.replace(tmp, path)


def pinned_public_key() -> Optional[str]:
    try:
        key = _key_path().read_text(encoding="utf-8")
    except OSError:
        return None
    return key if "BEGIN PUBLIC KEY" in key else None


async def ensure_public_key_pinned() -> Optional[str]:
    """Fetch and pin the server's verification key once (trust on first use over HTTPS)."""
    existing = pinned_public_key()
    if existing:
        return existing
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            response = await client.get(PUBLIC_KEY_URL, headers={"Accept": "application/json"})
        if response.status_code != 200:
            return None
        key = str((response.json() or {}).get("public_key") or "")
        if "BEGIN PUBLIC KEY" not in key or "PRIVATE" in key:
            return None
        with _LOCK:
            _write_private(_key_path(), key)
        return key
    except Exception as exc:
        logger.info("Offline verification key not pinned (%s)", type(exc).__name__)
        return None


def _load_tokens() -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads(_tokens_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def store_offline_token(access_token: str, offline_token: Optional[str]) -> None:
    """Keep the newest offline token for this access token; drop it when the server sends none."""
    if not access_token:
        return
    ath = access_token_hash(access_token)
    with _LOCK:
        tokens = _load_tokens()
        if offline_token:
            tokens[ath] = {"token": offline_token, "stored_at": time.time()}
        elif ath in tokens:
            tokens.pop(ath)
        else:
            return
        newest = sorted(tokens.items(), key=lambda item: item[1].get("stored_at", 0), reverse=True)
        _write_private(_tokens_path(), json.dumps(dict(newest[:MAX_STORED_TOKENS])))


def forget_offline_token(access_token: str) -> None:
    store_offline_token(access_token, None)


def verify_offline_entitlements(access_token: Optional[str]) -> Optional[Dict[str, Any]]:
    """Return verified claims for this access token, or None when offline use isn't allowed."""
    if not access_token:
        return None
    public_key = pinned_public_key()
    if not public_key:
        return None
    ath = access_token_hash(access_token)
    record = _load_tokens().get(ath)
    if not record or not record.get("token"):
        return None
    try:
        claims = jwt.decode(
            record["token"],
            public_key,
            algorithms=["RS256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        logger.info("Stored offline entitlements rejected (%s)", type(exc).__name__)
        return None
    if claims.get("type") != TOKEN_TYPE or claims.get("ath") != ath:
        return None
    email = str(claims.get("email") or "").strip().lower()
    entitlements = claims.get("entitlements")
    if not email or not isinstance(entitlements, dict):
        return None
    return {
        "id": str(claims["sub"]),
        "email": email,
        "expires_at": int(claims["exp"]),
        "entitlements": entitlements,
    }
