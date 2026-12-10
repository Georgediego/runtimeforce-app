"""Offline use through server-signed, time-limited entitlement tokens.

While online, runtimeforce.dev returns an ``offline_token`` with every
entitlements response: an RS256 JWT carrying the plan's features and limits,
bound to the access token it was issued for, and expiring after the plan's
offline grace period (never past the paid period).

The app caches the server's public key (fetched over HTTPS) and refreshes it
while online: at most once a day on a schedule, and right away when a newly
issued token is signed by a key it doesn't know (key rotation). The previous
key stays usable for tokens issued before the rotation, for a limited time.
The app stores the newest token per access token. When the server can't be reached, the app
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
KEY_MAX_AGE = 24 * 3600           # scheduled refresh while online
KEY_REFETCH_MIN_INTERVAL = 600    # rotation-triggered refetches are rate limited
PREVIOUS_KEY_GRACE = 30 * 24 * 3600
_LOCK = threading.Lock()


def _state_dir() -> Path:
    from app.repository.db_connection import get_default_db_path

    return Path(os.path.dirname(get_default_db_path()))


def _key_path() -> Path:
    return _state_dir() / "offline_public_key.pem"


def _keys_path() -> Path:
    return _state_dir() / "offline_public_keys.json"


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


def _valid_pem(key: str) -> bool:
    return "BEGIN PUBLIC KEY" in key and "PRIVATE" not in key


def _load_key_cache() -> Dict[str, Any]:
    """{"keys": [{"pem", "fetched_at", "retired_at"?}], "last_fetch": ts}; newest key first."""
    try:
        data = json.loads(_keys_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("keys"), list):
            data["keys"] = [k for k in data["keys"] if isinstance(k, dict) and _valid_pem(str(k.get("pem") or ""))]
            return data
    except (OSError, ValueError):
        pass
    try:  # key pinned by earlier versions: keep it, refresh on the next online check
        legacy = _key_path().read_text(encoding="utf-8")
        if _valid_pem(legacy):
            return {"keys": [{"pem": legacy, "fetched_at": 0}], "last_fetch": 0}
    except OSError:
        pass
    return {"keys": [], "last_fetch": 0}


def _usable_keys(now: Optional[float] = None) -> list:
    now = time.time() if now is None else now
    keys = []
    for entry in _load_key_cache()["keys"]:
        retired = entry.get("retired_at")
        if retired and now - float(retired) > PREVIOUS_KEY_GRACE:
            continue
        keys.append(entry)
    return keys


def pinned_public_key() -> Optional[str]:
    keys = _usable_keys()
    return keys[0]["pem"] if keys else None


def _install_key(pem: str, now: float) -> None:
    cache = _load_key_cache()
    keys = cache["keys"]
    if keys and keys[0]["pem"].strip() == pem.strip():
        keys[0]["fetched_at"] = now
    else:
        previous = [dict(k, retired_at=k.get("retired_at") or now) for k in keys[:1] if k["pem"].strip() != pem.strip()]
        keys = [{"pem": pem, "fetched_at": now}] + previous
        logger.info("Offline verification key %s", "rotated" if previous else "pinned")
    _write_private(_keys_path(), json.dumps({"keys": keys, "last_fetch": now}))
    try:
        _key_path().unlink()
    except OSError:
        pass


def _verifies(token: str, entry: Dict[str, Any]) -> bool:
    try:
        jwt.decode(token, entry["pem"], algorithms=["RS256"], options={"verify_signature": True, "verify_exp": False,
                                                                        "verify_aud": False, "verify_iss": False})
        return True
    except jwt.PyJWTError:
        return False


async def ensure_public_key_pinned(offline_token: Optional[str] = None, force: bool = False) -> Optional[str]:
    """Keep the verification key fresh: fetch when missing, older than a day, or when
    ``offline_token`` is signed by a key we don't have (rotation). Fetch failures keep
    the cached keys, so offline verification keeps working."""
    now = time.time()
    cache = _load_key_cache()
    keys = cache["keys"]
    current = keys[0] if keys else None
    stale = current is None or now - float(current.get("fetched_at") or 0) > KEY_MAX_AGE
    unknown_signer = bool(offline_token) and not any(_verifies(offline_token, k) for k in _usable_keys(now))
    if not (stale or unknown_signer or force):
        return current["pem"]
    if current is not None and not stale and now - float(cache.get("last_fetch") or 0) < KEY_REFETCH_MIN_INTERVAL:
        return current["pem"]
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            response = await client.get(PUBLIC_KEY_URL, headers={"Accept": "application/json"})
        if response.status_code != 200:
            return current["pem"] if current else None
        key = str((response.json() or {}).get("public_key") or "")
        if not _valid_pem(key):
            return current["pem"] if current else None
        with _LOCK:
            _install_key(key, now)
        return key
    except Exception as exc:
        logger.info("Offline verification key not refreshed (%s)", type(exc).__name__)
        return current["pem"] if current else None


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
    keys = _usable_keys()
    if not keys:
        return None
    ath = access_token_hash(access_token)
    record = _load_tokens().get(ath)
    if not record or not record.get("token"):
        return None
    claims = None
    for entry in keys:
        try:
            claims = jwt.decode(
                record["token"],
                entry["pem"],
                algorithms=["RS256"],
                audience=AUDIENCE,
                issuer=ISSUER,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except jwt.InvalidSignatureError:
            continue
        except jwt.PyJWTError as exc:
            logger.info("Stored offline entitlements rejected (%s)", type(exc).__name__)
            return None
        retired = entry.get("retired_at")
        if retired and int(claims.get("iat") or 0) > float(retired):
            return None  # a retired key never vouches for tokens issued after its rotation
        break
    if claims is None:
        logger.info("Stored offline entitlements rejected (InvalidSignatureError)")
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
