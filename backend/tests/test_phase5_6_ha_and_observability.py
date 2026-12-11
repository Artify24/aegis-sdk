"""Phase 5 & 6 backend tests: HA degraded mode, idempotent indexes, serverless mode, JSON logging, and /metrics."""

from __future__ import annotations

import asyncio
import json
import logging

from fastapi.testclient import TestClient

from app.database import setup_indexes
from app.main import app, validate_deployment_environment
from app.services.logging_service import (
    JsonStructuredFormatter,
    reset_log_correlation,
    set_log_correlation,
)
from app.services.metrics_service import reset_metrics
from app.services.redis_service import (
    get_redis_client,
    is_redis_in_backoff,
    mark_redis_healthy,
    mark_redis_unhealthy,
)


def test_5a_idempotent_setup_indexes_repeatable(fake_db):
    async def _run():
        await setup_indexes()
        await setup_indexes()

    asyncio.run(_run())


def test_5b_5c_redis_degraded_backoff_and_serverless_mode(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    mark_redis_healthy()
    assert is_redis_in_backoff() is False

    delay = mark_redis_unhealthy()
    assert delay >= 1.0
    assert is_redis_in_backoff() is True
    assert asyncio.run(get_redis_client()) is None

    mark_redis_healthy()
    assert is_redis_in_backoff() is False

    monkeypatch.setenv("VERCEL", "1")
    assert validate_deployment_environment() is True


def test_6a_structured_json_logging_and_prometheus_metrics(fake_db):
    reset_metrics()
    token = set_log_correlation(
        request_id="req-6a",
        workspace_id="ws-6a",
        execution_id="exec-6a",
        approval_id="apr-6a",
    )
    try:
        fmt = JsonStructuredFormatter()
        rec = logging.LogRecord(
            name="aegis.api",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Approval decided with Bearer secret_token_abc",
            args=(),
            exc_info=None,
        )
        parsed = json.loads(fmt.format(rec))
        assert parsed["request_id"] == "req-6a"
        assert parsed["workspace_id"] == "ws-6a"
        assert parsed["execution_id"] == "exec-6a"
        assert parsed["approval_id"] == "apr-6a"
        assert "secret_token_abc" not in parsed["message"]
    finally:
        reset_log_correlation(token)

    client = TestClient(app)
    r_hz = client.get("/healthz")
    assert r_hz.status_code == 200
    assert "X-Request-ID" in r_hz.headers

    r_metrics = client.get("/metrics")
    assert r_metrics.status_code == 200
    assert "http_requests_total" in r_metrics.text
    assert "http_request_duration_ms_count" in r_metrics.text
