"""Stage 1 health endpoint test.

The endpoint reports ``database: down`` gracefully when no DB is reachable,
so this runs without Postgres. It proves the app assembles and routes.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.main import create_app
from app.repositories.circulars import CircularRepository


def test_health_returns_ok_without_database() -> None:
    client = TestClient(create_app(), base_url="http://127.0.0.1")
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["env"] == "development"
    assert body["database"] in {"up", "down"}


def test_unknown_route_is_404() -> None:
    client = TestClient(create_app(), base_url="http://127.0.0.1")
    assert client.get("/api/does-not-exist").status_code == 404


def test_liveness_stays_up_when_readiness_has_no_database(monkeypatch) -> None:
    monkeypatch.setattr(CircularRepository, "ping", AsyncMock(return_value=False))
    client = TestClient(create_app(), base_url="http://127.0.0.1")
    live = client.get("/api/live")
    ready = client.get("/api/ready")
    assert live.status_code == 200
    assert live.json() == {"service": "regdelta", "status": "ok"}
    assert ready.status_code == 503
    assert ready.json()["ready"] is False
    assert ready.json()["retrieval_indexes_ready"] is False


def test_host_is_checked_even_without_a_workspace_profile(monkeypatch) -> None:
    monkeypatch.delenv("REGDELTA_WORKSPACE", raising=False)
    app = create_app()
    with TestClient(app, base_url="http://example.invalid") as client:
        assert client.get("/api/live").status_code == 400
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/live").status_code == 200
