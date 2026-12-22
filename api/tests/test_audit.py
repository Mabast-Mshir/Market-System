from datetime import date, time
from uuid import uuid4

import pytest
from factories import make_store, system_ctx
from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError

from supermarket.audit import service as audit
from supermarket.audit.models import AuditLog
from supermarket.core.errors import ValidationFailed


def test_record_persists_entry(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    entry_id = audit.record(
        ctx,
        action="test.done",
        entity_type="thing",
        entity_id="t1",
        before={"a": 1},
        after={"a": 2},
        reason="because",
    )
    row = db.execute(select(AuditLog).where(AuditLog.id == entry_id)).scalar_one()
    assert (row.action, row.before, row.after, row.reason, row.store_id) == (
        "test.done",
        {"a": 1},
        {"a": 2},
        "because",
        store.id,
    )
    assert row.occurred_at == clock.now()


def test_record_serialises_uuid_datetime_date_time(db, clock):
    ctx = system_ctx(db, clock)
    some_id = uuid4()
    entry_id = audit.record(
        ctx,
        action="t",
        entity_type="t",
        entity_id=some_id,
        after={"d": date(2026, 1, 2), "t": time(4), "n": clock.now(), "u": some_id},
    )
    row = db.execute(select(AuditLog).where(AuditLog.id == entry_id)).scalar_one()
    assert row.after == {
        "d": "2026-01-02",
        "t": "04:00:00",
        "n": "2026-12-18T10:00:00+00:00",
        "u": str(some_id),
    }
    assert row.entity_id == str(some_id)


def test_store_created_is_audited(db, clock):
    store = make_store(db, clock)
    assert (
        db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "store.created", AuditLog.entity_id == str(store.id))
        )
        == 1
    )


@pytest.mark.parametrize("sql", ["update audit_log set reason = 'x'", "delete from audit_log"])
def test_app_role_cannot_modify_audit_log(db, sql):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(sql))


def test_invalid_timezone_rejected(db, clock):
    with pytest.raises(ValidationFailed) as exc:
        make_store(db, clock, timezone="Mars/Olympus")
    assert exc.value.code == "invalid_timezone"


def test_missing_before_is_sql_null(db, clock):
    ctx = system_ctx(db, clock)
    entry_id = audit.record(ctx, action="t", entity_type="t", entity_id="1", after={"a": 1})
    row = db.execute(
        text("select before is null as b, after is not null as a from audit_log where id = :i"),
        {"i": entry_id},
    ).one()
    assert (row.b, row.a) == (True, True)


def test_audit_records_till_and_approver(db, clock):
    from dataclasses import replace

    store = make_store(db, clock)
    till_id, approver = uuid4(), uuid4()
    ctx = replace(system_ctx(db, clock, store.id), till_id=till_id)
    entry_id = audit.record(ctx, action="t", entity_type="t", entity_id="1", approved_by=approver)
    row = db.execute(select(AuditLog).where(AuditLog.id == entry_id)).scalar_one()
    assert (row.till_id, row.approved_by) == (till_id, approver)
    plain = audit.record(system_ctx(db, clock), action="t", entity_type="t", entity_id="2")
    row = db.execute(select(AuditLog).where(AuditLog.id == plain)).scalar_one()
    assert (row.till_id, row.approved_by) == (None, None)


@pytest.mark.parametrize("column", ["till_id", "approved_by"])
def test_sm_app_cannot_update_audit_till_columns(db, column):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(f"update audit_log set {column} = null"))
