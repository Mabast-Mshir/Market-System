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


def test_bounds_are_utc_regardless_of_session_timezone(owner_conn):
    owner_conn.execute(text("SET LOCAL TIME ZONE 'Asia/Baghdad'"))
    insert = text(
        "insert into audit_log (id, occurred_at, actor_label, source, action, entity_type, "
        "entity_id) values (gen_random_uuid(), CAST(:ts AS timestamptz), 't', 'cli', 'x', 'y', "
        ":tag)"
    )
    for ts, tag in (("2031-04-30T23:59:59Z", "april"), ("2031-05-01T00:00:00Z", "may")):
        owner_conn.execute(insert, {"ts": ts, "tag": tag})
    ensure_monthly_partitions(
        owner_conn, "audit_log", start=date(2031, 4, 1), through=date(2031, 5, 1)
    )
    sql = "select entity_id from audit_log_{} order by 1"
    assert owner_conn.scalars(text(sql.format("p203104"))).all() == ["april"]
    assert owner_conn.scalars(text(sql.format("p203105"))).all() == ["may"]
    # Bounds are printed in the session zone; read them in UTC to see the stored instant.
    owner_conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    bound = owner_conn.scalar(
        text(
            "select pg_get_expr(relpartbound, oid) from pg_class where relname = 'audit_log_p203105'"  # noqa: E501
        )
    )
    assert "2031-05-01 00:00:00+00'" in bound


def test_every_movement_partition_has_the_index_on_time(owner_conn):
    """The ones there were, the default one, and those attached later."""
    made = ensure_monthly_partitions(
        owner_conn, "stock_movements", start=date(2031, 1, 1), through=date(2031, 1, 1)
    )
    assert made == ["stock_movements_p203101"]
    partitions = set(
        owner_conn.scalars(
            text(
                "select inhrelid::regclass::text from pg_inherits "
                "where inhparent = 'stock_movements'::regclass"
            )
        )
    )
    indexed = {
        table: options
        for table, options in owner_conn.execute(
            text(
                "select i.indrelid::regclass::text, c.reloptions from pg_inherits h "
                "join pg_index i on i.indexrelid = h.inhrelid "
                "join pg_class c on c.oid = i.indexrelid join pg_am a on a.oid = c.relam "
                "where h.inhparent = 'stock_movements_occurred_idx'::regclass "
                "and a.amname = 'brin' and i.indisvalid"
            )
        )
    }
    assert len(partitions) >= 6 and set(indexed) == partitions
    assert all(options == ["autosummarize=on"] for options in indexed.values())
