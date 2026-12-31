"""Unit tests for Prometheus metrics endpoint and OpenTelemetry configuration."""

from __future__ import annotations

from fastapi.testclient import TestClient

from graph_intake.main import create_app


def test_metrics_endpoint_exposes_prometheus_series() -> None:
    """Verify /metrics exposes Prometheus text exposition format."""
    app = create_app()
    client = TestClient(app)
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert "sync_messages_total" in resp.text or "python_info" in resp.text
    assert "query_latency_seconds" in resp.text
