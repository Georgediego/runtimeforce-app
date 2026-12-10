"""R6: the diagnostics bundle is useful and never contains a key, token or .env value."""
import base64
import json
import logging

import pytest

from app.repository.conversation_db_repository import ConversationDBRepository
from app.repository.db_connection import DatabaseConnectionManager
from app.services.agent.context_guard import UsageMeter
from app.services.llm.llm_rotation_service import LLMRotationService
from app.services.support import diagnostics_bundle as diag

MASTER = b"runtimeforce-test-master-key-32!"
PROVIDER_KEYS = {
    "groq": "gsk_PLANTEDgroqKEY1234567890abcdefXYZ",
    "openrouter": "sk-or-v1-0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcd",
    "gemini": "AIzaSyPLANTED-gemini-key_0123456789abcd",
    "custom": "plainkey-ZZ-unique-998877",  # no known shape: only exact matching can catch it
}
ENV = {
    "RF_LICENSE_TOKEN": "lic-PLANTED-token-value-42",
    "DATABASE_PASSWORD": "hunter2-PLANTED-pw",
    "CREEM_WEBHOOK_SECRET": "whsec_PLANTED_webhook_secret_77",
    "EMAIL_AUTH_HEADER": "auth-PLANTED-header-5",
}
JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJnZW9yZ2UifQ.c2lnbmF0dXJlLXBsYW50ZWQtMTIz"
PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ\n-----END OPENSSH PRIVATE KEY-----"
URL_PASSWORD = "s3cr3tPLANTEDpass"
FREEFORM = [JWT, "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ", URL_PASSWORD, "Zm9vYmFyYmF6cXV4UExBTlRFRHRva2VuMTIzNDU2Nzg5MA"]


class KeyService:
    def get_decrypted_keys(self, user_id):
        return dict(PROVIDER_KEYS) if user_id == "george" else {}


class Coordinator:
    def __init__(self):
        self._usage_meter = UsageMeter(path=None)
        self._usage_meter.record("t", input_tokens=1234, output_tokens=56)


class Container:
    def __init__(self, db):
        self.db_manager = db
        self.byok_key_service = KeyService()
        self.llm_rotation_service = LLMRotationService()
        self.agent_loop_coordinator = Coordinator()


@pytest.fixture
def container(tmp_path, monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    db = DatabaseConnectionManager(str(tmp_path / "runtime.db"), master_key=MASTER)
    conn = db.get_connection()
    for provider in PROVIDER_KEYS:
        conn.execute("INSERT INTO provider_keys (provider, key_enc, user_id) VALUES (?, ?, ?)", (provider, "enc", "george"))
    conn.commit()
    c = Container(db)
    # secrets leak into provider errors, cooldown reasons, traces and logs
    c.llm_rotation_service.report_failure(
        "groq/m", "groq", f"litellm.AuthenticationError: Invalid API Key {PROVIDER_KEYS['groq']}")
    c.llm_rotation_service.report_failure(
        "custom/m", "custom", f"litellm.RateLimitError: 429 for key {PROVIDER_KEYS['custom']}")
    repo = ConversationDBRepository(db)
    repo.append_trace("chat-secret-id-1", "ERROR", f"openrouter rejected {PROVIDER_KEYS['openrouter']} at https://x.dev/v1?key={PROVIDER_KEYS['gemini']}")
    repo.append_trace("chat-secret-id-1", "TRY", "groq/llama-3.3-70b-versatile")
    repo.append_trace("chat-secret-id-2", "ERROR", f"license {ENV['RF_LICENSE_TOKEN']} master {MASTER.hex()}")
    diag.install_log_capture()
    log = logging.getLogger("runtimeforce.test.diag")
    log.error("request failed: Authorization: Bearer %s", JWT)
    log.error("ssh key loaded:\n%s", PEM)
    log.warning("proxy https://george:%s@proxy.local:8080 failed", URL_PASSWORD)
    log.warning("env dump DATABASE_PASSWORD=%s CREEM_WEBHOOK_SECRET=%s", ENV["DATABASE_PASSWORD"], ENV["CREEM_WEBHOOK_SECRET"])
    log.warning("master %s / %s", MASTER.decode(), base64.b64encode(MASTER).decode())
    log.warning("opaque blob %s", FREEFORM[3])
    log.warning("custom header %s", ENV["EMAIL_AUTH_HEADER"])
    return c


def test_bundle_contains_no_secret_values(container):
    text = diag.bundle_text(container)
    planted = [*PROVIDER_KEYS.values(), *ENV.values(), *FREEFORM, MASTER.decode(), MASTER.hex(),
               base64.b64encode(MASTER).decode(), "chat-secret-id-1"]
    leaked = [value for value in planted if value in text]
    assert leaked == []
    for fragment in ("PLANTED", "hunter2", "plainkey-ZZ", "BEGIN OPENSSH"):
        assert fragment not in text, fragment


def test_bundle_is_useful(container):
    bundle = json.loads(diag.bundle_text(container))
    assert bundle["versions"]["python"] and "litellm" in bundle["versions"]
    assert {c["name"] for c in bundle["health"]["checks"]} >= {"database", "encryption_key"}
    assert "groq" in bundle["providers"]["permanent_failures"]
    assert bundle["usage"]["input"] == 1234
    assert len(bundle["recent_tasks"]) == 2
    assert any(e["text"] == "groq/llama-3.3-70b-versatile" for t in bundle["recent_tasks"] for e in t["events"])
    assert any("request failed" in line for line in bundle["recent_log"])


@pytest.mark.parametrize("line,kept", [
    ("model groq/llama-3.3-70b-versatile failed: 503", "groq/llama-3.3-70b-versatile"),
    ("retry in 21 s after rate limit", "retry in 21 s"),
    ("api_key=abcdef123456", "api_key=[REDACTED]"),
    ("postgres://u:pw123456@db/x", "postgres://[REDACTED]db/x"),
])
def test_redactor_keeps_diagnostic_text(line, kept):
    assert kept in diag.Redactor().text(line)


def test_endpoint_requires_login_and_serves_the_bundle(monkeypatch, container):
    from fastapi.testclient import TestClient
    from app import main
    from app.core.security.jwt_auth_service import require_authenticated_user

    client = TestClient(main.app)
    monkeypatch.setattr(main.container, "db_manager", container.db_manager)
    unauthenticated = client.get("/api/v1/support/diagnostics")
    assert unauthenticated.status_code in (401, 403)
    main.app.dependency_overrides[require_authenticated_user] = lambda: "george"
    try:
        response = client.get("/api/v1/support/diagnostics")
    finally:
        main.app.dependency_overrides.clear()
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert MASTER.decode() not in response.text and json.loads(response.text)["versions"]
