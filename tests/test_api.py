from pathlib import Path

from fastapi.testclient import TestClient

import config
from app import app


client = TestClient(app)


def test_health():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_analysis_returns_503_when_auth_is_not_configured(monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_TOKEN", "")

    response = client.post("/api/v1/analyses")

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "API authentication is not configured."
    )


def test_analysis_rejects_missing_or_invalid_bearer_token(monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_TOKEN", "test-secret")

    response = client.post("/api/v1/analyses")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_analysis_rejects_too_many_files(monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_TOKEN", "test-secret")
    monkeypatch.setattr(config, "MAX_UPLOAD_FILES", 1)

    response = client.post(
        "/api/v1/analyses",
        headers={"Authorization": "Bearer test-secret"},
        files=[
            ("files", ("one.txt", b"first", "text/plain")),
            ("files", ("two.txt", b"second", "text/plain")),
        ],
    )

    assert response.status_code == 413


def test_analysis_rejects_oversized_file(monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_TOKEN", "test-secret")
    monkeypatch.setattr(config, "MAX_FILE_SIZE_MB", 0)

    response = client.post(
        "/api/v1/analyses",
        headers={"Authorization": "Bearer test-secret"},
        files=[
            ("files", ("quote.txt", b"some quotation text", "text/plain")),
        ],
    )

    assert response.status_code == 413


def test_analysis_rejects_total_upload_limit(monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_TOKEN", "test-secret")
    monkeypatch.setattr(config, "MAX_TOTAL_UPLOAD_SIZE_MB", 1)
    monkeypatch.setattr(config, "MAX_FILE_SIZE_MB", 5)

    response = client.post(
        "/api/v1/analyses",
        headers={"Authorization": "Bearer test-secret"},
        files=[
            ("files", ("quote.txt", b"x" * (1024 * 1024 + 1), "text/plain")),
        ],
    )

    assert response.status_code == 413


def test_analysis_rejects_oversized_query(monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_TOKEN", "test-secret")
    monkeypatch.setattr(config, "MAX_QUERY_CHARS", 5)

    response = client.post(
        "/api/v1/analyses",
        headers={"Authorization": "Bearer test-secret"},
        data={"query": "this query is too long"},
        files=[
            ("files", ("quote.txt", b"quotation", "text/plain")),
        ],
    )

    assert response.status_code == 413


def test_analysis_returns_safe_filename_and_success(monkeypatch):
    monkeypatch.setattr(config, "API_AUTH_TOKEN", "test-secret")

    class DummyAgent:
        def process_documents(self, paths, query, criteria, request_id=None):
            assert len(paths) == 1
            assert Path(paths[0]).read_text() == "quotation content"
            assert query == "Compare quotations"
            assert criteria == ["cost"]
            assert request_id == "quotesense-trace-123"
            return {"status": "success"}

    monkeypatch.setattr(
        "app.QuotationIntelligenceAgent",
        DummyAgent,
    )

    response = client.post(
        "/api/v1/analyses",
        headers={
            "Authorization": "Bearer test-secret",
            "X-Request-ID": "quotesense-trace-123",
        },
        data={
            "query": "Compare quotations",
            "criteria": "cost",
        },
        files=[
            (
                "files",
                ("../../quote.txt", b"quotation content", "text/plain"),
            ),
        ],
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert response.json()["uploaded_files"] == ["quote.txt"]

def test_request_size_limit_rejects_oversized_chunked_body():
    import asyncio

    from app import RequestBodySizeLimitMiddleware

    app_started = False
    body_fully_read = False
    sent_messages = []
    incoming = [
        {"type": "http.request", "body": b"1234", "more_body": True},
        {"type": "http.request", "body": b"5678", "more_body": False},
    ]

    async def downstream(scope, receive, send):
        nonlocal app_started, body_fully_read
        app_started = True
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] == "http.request" and not message.get("more_body", False):
                body_fully_read = True
                break

    async def receive():
        return incoming.pop(0)

    async def send(message):
        sent_messages.append(message)

    middleware = RequestBodySizeLimitMiddleware(
        downstream,
        max_bytes=5,
    )
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/analyses",
        "headers": [],
    }

    asyncio.run(middleware(scope, receive, send))

    assert app_started is True
    assert body_fully_read is False
    assert sent_messages[0]["status"] == 413
    assert b"Request body too large" in sent_messages[1]["body"]


def test_request_size_limit_rejects_declared_oversized_body_before_reading():
    import asyncio

    from app import RequestBodySizeLimitMiddleware

    downstream_called = False
    sent_messages = []

    async def downstream(scope, receive, send):
        nonlocal downstream_called
        downstream_called = True

    async def receive():
        raise AssertionError("Oversized declared body must be rejected before reading.")

    async def send(message):
        sent_messages.append(message)

    middleware = RequestBodySizeLimitMiddleware(downstream, max_bytes=5)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/analyses",
        "headers": [(b"content-length", b"6")],
    }

    asyncio.run(middleware(scope, receive, send))

    assert downstream_called is False
    assert sent_messages[0]["status"] == 413


def test_request_size_limit_rejects_duplicate_content_length_headers():
    import asyncio

    from app import RequestBodySizeLimitMiddleware

    downstream_called = False
    sent_messages = []

    async def downstream(scope, receive, send):
        nonlocal downstream_called
        downstream_called = True

    async def receive():
        raise AssertionError("Ambiguous request must be rejected before reading.")

    async def send(message):
        sent_messages.append(message)

    middleware = RequestBodySizeLimitMiddleware(downstream, max_bytes=10)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/analyses",
        "headers": [
            (b"content-length", b"3"),
            (b"content-length", b"9"),
        ],
    }

    asyncio.run(middleware(scope, receive, send))

    assert downstream_called is False
    assert sent_messages[0]["status"] == 400
    assert b"Ambiguous Content-Length" in sent_messages[1]["body"]


def test_analysis_returns_413_for_document_processing_limit(monkeypatch):
    from modules.document_processor import DocumentProcessingLimitError

    monkeypatch.setattr(config, "API_AUTH_TOKEN", "test-secret")

    class LimitedAgent:
        def process_documents(self, *args, **kwargs):
            raise DocumentProcessingLimitError(
                "PDF exceeds the configured page processing limit."
            )

    monkeypatch.setattr("app.QuotationIntelligenceAgent", LimitedAgent)

    response = client.post(
        "/api/v1/analyses",
        headers={"Authorization": "Bearer test-secret"},
        files=[("files", ("quote.txt", b"quotation", "text/plain"))],
    )

    assert response.status_code == 413
    assert response.json()["detail"] == (
        "PDF exceeds the configured page processing limit."
    )


def test_analysis_accepts_project_scoped_gateway_session(monkeypatch):
    import api_security

    monkeypatch.setattr(config, "API_AUTH_TOKEN", "")
    monkeypatch.setattr(api_security, "verify_gateway_session", lambda token: {"active": True, "project": "quotesense", "owner_scope": "a" * 64})

    class DummyAgent:
        def process_documents(self, paths, query, criteria, request_id=None):
            assert request_id is None
            return {"status": "success", "quotations": [], "scores": []}

    monkeypatch.setattr("app.QuotationIntelligenceAgent", DummyAgent)
    response = client.post(
        "/api/v1/analyses",
        headers={"X-LLM-Gateway-Token": "opaque-project-session"},
        data={"query": "Compare quotations", "criteria": "cost"},
        files=[("files", ("quote.txt", b"quotation content", "text/plain"))],
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"


def test_analysis_rejects_unverified_gateway_session(monkeypatch):
    import api_security
    from gateway_handoff import GatewayHandoffError

    monkeypatch.setattr(config, "API_AUTH_TOKEN", "")
    monkeypatch.setattr(api_security, "verify_gateway_session", lambda token: (_ for _ in ()).throw(GatewayHandoffError("The Gateway session is not authorized for QuoteSense.")))

    response = client.post(
        "/api/v1/analyses",
        headers={"X-LLM-Gateway-Token": "wrong-project-session"},
        files=[("files", ("quote.txt", b"quotation content", "text/plain"))],
    )

    assert response.status_code == 401



def test_ready_uses_the_configured_gateway_for_byok_without_a_global_api_key(monkeypatch):
    import requests

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setattr(
        config,
        "LLM_GATEWAY_URL",
        "https://portfolio-llm-gateway.onrender.com/v1",
    )
    requested = {}

    class GatewayResponse:
        def raise_for_status(self):
            return None

    def fake_get(url, timeout):
        requested.update(url=url, timeout=timeout)
        return GatewayResponse()

    monkeypatch.setattr(requests, "get", fake_get)
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "provider": "gateway",
        "mode": "BYOK",
    }
    assert requested == {
        "url": "https://portfolio-llm-gateway.onrender.com/v1/health",
        "timeout": 5,
    }


def test_ready_fails_closed_when_production_rate_limit_credentials_are_missing(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("UPSTASH_REDIS_REST_URL", raising=False)
    monkeypatch.delenv("UPSTASH_REDIS_REST_TOKEN", raising=False)
    monkeypatch.setattr(
        config,
        "LLM_GATEWAY_URL",
        "https://portfolio-llm-gateway.onrender.com/v1",
    )

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Production rate limiting is not configured."
    )


def test_ready_reports_gateway_unavailable_when_health_check_fails(monkeypatch):
    import requests

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setattr(
        config,
        "LLM_GATEWAY_URL",
        "https://portfolio-llm-gateway.onrender.com/v1",
    )

    def unavailable(*args, **kwargs):
        raise requests.ConnectionError("unavailable")

    monkeypatch.setattr(requests, "get", unavailable)
    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == "Portfolio Gateway is unavailable."
