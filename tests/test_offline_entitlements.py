"""Offline use: only server-signed, unexpired tokens bound to this session are trusted."""
import asyncio
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.security import jwt_auth_service as auth
from app.core.security import offline_entitlements as oe
from app.services.billing import license_service as ls


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return private, public


SERVER_PRIVATE, SERVER_PUBLIC = _keypair()
OTHER_PRIVATE, _ = _keypair()
ENTITLEMENTS = {"plan": "pro", "features": {"terminal": True}, "limits": {"max_projects": 5}}


def _token(access="acc", private=SERVER_PRIVATE, exp_in=3600, **overrides):
    now = int(time.time())
    claims = {"type": "offline_entitlements", "iss": "runtimeforce.dev", "aud": "runtimeforce-app",
              "sub": "user-1", "email": "a@b.dev", "ath": oe.access_token_hash(access),
              "iat": now, "exp": now + exp_in, "entitlements": ENTITLEMENTS}
    claims.update(overrides)
    return jwt.encode(claims, private, algorithm="RS256")


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(oe, "_state_dir", lambda: tmp_path)
    auth._AUTH_CACHE.clear()
    return tmp_path


def _pin():
    (oe._state_dir() / "offline_public_key.pem").write_text(SERVER_PUBLIC)


def test_valid_signed_token_is_accepted():
    _pin()
    oe.store_offline_token("acc", _token())
    result = oe.verify_offline_entitlements("acc")
    assert result["email"] == "a@b.dev"
    assert result["entitlements"]["features"] == {"terminal": True}


@pytest.mark.parametrize("token,presented", [
    (lambda: _token(exp_in=-10), "acc"),                       # expired
    (lambda: _token(private=OTHER_PRIVATE), "acc"),            # forged signature
    (lambda: _token(access="other"), "acc"),                   # bound to another session (stored under acc)
    (lambda: _token(type="access"), "acc"),                    # wrong token type
    (lambda: _token(), "different-session"),                   # nothing stored for this session
])
def test_untrusted_tokens_are_rejected(token, presented):
    _pin()
    oe.store_offline_token("acc", token())
    assert oe.verify_offline_entitlements(presented) is None


def test_nothing_is_trusted_without_a_pinned_key():
    oe.store_offline_token("acc", _token())
    assert oe.verify_offline_entitlements("acc") is None


def test_server_without_offline_token_revokes_stored_one():
    _pin()
    oe.store_offline_token("acc", _token())
    oe.store_offline_token("acc", None)
    assert oe.verify_offline_entitlements("acc") is None


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _transport(handler):
    real = _REAL_ASYNC_CLIENT

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)
    return factory


def test_license_service_stores_token_online_and_uses_it_offline(monkeypatch):
    offline_token = _token()

    def online(request):
        if request.url.path.endswith("/offline-public-key"):
            return httpx.Response(200, json={"public_key": SERVER_PUBLIC})
        return httpx.Response(200, json={**ENTITLEMENTS, "offline_token": offline_token})

    def offline(request):
        raise httpx.ConnectError("unreachable")

    service = ls.LicenseService()
    monkeypatch.setattr(ls.httpx, "AsyncClient", _transport(online))
    monkeypatch.setattr(oe.httpx, "AsyncClient", _transport(online))
    first = asyncio.run(service.get_entitlements("acc"))
    assert first["valid"] is True and "offline_token" not in first
    assert oe.pinned_public_key() == SERVER_PUBLIC

    service = ls.LicenseService()  # fresh process: no in-memory cache
    monkeypatch.setattr(ls.httpx, "AsyncClient", _transport(offline))
    result = asyncio.run(service.get_entitlements("acc"))
    assert result["valid"] is True and result["offline"] is True
    assert result["features"] == {"terminal": True}

    denied = asyncio.run(service.get_entitlements("someone-else"))
    assert denied["valid"] is False


