"""Tests that the OpenAPI schema exposes typed request/response models."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_openapi_json_is_served(client: TestClient) -> None:
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    assert resp.json()["openapi"].startswith("3.")


def test_docs_page_is_served(client: TestClient) -> None:
    resp = client.get("/docs")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]


def test_envelope_models_are_in_components(client: TestClient) -> None:
    """The typed envelope models must appear in the OpenAPI components."""
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    names = set(schemas)
    assert any("HealthData" in n for n in names)
    assert any("ErrorEnvelope" in n for n in names)
    assert any("SuccessEnvelope" in n for n in names)


def test_health_route_declares_typed_responses(client: TestClient) -> None:
    """/health advertises a typed success model and error responses."""
    spec = client.get("/openapi.json").json()
    health = spec["paths"]["/health"]["get"]
    assert "200" in health["responses"]
    # Error responses should be advertised for discoverability.
    for status in ("422", "500", "503"):
        assert status in health["responses"]
    # The 200 response must reference a schema, not be untyped.
    content = health["responses"]["200"]["content"]["application/json"]
    assert "$ref" in content["schema"] or "allOf" in content["schema"]
