"""The money-owed report: what gift cards, store credit notes and points are worth to
customers now, and what moved on them in a period."""

from uuid import UUID

import pytest
from sqlalchemy import event, func, select, text
from test_customers import attach, enrol
from test_gift_cards import CARD_A, CARD_B, CARD_C, gift, register, sell_load
from test_returns import refund
from test_sales import cash, err, product
from test_store_credit import credit, credited, no_receipt, note_of, sell, settings

from supermarket.core.context import Actor, Ctx
from supermarket.stored_value import service as stored_value
from supermarket.stored_value.models import StoredValueAccount, StoredValueEntry

URL = "/api/reports/stored-value"


@pytest.fixture(autouse=True)
def _drop_committed_misses(owner_engine):
    yield
    with owner_engine.begin() as conn:
        conn.execute(text("delete from audit_log where action = 'stored_value.lookup_failed'"))


def ledger_sums(db) -> dict[str, int]:
    db.expire_all()
    return dict(
        db.execute(
            select(StoredValueAccount.kind, func.sum(StoredValueEntry.amount_minor))
            .join(StoredValueAccount, StoredValueAccount.id == StoredValueEntry.account_id)
            .group_by(StoredValueAccount.kind)
        ).all()
    )


def reconciles(period: dict, outstanding: int) -> None:
    """Everything since the first entry: what came in less what went out is what is owed."""
    assert (
        period["issued_minor"]
        + period["loaded_minor"]
        + period["refunded_minor"]
        + period["adjusted_minor"]
        - period["redeemed_minor"]
        - period["expired_minor"]
    ) == outstanding


def test_liability_report_balances_match_ledger(client, db, clock, client_as):
    store, _, cashier = credited(
        db, clock, client, loyalty_enabled=True, redeem_points=3, redeem_value_minor=100
    )
    register(db, clock, store)
    p = product(db, clock, store, "SOAP", "2.00")
    sell_load(client, CARD_A, 1500)  # issued
    sell_load(client, CARD_B, 700)
    sell_load(client, CARD_A, 500)  # loaded
    sale = sell(client, p, 2, [gift(CARD_A, 400)])  # redeemed
    back = refund(client, sale, [(0, 1, "sellable")], method="gift_card", code=CARD_A)
    assert back.status_code == 201, back.text
    settings(db, clock, store, gift_card_expiry_months=1)
    sell_load(client, CARD_C, 300)  # expires in a month
    manager = client_as("manager")
    b_id = db.scalar(select(StoredValueAccount.id).where(StoredValueAccount.code == CARD_B))
    ctx = Ctx(
        session=db,
        clock=clock,
        actor=Actor(cashier.id, cashier.username, "backoffice"),
        store_id=store.id,
    )
    stored_value.adjust_balance(ctx, b_id, -100, "miskeyed load", UUID(int=7))  # adjusted
    stored_value.block_card(ctx, b_id, "lost")  # blocked: still owed
    r = no_receipt(client, p, quantity=5)  # 10.00 store credit
    assert r.status_code == 201, r.text
    note = note_of(db, r.json()["id"])
    sell(client, p, 3, [credit(note.code, 600)])
    # points: a member with 10 (sales of 10.00 at 1 point per 1.00), a deleted one excluded
    members = []
    for phone, quantity in (("07701234567", 5), ("07707654321", 4)):
        member = enrol(client, phone=phone)
        attach(client, member["id"])
        sell(client, p, quantity, [cash(quantity * 200)])
        members.append(member["id"])
    db.execute(
        # anonymised without the points expiry a deletion writes: the report must skip it
        text(
            "update customers set deleted_at = :now, name = null, phone = null, "
            "phone_digits = null, email = null, card_code = null where id = :id"
        ),
        {"now": clock.now(), "id": members[1]},
    )

    assert client.get(URL).status_code == 403  # a cashier
    r = manager.get(URL)
    assert r.status_code == 200, r.text
    rep = r.json()
    sums = ledger_sums(db)
    assert rep["as_of"].startswith("2026-12-18T10:00:00")
    assert rep["outstanding"] == {
        "gift_card_minor": 1800 + 600 + 300,
        "store_credit_minor": 400,
        "accounts": 4,
    }
    assert rep["outstanding"]["gift_card_minor"] == sums["gift_card"]
    assert rep["outstanding"]["store_credit_minor"] == sums["store_credit"]
    # the period defaults to today's business day
    period = rep["period"]
    assert (period["from"], period["to"]) == ("2026-12-18", "2026-12-18")
    assert period["gift_card"] == {
        "issued_minor": 2500,
        "loaded_minor": 500,
        "redeemed_minor": 400,
        "refunded_minor": 200,
        "expired_minor": 0,
        "adjusted_minor": -100,
    }
    assert period["store_credit"] == {
        "issued_minor": 1000,
        "loaded_minor": 0,
        "redeemed_minor": 600,
        "refunded_minor": 0,
        "expired_minor": 0,
        "adjusted_minor": 0,
    }
    # 10 points at 1.00 per 3 points: 3.333… rounds to 3.33
    assert rep["points"] == {"outstanding_points": 10, "outstanding_value_minor": 333}

    # a month later card C has expired; the expiry falls in a later period
    clock.set(clock.now().replace(year=2027, month=1, day=19))
    assert stored_value.expire_due(db, clock.now())["expired_minor"] == 300
    manager = client_as("manager")  # the first sign-in has timed out
    later = manager.get(URL).json()
    assert later["period"]["from"] == "2027-01-19"
    assert later["period"]["gift_card"]["expired_minor"] == 300
    assert later["period"]["gift_card"]["issued_minor"] == 0
    assert later["outstanding"]["gift_card_minor"] == 2400 == ledger_sums(db)["gift_card"]
    whole = manager.get(URL, params={"from": "2026-12-01", "to": "2027-01-19"}).json()
    reconciles(whole["period"]["gift_card"], whole["outstanding"]["gift_card_minor"])
    reconciles(whole["period"]["store_credit"], whole["outstanding"]["store_credit_minor"])
    empty = manager.get(URL, params={"from": "2026-12-19", "to": "2027-01-18"}).json()
    assert set(empty["period"]["gift_card"].values()) == {0}
    err(manager.get(URL, params={"from": "2027-01-19", "to": "2027-01-18"}), 422, "period_invalid")


def test_liability_report_aggregates_in_sql(client, db, clock, client_as):
    """A fixed number of queries whatever the number of cards (no per-account loop)."""
    store, _, _ = credited(db, clock, client)
    manager = client_as("manager")
    p = product(db, clock, store, "SOAP", "2.00")

    def count_queries() -> int:
        seen: list[str] = []
        conn = db.connection()

        def before(conn_, cursor, statement, *args):  # noqa: ANN001, ANN002
            if "stored_value_accounts" in statement or "loyalty_accounts" in statement:
                seen.append(statement)

        event.listen(conn, "before_cursor_execute", before)
        try:
            assert manager.get(URL).status_code == 200
        finally:
            event.remove(conn, "before_cursor_execute", before)
        return len(seen)

    no_receipt(client, p, quantity=1)
    few = count_queries()
    assert few == 3  # outstanding, period, points
    for _ in range(4):
        no_receipt(client, p, quantity=1)
    assert count_queries() == few