def test_auth_falls_back_to_signed_token_only_when_server_unreachable(monkeypatch):
    _pin()
    oe.store_offline_token("acc", _token())

    def offline(request):
        raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(auth.httpx, "AsyncClient", _transport(offline))
    user = asyncio.run(auth.JWTAuthService.verify_token("acc"))
    assert user == {"id": "user-1", "email": "a@b.dev", "tier": "pro", "offline": True}
    with pytest.raises(auth.AuthVerificationUnavailable):
        asyncio.run(auth.JWTAuthService.verify_token("unknown"))

    def rejected(request):
        return httpx.Response(401, json={})

    monkeypatch.setattr(auth.httpx, "AsyncClient", _transport(rejected))
    assert asyncio.run(auth.JWTAuthService.verify_token("acc")) is None  # server says no: no offline override


# --- key refresh and rotation -------------------------------------------------

ROTATED_PRIVATE, ROTATED_PUBLIC = _keypair()


def _key_server(monkeypatch, public_key, calls):
    def handler(request):
        calls.append(request.url.path)
        if public_key is None:
            raise httpx.ConnectError("unreachable")
        return httpx.Response(200, json={"public_key": public_key})
    monkeypatch.setattr(oe.httpx, "AsyncClient", _transport(handler))


def _age_cache(seconds):
    import json
    cache = json.loads((oe._state_dir() / "offline_public_keys.json").read_text())
    for entry in cache["keys"]:
        entry["fetched_at"] -= seconds
        if entry.get("retired_at"):
            entry["retired_at"] -= seconds
    cache["last_fetch"] -= seconds
    (oe._state_dir() / "offline_public_keys.json").write_text(json.dumps(cache))


def test_legacy_pinned_key_is_migrated_and_refreshed(monkeypatch):
    _pin()
    calls = []
    _key_server(monkeypatch, SERVER_PUBLIC, calls)
    assert asyncio.run(oe.ensure_public_key_pinned()) == SERVER_PUBLIC
    assert calls and not (oe._state_dir() / "offline_public_key.pem").exists()
    oe.store_offline_token("acc", _token())
    assert oe.verify_offline_entitlements("acc")["email"] == "a@b.dev"


def test_fresh_key_is_not_refetched_but_an_expired_cache_is(monkeypatch):
    calls = []
    _key_server(monkeypatch, SERVER_PUBLIC, calls)
    asyncio.run(oe.ensure_public_key_pinned())
    asyncio.run(oe.ensure_public_key_pinned(_token()))
    assert len(calls) == 1  # fresh cache, token signed by the known key
    _age_cache(oe.KEY_MAX_AGE + 60)
    asyncio.run(oe.ensure_public_key_pinned())
    assert len(calls) == 2


def test_expired_cache_keeps_working_offline(monkeypatch):
    calls = []
    _key_server(monkeypatch, SERVER_PUBLIC, calls)
    asyncio.run(oe.ensure_public_key_pinned())
    oe.store_offline_token("acc", _token())
    _age_cache(oe.KEY_MAX_AGE * 10)
    _key_server(monkeypatch, None, calls)  # server unreachable
    assert asyncio.run(oe.ensure_public_key_pinned()) == SERVER_PUBLIC
    assert oe.verify_offline_entitlements("acc")["email"] == "a@b.dev"


def test_rotated_key_is_fetched_when_a_new_token_uses_it(monkeypatch):
    calls = []
    _key_server(monkeypatch, SERVER_PUBLIC, calls)
    asyncio.run(oe.ensure_public_key_pinned())
    oe.store_offline_token("old-session", _token(access="old-session"))
    _age_cache(oe.KEY_REFETCH_MIN_INTERVAL + 5)  # rotation happens after the old token was issued
    _key_server(monkeypatch, ROTATED_PUBLIC, calls)
    new_token = _token(private=ROTATED_PRIVATE)
    assert asyncio.run(oe.ensure_public_key_pinned(new_token)) == ROTATED_PUBLIC
    assert len(calls) == 2  # fresh cache, but an unknown signer forces a refetch
    oe.store_offline_token("acc", new_token)
    assert oe.verify_offline_entitlements("acc")["email"] == "a@b.dev"
    # a token issued before the rotation still verifies with the retired key
    assert oe.verify_offline_entitlements("old-session")["email"] == "a@b.dev"


