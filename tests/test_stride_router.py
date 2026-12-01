"""Tests for STRIDE API endpoints (/stride and /stride/analyze)."""
from datetime import datetime
from fastapi.testclient import TestClient
import pytest

import main


@pytest.fixture
def client():
    return TestClient(main.create_app())


@pytest.fixture
def sample_dfd():
    return {
        "repository": "test-org/test-repo",
        "elements": [
            {
                "id": "proc_auth",
                "name": "AuthService",
                "type": "process",
                "properties": {
                    "has_authentication": False,
                    "has_authorization": False,
                },
            },
            {
                "id": "ds_users",
                "name": "UsersDatabase",
                "type": "data_store",
                "technology": "postgresql",
                "properties": {
                    "isEncrypted": False,
                    "stores_pii": True,
                },
            },
        ],
        "data_flows": [
            {
                "id": "flow_1",
                "name": "UserCredentials",
                "source": "proc_auth",
                "target": "ds_users",
                "protocol": "tcp",
                "properties": {
                    "isEncrypted": False,
                },
            }
        ],
    }


def test_post_stride_analyze_endpoint(client, sample_dfd):
    from app.schemas.stride import StrideReport

    response = client.post("/stride/analyze", json=sample_dfd)
    assert response.status_code == 200
    data = response.json()
    assert data["repository"] == "test-org/test-repo"
    assert data["total_findings"] > 0
    assert "summary_by_category" in data
    assert "summary_by_severity" in data
    assert "actionable_vulnerabilities" in data
    assert "architectural_recommendations" in data
    assert "stride_matrix" in data

    report = StrideReport(**data)
    assert len(data["findings"]) == report.total_findings
    for finding in data["findings"]:
        assert finding["base_severity"] in {"Critical", "High", "Medium", "Low"}
        assert finding["exposure_level"] in {"High", "Medium", "Low"}
        assert isinstance(finding["risk_rationale"], str)
        assert finding["risk_rationale"] != ""
        assert f"Base: {finding['base_severity']}" in finding["risk_rationale"]
        assert f"Exposure: {finding['exposure_level']}" in finding["risk_rationale"]
        assert f"-> {finding['severity']}" in finding["risk_rationale"]


def test_post_stride_analyze_with_nodes_edges(client):
    dfd_graph = {
        "repository": {"owner": "test-owner", "repo": "test-repo"},
        "nodes": [
            {
                "id": "p1",
                "name": "API Gateway",
                "kind": "process",
                "extra": {"properties": {"has_authentication": True}},
            }
        ],
        "edges": [],
    }
    response = client.post("/stride/analyze", json=dfd_graph)
    assert response.status_code == 200
    data = response.json()
    assert data["repository"] == "test-owner/test-repo"
    assert "summary_by_category" in data


def test_get_stride_invalid_url(client):
    response = client.get("/stride?url=invalid-url")
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid URL"


def test_get_stride_with_cached_dfd(client):
    sample_cached = {
        "schema_version": "1",
        "repository": {"owner": "test-org", "repo": "test-repo"},
        "level": "detail",
        "nodes": [
            {
                "id": "p1",
                "kind": "process",
                "name": "main_app",
                "path": "app/main.py",
                "provenance": {"source": "code", "confidence": "high", "evidence": [{}]},
            }
        ],
        "edges": [],
        "meta": {"producer": "backend-detail", "generated_at": datetime.now().isoformat()},
    }

    key = ("test-org", "test-repo", "directory")
    client.app.state.guard.cache.set(key, sample_cached)

    response = client.get("/stride?url=https://github.com/test-org/test-repo")
    assert response.status_code == 200
    data = response.json()
    assert data["repository"] == "test-org/test-repo"
    assert "total_findings" in data
    assert "findings" in data


def test_get_stride_rate_limit(client, monkeypatch):
    monkeypatch.setattr(client.app.state.guard.limiter, "check", lambda cid: 5.0)
    response = client.get("/stride?url=https://github.com/test-org/rate-limit-repo")
    assert response.status_code == 429
    assert response.json()["detail"] == "Too many requests: please try again later"


def test_get_stride_server_busy(client, monkeypatch):
    monkeypatch.setattr(client.app.state.guard.limiter, "check", lambda cid: 0.0)

    async def mock_lease():
        return None

    monkeypatch.setattr(client.app.state.guard, "lease", mock_lease)
    response = client.get("/stride?url=https://github.com/test-org/busy-repo")
    assert response.status_code == 503
    assert response.json()["detail"] == "Server busy: please try again later"


def test_get_stride_github_error_translated(client, monkeypatch):
    from app.services.github import GitHubError

    async def mock_fail(*args, **kwargs):
        raise GitHubError(404, "Repositório não encontrado ou privado")

    monkeypatch.setattr("app.routers.stride._analyse_repository", mock_fail)
    response = client.get("/stride?url=https://github.com/test-org/nonexistent")
    assert response.status_code == 404
    assert response.json()["detail"] == "Repository not found or private"


def test_get_stride_http_error(client, monkeypatch):
    import httpx

    async def mock_fail(*args, **kwargs):
        raise httpx.ConnectError("Network failure")

    monkeypatch.setattr("app.routers.stride._analyse_repository", mock_fail)
    response = client.get("/stride?url=https://github.com/test-org/network-error")
    assert response.status_code == 502
    assert response.json()["detail"] == "Failed to contact GitHub"

