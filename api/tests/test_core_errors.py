from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from supermarket.app import create_app
from supermarket.core.clock import FixedClock
from supermarket.core.errors import (
    Conflict,
    DomainError,
    NotAuthenticated,
    NotFound,
    PermissionDenied,
    ValidationFailed,
)


@pytest.fixture
def client_with_raising_route(settings):
    app = create_app(settings)

    @app.get("/api/_raise")
    def _raise():
        raise NotFound("x")

    @app.get("/api/_raise_custom")
    def _raise_custom():
        raise Conflict("dup", code="barcode_taken", details={"barcode": "1"})

    @app.get("/api/_int/{n}")
    def _int(n: int):
        return {"n": n}

    return TestClient(app)


def test_domain_error_shape(client_with_raising_route):
    r = client_with_raising_route.get("/api/_raise")
    assert r.status_code == 404
    assert r.json() == {"error": {"code": "not_found", "message": "x", "details": None}}


def test_custom_code_and_details(client_with_raising_route):
    r = client_with_raising_route.get("/api/_raise_custom")
    assert r.status_code == 409
    assert r.json() == {
        "error": {"code": "barcode_taken", "message": "dup", "details": {"barcode": "1"}}
    }


def test_request_validation_error_shape(client_with_raising_route):
    r = client_with_raising_route.get("/api/_int/abc")
    assert r.status_code == 422
    body = r.json()["error"]
    assert body["code"] == "invalid_request"
    assert isinstance(body["details"], list) and body["details"]


@pytest.mark.parametrize(
    "cls,code,status",
    [
        (NotFound, "not_found", 404),
        (Conflict, "conflict", 409),
        (ValidationFailed, "validation_failed", 422),
        (PermissionDenied, "forbidden", 403),
        (NotAuthenticated, "not_authenticated", 401),
    ],
)
def test_error_classes(cls, code, status):
    err = cls("m")
    assert isinstance(err, DomainError)
    assert (err.code, err.status, err.message, err.details) == (code, status, "m", None)


def test_clock_is_stored_on_app_state(settings):
    clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    assert create_app(settings, clock=clock).state.clock is clock


def test_unknown_route_uses_error_shape(client_with_raising_route):
    r = client_with_raising_route.get("/api/nope")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"
    assert r.json()["error"]["details"] is None


def test_wrong_method_uses_error_shape(client_with_raising_route):
    r = client_with_raising_route.post("/api/health")
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"
    assert "allow" in r.headers


def test_unhandled_exception_is_generic_500(settings):
    app = create_app(settings)

    @app.get("/api/_boom")
    def _boom():
        raise RuntimeError("secret")

    r = TestClient(app, raise_server_exceptions=False).get("/api/_boom")
    assert r.status_code == 500
    assert r.json() == {
        "error": {"code": "internal_error", "message": "Internal server error", "details": None}
    }
    assert "secret" not in r.text
