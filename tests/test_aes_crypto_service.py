"""AES-256-GCM credential layer: keyed only by the local master key."""
import inspect

from app.core.security.aes_crypto_service import AESCryptoService


def test_signatures_have_no_session_token_parameter():
    for fn in (AESCryptoService.encrypt, AESCryptoService.decrypt, AESCryptoService._derive_key):
        assert "jwt_token" not in inspect.signature(fn).parameters


def test_round_trip_and_fresh_salt(monkeypatch):
    monkeypatch.setattr(AESCryptoService, "_get_or_create_master_key", classmethod(lambda cls: b"k" * 32))
    first = AESCryptoService.encrypt("sk-secret")
    second = AESCryptoService.encrypt("sk-secret")
    assert first != second
    assert AESCryptoService.decrypt(first) == "sk-secret"
    assert AESCryptoService.encrypt("") == "" and AESCryptoService.decrypt("") == ""
