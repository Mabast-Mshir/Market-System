from datetime import date

from sqlalchemy import text

from supermarket.core.partitions import ensure_monthly_partitions


def test_ensure_partitions_idempotent(owner_conn):
    first = ensure_monthly_partitions(
        owner_conn, "audit_log", start=date(2031, 1, 1), through=date(2031, 3, 1)
    )
    assert first == ["audit_log_p203101", "audit_log_p203102", "audit_log_p203103"]
    assert (
        ensure_monthly_partitions(
            owner_conn, "audit_log", start=date(2031, 1, 1), through=date(2031, 3, 1)
        )
        == []
    )


def test_year_boundary(owner_conn):
    names = ensure_monthly_partitions(
        owner_conn, "audit_log", start=date(2032, 11, 15), through=date(2033, 1, 3)
    )
    assert names == ["audit_log_p203211", "audit_log_p203212", "audit_log_p203301"]


def test_rows_in_default_partition_move_when_partition_created(owner_conn):
    owner_conn.execute(
        text(
            "insert into audit_log (id, occurred_at, actor_label, source, action, entity_type, "
            "entity_id) values (gen_random_uuid(), '2031-05-10T00:00Z', 't', 'cli', 'x', 'y', 'z')"
        )
    )
    assert owner_conn.scalar(text("select count(*) from audit_log_default")) == 1
    ensure_monthly_partitions(
        owner_conn, "audit_log", start=date(2031, 5, 1), through=date(2031, 5, 1)
    )
    assert owner_conn.scalar(text("select count(*) from audit_log_default")) == 0
    assert owner_conn.scalar(text("select count(*) from audit_log_p203105")) == 1
