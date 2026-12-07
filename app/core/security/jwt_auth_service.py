"""Authentication bridge: JWTs are trusted only after verification by RuntimeForce SaaS."""
import hashlib
import logging
import time
from typing import Any, Dict, Optional

import httpx
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

logger = logging.getLogger("runtimeforce.security.jwt")
security = HTTPBearer(auto_error=False)

# Deliberately fixed: production authentication and entitlements must use the
# official RuntimeForce control plane, never a user-configurable endpoint.
RUNTIMEFORCE_AUTH_URL = "https://runtimeforce.dev/api/v1/auth/me"
AUTH_CACHE_TTL_SECONDS = 10
_AUTH_CACHE: Dict[str, Dict[str, Any]] = {}


def _offline_user(token: str) -> Optional[Dict[str, Any]]:
    """While runtimeforce.dev is unreachable, accept a server-signed offline token for this session."""
    from app.core.security.offline_entitlements import verify_offline_entitlements

    offline = verify_offline_entitlements(token)
    if not offline:
        return None
    logger.info("RuntimeForce unreachable; using signed offline entitlements")
    return {
        "id": offline["id"],
        "email": offline["email"],
        "tier": str(offline["entitlements"].get("plan") or "free"),
        "offline": True,
    }


class AuthVerificationUnavailable(Exception):
    """The SaaS authority could not be reached or returned a server error."""


class JWTAuthService:
    @staticmethod
    def get_local_user_id(user: Dict[str, Any]) -> str:
        """Use the verified email as the stable local SQLite ownership key."""
        return str(user.get("email") or "").strip().lower()

    @staticmethod
    async def verify_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
        """Ask the official SaaS server to verify the token signature and account."""
        if not token:
            return None
        token = token.removeprefix("Bearer ").strip()
        if not token:
            return None

        cache_key = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = time.monotonic()
        cached = _AUTH_CACHE.get(cache_key)
        if cached and now - cached["checked_at"] < AUTH_CACHE_TTL_SECONDS:
            return dict(cached["user"])

        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
                response = await client.get(
                    RUNTIMEFORCE_AUTH_URL,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                )
            if response.status_code in (401, 403):
                _AUTH_CACHE.pop(cache_key, None)
                logger.info("RuntimeForce rejected account token (HTTP %s)", response.status_code)
                return None
            if response.status_code != 200:
                logger.warning("RuntimeForce account verification unavailable (HTTP %s)", response.status_code)
                raise AuthVerificationUnavailable(
                    f"RuntimeForce authentication returned HTTP {response.status_code}"
                )
            data = response.json()
            if not isinstance(data, dict):
                raise AuthVerificationUnavailable("RuntimeForce authentication returned an invalid response")
            if not data.get("id") or data.get("is_active") is not True:
                return None
            email = str(data.get("email") or "").strip().lower()
            if not email:
                raise AuthVerificationUnavailable("RuntimeForce authentication response omitted account email")
            # SaaS UUID verifies the account; local IDE data uses the verified,
            # normalized email as its stable SQLite ownership key.
            user = {
                "id": str(data["id"]),
                "email": email,
                "tier": str(data.get("tier") or "free"),
            }
            _AUTH_CACHE[cache_key] = {"checked_at": now, "user": user}
            if len(_AUTH_CACHE) > 512:
                oldest = sorted(_AUTH_CACHE, key=lambda key: _AUTH_CACHE[key]["checked_at"])[:128]
                for key in oldest:
                    _AUTH_CACHE.pop(key, None)
            return user
        except AuthVerificationUnavailable:
            offline_user = _offline_user(token)
            if offline_user:
                return offline_user
            raise
        except Exception as exc:
            logger.warning("RuntimeForce account verification failed (%s)", type(exc).__name__)
            offline_user = _offline_user(token)
            if offline_user:
                return offline_user
            raise AuthVerificationUnavailable("RuntimeForce account verification is temporarily unavailable") from exc

    @staticmethod
    def extract_user_from_jwt(token: Optional[str]) -> Optional[str]:
        """Unverified local JWT decoding is intentionally disabled."""
        return None

    @staticmethod
    def extract_plan_from_jwt(token: Optional[str]) -> str:
        """Plan claims are never trusted from a locally decoded JWT."""
        return "free"

    @classmethod
    async def get_current_user(
        cls,
        request: Request,
        credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    ) -> str:
        token = credentials.credentials if credentials and credentials.credentials else None
        if not token:
            authorization = request.headers.get("authorization", "")
            if authorization.lower().startswith("bearer "):
                token = authorization[7:].strip()
        if not token:
            token = request.cookies.get("access_token") or request.cookies.get("jwt_token")

        try:
            user = await cls.verify_token(token)
        except AuthVerificationUnavailable:
            # Do not misreport a control-plane outage as an invalid user token.
            raise HTTPException(
                status_code=503,
                detail="RuntimeForce authentication service is temporarily unavailable",
                headers={"Retry-After": "30"},
            ) from None
        email = str(user.get("email") or "").strip().lower() if user else ""
        if not email:
            raise HTTPException(status_code=401, detail="Authentication required")
        return email


def require_authenticated_user(user_id: str = Depends(JWTAuthService.get_current_user)) -> str:
    return user_id
