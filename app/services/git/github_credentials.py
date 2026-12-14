"""
GitHub credentials for git operations run by RuntimeForce (agent tools, Git panel).

Order: the project's own Personal Access Token, then the GitHub account connected through the
RuntimeForce account (fetched from the SaaS credential bridge with the user's session token).
Tokens stay in memory only and are never written to disk, logs, prompts or command lines.
"""
from __future__ import annotations

import base64
import logging
import os
import time
from typing import Dict, Optional, Tuple

import httpx

logger = logging.getLogger("runtimeforce.service.git.credentials")

_TOKEN_TTL_SECONDS = 300.0
_session_bearers: Dict[str, str] = {}
_token_cache: Dict[str, Tuple[str, float]] = {}


def remember_session_bearer(user_id: str, bearer: str) -> None:
    """Called when a user authenticates a chat session, so agent tools can reach the bridge."""
    bearer = str(bearer or "").strip()
    if bearer.startswith("Bearer "):
        bearer = bearer[7:]
    if user_id and bearer:
        if _session_bearers.get(user_id) != bearer:
            _token_cache.pop(user_id, None)
        _session_bearers[user_id] = bearer


async def fetch_saas_github_token(bearer: Optional[str]) -> Optional[str]:
    bearer = str(bearer or "").strip()
    if bearer.startswith("Bearer "):
        bearer = bearer[7:]
    if not bearer:
        return None
    base_url = os.getenv("SAAS_URL", "https://runtimeforce.dev").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.get(
                f"{base_url}/api/v1/social/github/access-token",
                headers={"Authorization": f"Bearer {bearer}"},
            )
        if response.status_code == 200:
            return response.json().get("access_token") or None
    except Exception as exc:
        logger.warning("SaaS GitHub credential bridge unavailable: %s", type(exc).__name__)
    return None


def _project_pat(user_id: str, project_id: Optional[str]) -> Optional[str]:
    if not project_id:
        return None
    try:
        from app.container import container
        from app.core.security.aes_crypto_service import AESCryptoService

        project = container.project_repo.get_project(project_id, user_id) or {}
        if project.get("github_pat_enc"):
            return AESCryptoService.decrypt(project["github_pat_enc"]) or None
    except Exception as exc:
        logger.debug("Project PAT unavailable: %s", type(exc).__name__)
    return None


async def get_github_token(user_id: str, project_id: Optional[str] = None) -> Optional[str]:
    token = _project_pat(user_id, project_id)
    if token:
        return token
    cached = _token_cache.get(user_id)
    if cached and cached[1] > time.monotonic():
        return cached[0]
    token = await fetch_saas_github_token(_session_bearers.get(user_id))
    if token:
        _token_cache[user_id] = (token, time.monotonic() + _TOKEN_TTL_SECONDS)
    return token


def github_auth_header(token: str) -> str:
    raw = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return f"AUTHORIZATION: basic {raw}"