def test_retired_key_does_not_vouch_for_newer_tokens_or_forever(monkeypatch):
    calls = []
    _key_server(monkeypatch, SERVER_PUBLIC, calls)
    asyncio.run(oe.ensure_public_key_pinned())
    _age_cache(oe.KEY_REFETCH_MIN_INTERVAL + 5)
    _key_server(monkeypatch, ROTATED_PUBLIC, calls)
    asyncio.run(oe.ensure_public_key_pinned(_token(private=ROTATED_PRIVATE)))
    oe.store_offline_token("acc", _token(iat=int(time.time()) + 2))  # old key, issued after the rotation
    assert oe.verify_offline_entitlements("acc") is None
    oe.store_offline_token("old", _token(access="old", iat=int(time.time()) - 60))
    assert oe.verify_offline_entitlements("old") is not None
    _age_cache(oe.PREVIOUS_KEY_GRACE + 60)
    assert oe.verify_offline_entitlements("old") is None


def test_rotation_refetch_is_rate_limited(monkeypatch):
    calls = []
    _key_server(monkeypatch, SERVER_PUBLIC, calls)
    asyncio.run(oe.ensure_public_key_pinned())
    forged = _token(private=OTHER_PRIVATE)
    for _ in range(5):
        asyncio.run(oe.ensure_public_key_pinned(forged))
    assert len(calls) == 1  # unknown signer, but refetched at most once per interval
    _age_cache(oe.KEY_REFETCH_MIN_INTERVAL + 1)
    asyncio.run(oe.ensure_public_key_pinned(forged))
    assert len(calls) == 2
    oe.store_offline_token("acc", forged)
    assert oe.verify_offline_entitlements("acc") is None


def test_server_rejecting_or_sending_junk_keeps_the_cached_key(monkeypatch):
    calls = []
    _key_server(monkeypatch, SERVER_PUBLIC, calls)
    asyncio.run(oe.ensure_public_key_pinned())
    _age_cache(oe.KEY_MAX_AGE + 1)
    _key_server(monkeypatch, "-----BEGIN PRIVATE KEY-----junk", calls)
    assert asyncio.run(oe.ensure_public_key_pinned()) == SERVER_PUBLIC
    assert oe.pinned_public_key() == SERVER_PUBLIC


def test_license_service_picks_up_a_rotated_key_then_works_offline(monkeypatch):
    calls = []
    _key_server(monkeypatch, SERVER_PUBLIC, calls)
    asyncio.run(oe.ensure_public_key_pinned())  # pinned before the rotation
    _age_cache(oe.KEY_REFETCH_MIN_INTERVAL + 5)
    rotated_token = _token(private=ROTATED_PRIVATE)

    def online(request):
        if request.url.path.endswith("/offline-public-key"):
            return httpx.Response(200, json={"public_key": ROTATED_PUBLIC})
        return httpx.Response(200, json={**ENTITLEMENTS, "offline_token": rotated_token})

    monkeypatch.setattr(ls.httpx, "AsyncClient", _transport(online))
    monkeypatch.setattr(oe.httpx, "AsyncClient", _transport(online))
    assert asyncio.run(ls.LicenseService().get_entitlements("acc"))["valid"] is True
    assert oe.pinned_public_key() == ROTATED_PUBLIC

    def offline(request):
        raise httpx.ConnectError("unreachable")
    monkeypatch.setattr(ls.httpx, "AsyncClient", _transport(offline))
    monkeypatch.setattr(oe.httpx, "AsyncClient", _transport(offline))
    result = asyncio.run(ls.LicenseService().get_entitlements("acc"))
    assert result["valid"] is True and result["offline"] is True
