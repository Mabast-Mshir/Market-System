import re
from datetime import date

from sqlalchemy import Connection, text

PARTITIONED_TABLES: tuple[str, ...] = ("audit_log", "stock_movements")

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _next_month(d: date) -> date:
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def ensure_monthly_partitions(
    conn: Connection, table: str, *, start: date, through: date
) -> list[str]:
    """Create ``{table}_pYYYYMM`` for each month from start through through (inclusive).

    Idempotent; returns the names created. Rows already sitting in
    ``{table}_default`` that belong to a new month are moved into it first
    (PostgreSQL refuses to attach a partition while the default holds rows in its
    range). Runs in the caller's transaction; must run as the table owner.
    """
    if not _IDENT.match(table):
        raise ValueError(f"invalid table name: {table!r}")
    created: list[str] = []
    month = _month_start(start)
    last = _month_start(through)
    while month <= last:
        following = _next_month(month)
        name = f"{table}_p{month:%Y%m}"
        if conn.scalar(text("select to_regclass(:n)"), {"n": name}) is None:
            bounds = {
                "lo": f"{month:%Y-%m-%d} 00:00:00+00",
                "hi": f"{following:%Y-%m-%d} 00:00:00+00",
            }
            conn.execute(
                text(
                    f'CREATE TABLE "{name}" '
                    f'(LIKE "{table}" INCLUDING DEFAULTS INCLUDING CONSTRAINTS)'
                )
            )
            conn.execute(
                text(
                    f'WITH moved AS (DELETE FROM "{table}_default" '
                    f"WHERE occurred_at >= CAST(:lo AS timestamptz) "
                    f"AND occurred_at < CAST(:hi AS timestamptz) RETURNING *) "
                    f'INSERT INTO "{name}" SELECT * FROM moved'
                ),
                bounds,
            )
            conn.execute(
                text(
                    f'ALTER TABLE "{table}" ATTACH PARTITION "{name}" '
                    f"FOR VALUES FROM ('{bounds['lo']}') TO ('{bounds['hi']}')"
                )
            )
            created.append(name)
        month = following
    return created
