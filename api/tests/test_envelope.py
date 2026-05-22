"""Tests for the response/error envelope and pagination helpers."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.errors import ErrorCode
from app.models import (
    ErrorEnvelope,
    PaginationMeta,
    SuccessEnvelope,
    paginated,
    success,
)


def test_success_helper_shape() -> None:
    env = success({"value": 1}, meta={"k": "v"})
    assert env == {
        "ok": True,
        "account": "default",
        "data": {"value": 1},
        "meta": {"k": "v"},
    }


def test_success_envelope_model_validates() -> None:
    model = SuccessEnvelope[dict].model_validate(success({"a": 1}))
    assert model.ok is True
    assert model.data == {"a": 1}


def test_paginated_helper_includes_pagination_meta() -> None:
    env = paginated(["a", "b"], limit=50, offset=0, has_more=False)
    meta = env["meta"]
    assert meta["limit"] == 50
    assert meta["offset"] == 0
    assert meta["has_more"] is False
    assert meta["count"] == 2
    # The meta object must satisfy the typed PaginationMeta schema.
    PaginationMeta.model_validate(meta)


def test_error_envelope_model() -> None:
    env = ErrorEnvelope.model_validate(
        {
            "ok": False,
            "error": {
                "code": ErrorCode.not_found,
                "message": "missing",
                "details": {},
            },
        }
    )
    assert env.ok is False
    assert env.error.code == ErrorCode.not_found


def test_pagination_meta_rejects_negative_values() -> None:
    with pytest.raises(ValueError):
        PaginationMeta(limit=-1, offset=0, has_more=False)


def test_unknown_route_returns_error_envelope(client: TestClient) -> None:
    resp = client.get("/does-not-exist")
    assert resp.status_code == 404
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == ErrorCode.not_found.value


def test_method_not_allowed_returns_error_envelope(client: TestClient) -> None:
    resp = client.post("/health")
    assert resp.status_code == 405
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == ErrorCode.method_not_allowed.value
