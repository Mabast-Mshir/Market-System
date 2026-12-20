from datetime import datetime, timedelta

import pytest
from factories import make_tax_class, system_ctx
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from supermarket.audit.models import AuditLog
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.pricing import tax_service


def err(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


def test_create_class_first_rate_is_current(db, clock):
    tc = make_tax_class(db, clock, code="STD", rate="15")
    assert tax_service.current_rate_bp(db, tc.id, clock.now()) == 1500


def test_duplicate_code_conflicts(db, clock):
    make_tax_class(db, clock, code="STD")
    with pytest.raises(Conflict):
        make_tax_class(db, clock, code="STD")


def test_invalid_rate_is_validation_error(db, clock):
    with pytest.raises(ValidationFailed) as exc:
        make_tax_class(db, clock, code="BAD", rate="100.5")
    assert exc.value.code == "invalid_rate"


def test_unknown_class_not_found(db, clock):
    with pytest.raises(NotFound):
        tax_service.schedule_rate(
            system_ctx(db, clock), "NOPE", rate_percent="5", effective_from=None
        )


@pytest.mark.parametrize("sql", ["update tax_rates set rate_bp = 1", "delete from tax_rates"])
def test_app_role_cannot_modify_tax_rates(db, clock, sql):
    make_tax_class(db, clock)
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(sql))


def test_scheduled_rate_applies_when_due(client_as, db, clock):
    admin = client_as("admin")
    assert (
        admin.post(
            "/api/tax-classes", json={"code": "STD", "name": "Standard", "rate_percent": "15"}
        ).status_code
        == 201
    )
    start = clock.now() + timedelta(minutes=30)
    r = admin.post(
        "/api/tax-classes/STD/rates",
        json={"rate_percent": "10", "effective_from": start.isoformat()},
    )
    assert r.status_code == 201, r.text
    row = next(c for c in admin.get("/api/tax-classes").json() if c["code"] == "STD")
    assert row["current_rate_bp"] == 1500
    assert [s["rate_bp"] for s in row["scheduled"]] == [1000]
    assert datetime.fromisoformat(row["scheduled"][0]["effective_from"]) == start
    clock.advance(timedelta(minutes=31))
    row = next(c for c in admin.get("/api/tax-classes").json() if c["code"] == "STD")
    assert row["current_rate_bp"] == 1000 and row["scheduled"] == []


def test_rate_without_start_is_effective_now(client_as, clock):
    admin = client_as("admin")
    admin.post("/api/tax-classes", json={"code": "STD", "name": "Standard", "rate_percent": "15"})
    clock.advance(timedelta(seconds=5))
    r = admin.post("/api/tax-classes/STD/rates", json={"rate_percent": "12"})
    assert r.status_code == 201, r.text
    row = next(c for c in admin.get("/api/tax-classes").json() if c["code"] == "STD")
    assert row["current_rate_bp"] == 1200


def test_cannot_schedule_rate_in_past(client_as, clock):
    admin = client_as("admin")
    admin.post("/api/tax-classes", json={"code": "STD", "name": "Standard", "rate_percent": "15"})
    past = clock.now() - timedelta(seconds=2)
    err(
        admin.post(
            "/api/tax-classes/STD/rates",
            json={"rate_percent": "10", "effective_from": past.isoformat()},
        ),
        422,
        "effective_in_past",
    )
    ok = clock.now() - timedelta(milliseconds=500)
    assert (
        admin.post(
            "/api/tax-classes/STD/rates",
            json={"rate_percent": "10", "effective_from": ok.isoformat()},
        ).status_code
        == 201
    )


def test_naive_effective_from_rejected(client_as):
    admin = client_as("admin")
    admin.post("/api/tax-classes", json={"code": "STD", "name": "Standard", "rate_percent": "15"})
    err(
        admin.post(
            "/api/tax-classes/STD/rates",
            json={"rate_percent": "10", "effective_from": "2030-01-01T00:00:00"},
        ),
        422,
        "invalid_request",
    )


def test_bad_rate_over_api(client_as):
    admin = client_as("admin")
    err(
        admin.post("/api/tax-classes", json={"code": "X", "name": "X", "rate_percent": "abc"}),
        422,
        "invalid_rate",
    )


def test_unknown_class_over_api(client_as):
    err(
        client_as("admin").post("/api/tax-classes/NOPE/rates", json={"rate_percent": "5"}),
        404,
        "not_found",
    )


def test_manager_cannot_manage_tax(client_as):
    m = client_as("manager")
    err(
        m.post("/api/tax-classes", json={"code": "STD", "name": "S", "rate_percent": "15"}),
        403,
        "forbidden",
    )
    err(m.post("/api/tax-classes/STD/rates", json={"rate_percent": "10"}), 403, "forbidden")


def test_cashier_can_view_but_unauthenticated_cannot(client_as, client):
    c = client_as("cashier")
    assert c.get("/api/tax-classes").status_code == 200
    err(client.__class__(client.app).get("/api/tax-classes"), 401, "not_authenticated")


def test_rate_change_audited(client_as, db, clock):
    admin = client_as("admin")
    admin.post("/api/tax-classes", json={"code": "STD", "name": "Standard", "rate_percent": "15"})
    admin.post("/api/tax-classes/STD/rates", json={"rate_percent": "10"})
    actions = list(
        db.scalars(
            select(AuditLog.action)
            .where(AuditLog.action.like("tax_%"))
            .order_by(AuditLog.occurred_at, AuditLog.id)
        )
    )
    assert sorted(actions) == ["tax_class.created", "tax_rate.scheduled", "tax_rate.scheduled"]
    sched = (
        db.execute(
            select(AuditLog)
            .where(AuditLog.action == "tax_rate.scheduled")
            .order_by(AuditLog.id.desc())
        )
        .scalars()
        .first()
    )
    assert sched.after["rate_bp"] == 1000 and sched.actor_label


def test_rates_scheduled_in_same_tick_latest_inserted_wins(db, clock):
    tc = make_tax_class(db, clock, code="TIE", rate="15")
    ctx = system_ctx(db, clock)
    tax_service.schedule_rate(ctx, "TIE", rate_percent="5", effective_from=None)
    tax_service.schedule_rate(ctx, "TIE", rate_percent="9", effective_from=None)
    assert tax_service.current_rate_bp(db, tc.id, clock.now()) == 900
    assert tax_service.list_tax_classes(db, clock.now())[0]["current_rate_bp"] == 900
