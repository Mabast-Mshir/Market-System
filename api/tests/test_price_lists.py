import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from factories import assert_replay, make_product, make_store, set_price
from sqlalchemy import func, select

from supermarket.audit import service as audit_service
from supermarket.audit.models import AuditLog
from supermarket.pricing import price_lists
from supermarket.pricing import service as pricing
from supermarket.pricing.models import Price

CHECK = "/api/price-lists/check"
APPLY = "/api/price-lists/apply"
UPCOMING = "/api/prices/upcoming"
HEADER = "sku,price,effective_from,effective_to\n"


def err(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()["error"]
    assert body["code"] == code
    return body


def check(client, content, name="prices.csv"):
    data = content.encode() if isinstance(content, str) else content
    return client.post(CHECK, files={"file": (name, data)})


def apply(client, content, expected_rows, name="prices.csv", batch_id=None):
    data = content.encode() if isinstance(content, str) else content
    form = {"expected_rows": expected_rows, "batch_id": str(batch_id or uuid4())}
    return client.post(APPLY, data=form, files={"file": (name, data)})


def when(value):
    return datetime.fromisoformat(value).astimezone(UTC)


def scheduled(db):
    """Prices created by a price list, by start."""
    stmt = select(Price).where(Price.batch_id.is_not(None)).order_by(Price.effective_from)
    return list(db.scalars(stmt))


def audits(db, action):
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action)))


@pytest.fixture
def make_env(db, clock, client_as):
    def factory(**store_overrides):
        store = make_store(db, clock, **store_overrides)
        manager = client_as("manager")
        a = make_product(db, clock, store, sku="A1")
        b = make_product(db, clock, store, sku="B2")
        set_price(db, clock, store, a, "1.00")
        return manager, store, a, b

    return factory


@pytest.fixture
def env(make_env):
    return make_env()


def test_check_reports_every_error_with_line_numbers(env, db):
    client, *_ = env
    text = HEADER + (
        "NOPE,1.00,2027-01-05,\n"  # 2
        "A1,abc,2027-01-05,\n"  # 3
        "A1,1.00,05/01/2027,\n"  # 4
        "A1,1.00,2027-01-06T06:00+03:00,\n"  # 5: an offset is not a local time
        "A1,1.00,2026-12-17,\n"  # 6
        "A1,1.00,2027-01-07,2027-01-07\n"  # 7
        "B2,1.00,2027-01-08,\n"  # 8: fine
        "b2,2.00,2027-01-08T04:00,\n"  # 9: the same moment as line 8
        "A1,,,\n"  # 10
        "A1,1.00,2027-02-30,\n"  # 11
        "A1,1.00,2027-01-09,soon\n"  # 12
    )
    r = check(client, text)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rows"] == 11
    assert [(e["line"], e["column"], e["code"]) for e in body["errors"]] == [
        (2, "sku", "unknown_sku"),
        (3, "price", "invalid_price"),
        (4, "effective_from", "invalid_date"),
        (5, "effective_from", "invalid_date"),
        (6, "effective_from", "effective_in_past"),
        (7, "effective_to", "invalid_period"),
        (9, "effective_from", "duplicate_sku_period"),
        (10, "price", "required"),
        (10, "effective_from", "required"),
        (11, "effective_from", "invalid_date"),
        (12, "effective_to", "invalid_date"),
    ]
    assert all(e["message"] for e in body["errors"])
    assert [c["sku"] for c in body["changes"]] == ["B2"]
    assert scheduled(db) == []
    assert audits(db, "price_list.apply") == []


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("", "empty_file"),
        (HEADER, "no_rows"),
        ("sku,price\nA1,1\n", "missing_column"),
        ("sku,price,effective_from,cost\n", "unknown_column"),
        ("sku,price,effective_from,sku\n", "duplicate_column"),
        (HEADER + "A1,1,2027-01-05,,extra\n", "column_count"),
        (HEADER + 'A1,"1,2027-01-05,\n', "malformed_csv"),
        (HEADER + "A\x001,1,2027-01-05,\n", "invalid_text"),
    ],
)
def test_file_level_errors(env, content, code):
    client, *_ = env
    r = check(client, content)
    assert r.status_code == 200, r.text
    assert code in [e["code"] for e in r.json()["errors"]]
    assert r.json()["changes"] == []


def test_encoding_size_and_row_limits(env):
    client, *_ = env
    err(check(client, b"sku,price,effective_from\n\xff\n"), 422, "encoding")
    r = check(client, HEADER + "A1,1,2027-01-05,\n" * (price_lists.MAX_ROWS + 1))
    assert "too_many_rows" in [e["code"] for e in r.json()["errors"]]
    assert r.json()["rows"] == price_lists.MAX_ROWS == 20_000
    client.app.state.settings.max_upload_mb = 1
    big = HEADER + "A1,1,2027-01-05,\n" * 70_000
    err(check(client, big), 413, "file_too_large")
    err(apply(client, big, 70_000), 413, "file_too_large")


def test_check_shows_current_and_new_price_and_writes_nothing(env, db):
    client, _, a, b = env
    # semicolons, a BOM, no effective_to column, a lower-case SKU
    text = "\ufeffsku;price;effective_from\na1;1,50;2027-01-05T06:00\nB2;2;2027-01-06\n"
    r = check(client, text)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["rows"], body["errors"]) == (2, [])
    first, second = body["changes"]
    assert (first["product_id"], first["sku"]) == (str(a.id), "A1")
    assert (first["current_minor"], first["new_minor"]) == (100, 150)
    assert when(first["effective_from"]) == when("2027-01-05T03:00+00:00")
    assert first["effective_to"] is None
    assert (second["current_minor"], second["new_minor"]) == (None, 200)
    assert scheduled(db) == []


def test_apply_schedules_all_or_nothing(env, db):
    client, *_ = env
    good = HEADER + "A1,1.50,2027-01-05,\nB2,2.00,2027-01-06T08:00,2027-01-10\n"

    body = err(apply(client, good + "NOPE,1,2027-01-05,\n", 3), 422, "price_list_invalid")
    assert [(e["line"], e["code"]) for e in body["details"]["errors"]] == [(4, "unknown_sku")]
    err(apply(client, good, 3), 409, "price_list_changed")
    assert scheduled(db) == []
    assert audits(db, "price_list.apply") == []

    r = apply(client, good, 2, name="january.csv")
    assert r.status_code == 200, r.text
    batch_id = r.json()["batch_id"]
    assert r.json() == {"scheduled": 2, "batch_id": batch_id, "replayed_at": None}
    rows = scheduled(db)
    assert [(str(p.batch_id), p.amount_minor) for p in rows] == [(batch_id, 150), (batch_id, 200)]
    assert rows[1].effective_to == when("2027-01-10T01:00+00:00")
    (entry,) = audits(db, "price_list.apply")
    assert (entry.entity_type, entry.entity_id) == ("price_list", batch_id)
    assert entry.after == {
        "batch_id": batch_id,
        "rows": 2,
        "sha256": hashlib.sha256(good.encode()).hexdigest(),
        "filename": "january.csv",
    }
    per_row = [e for e in audits(db, "price.scheduled") if e.after.get("batch_id")]
    assert sorted(e.entity_id for e in per_row) == sorted(str(p.id) for p in rows)
    last = next(e for e in per_row if e.entity_id == str(rows[1].id))
    assert last.entity_type == "price" and last.before is None
    assert last.after == {
        "product_id": str(rows[1].product_id),
        "amount_minor": 200,
        "effective_from": rows[1].effective_from.isoformat(),
        "effective_to": rows[1].effective_to.isoformat(),
        "cancelled_at": None,
        "batch_id": batch_id,
    }


@pytest.mark.parametrize("failing", ["record_many", "record"])
def test_apply_rolls_back_rows_already_written(env, db, monkeypatch, failing):
    """A failure in the second chunk, or at the final batch audit, leaves nothing behind."""
    client, *_ = env
    before = len(audits(db, "price.scheduled"))  # the price the fixture set
    monkeypatch.setattr(pricing, "WRITE_CHUNK", 1)
    real, calls = getattr(audit_service, failing), []

    def boom(*args, **kwargs):
        calls.append(1)
        if failing == "record" or len(calls) == 2:
            raise RuntimeError("boom")
        return real(*args, **kwargs)

    monkeypatch.setattr(audit_service, failing, boom)
    text = HEADER + "A1,1.50,2027-01-05,\nB2,2.00,2027-01-06,\n"
    with pytest.raises(RuntimeError):
        apply(client, text, 2)
    assert scheduled(db) == []
    assert len(audits(db, "price.scheduled")) == before
    assert audits(db, "price_list.apply") == []


def test_apply_checks_and_writes_at_one_moment(env, db, clock, monkeypatch):
    """A row that passed the check cannot fall into the past while the batch is written."""
    client, *_ = env
    real = price_lists.schedule_prices

    def slow(*args, **kwargs):
        clock.advance(timedelta(minutes=5))
        return real(*args, **kwargs)

    monkeypatch.setattr(price_lists, "schedule_prices", slow)
    checked_at = clock.now()
    local = (checked_at + timedelta(hours=3, minutes=1)).strftime("%Y-%m-%dT%H:%M")  # Baghdad
    r = apply(client, HEADER + f"A1,1.50,{local},\n", 1)
    assert r.status_code == 200, r.text
    (price,) = scheduled(db)
    assert price.created_at == checked_at < price.effective_from < clock.now()


@pytest.mark.parametrize("chunk", [1, 2000])
def test_rows_are_written_in_product_order_whatever_the_file_order(env, db, monkeypatch, chunk):
    """Each insert share-locks its product row; the catalogue import locks in id order too."""
    client, _, a, b = env
    monkeypatch.setattr(pricing, "WRITE_CHUNK", chunk)
    text = HEADER + "B2,2,2027-01-06,\nA1,1,2027-01-05,\nB2,3,2027-02-06,\nA1,4,2027-02-05,\n"
    assert apply(client, text, 4).status_code == 200
    written = sorted(scheduled(db), key=lambda p: p.id)  # ids are in creation order
    assert [p.product_id for p in written] == sorted([a.id, a.id, b.id, b.id])
    assert [p.amount_minor for p in written if p.product_id == b.id] == [200, 300]


def test_card_number_filename_is_not_stored(env, db):
    client, *_ = env
    r = apply(client, HEADER + "A1,1,2027-01-05,\n", 1, name="4111111111111111.csv")
    assert r.status_code == 200, r.text
    assert len(scheduled(db)) == 1
    (entry,) = audits(db, "price_list.apply")
    assert entry.after["filename"] is None


def test_long_filename_is_truncated_in_the_audit(env, db):
    client, *_ = env
    r = apply(client, HEADER + "A1,1,2027-01-05,\n", 1, name="n" * 300 + ".csv")
    assert r.status_code == 200, r.text
    (entry,) = audits(db, "price_list.apply")
    assert entry.after["filename"] == "n" * 200


def test_date_only_means_business_day_cutoff(make_env, db):
    client, store, *_ = make_env(business_day_cutoff=datetime(2000, 1, 1, 4).time())
    assert store.timezone == "Asia/Baghdad"  # UTC+3
    r = apply(client, HEADER + "A1,1.50,2027-01-05,2027-01-07\n", 1)
    assert r.status_code == 200, r.text
    (price,) = scheduled(db)
    assert price.effective_from == when("2027-01-05T04:00+03:00")
    assert price.effective_to == when("2027-01-07T04:00+03:00")


def test_dst_local_time_converted_correctly(make_env):
    client, *_ = make_env(timezone="Europe/London")
    text = HEADER + (
        "A1,1,2027-03-28T01:30,\n"  # skipped by the spring-forward
        "A1,1,2027-03-28T00:30,2027-03-28T01:00\n"  # the end is in the gap too
        "A1,1,2027-07-01T06:00,\n"  # summer: UTC+1
        "B2,1,2027-10-31T01:30,\n"  # happens twice: the first one (still UTC+1)
    )
    body = check(client, text).json()
    assert [(e["line"], e["column"], e["code"]) for e in body["errors"]] == [
        (2, "effective_from", "invalid_date"),
        (3, "effective_to", "invalid_date"),
    ]
    assert [when(c["effective_from"]) for c in body["changes"]] == [
        when("2027-07-01T05:00+00:00"),
        when("2027-10-31T00:30+00:00"),
    ]


def test_upcoming_lists_in_order(env, db, clock):
    client, store, a, b = env
    text = HEADER + ("B2,3.00,2027-01-06,\nA1,2.00,2027-01-05,2027-01-20\nA1,9.00,2027-03-01,\n")
    assert apply(client, text, 3).status_code == 200
    r = client.get(UPCOMING)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["next_cursor"] is None
    # default window: now to now + 30 days, so the March price and today's price are out
    assert [(i["sku"], i["current_minor"], i["new_minor"]) for i in body["items"]] == [
        ("A1", 100, 200),
        ("B2", None, 300),
    ]
    first = body["items"][0]
    assert first["product_id"] == str(a.id)
    assert first["name"] == "Product A1"
    assert first["created_by_username"]
    assert when(first["effective_to"]) == when("2027-01-20T01:00+00:00")
    assert first["price_id"] == str(scheduled(db)[0].id)

    r = client.get(UPCOMING, params={"from": "2027-01-06T00:00:00Z", "to": "2027-04-01T00:00:00Z"})
    assert [i["new_minor"] for i in r.json()["items"]] == [300, 900]
    err(client.get(UPCOMING, params={"cursor": "nonsense"}), 422, "invalid_cursor")


def test_upcoming_pages_of_50(env):
    client, *_ = env
    rows = "".join(f"A1,{i + 1},2027-01-05T06:{i:02d},\n" for i in range(49))
    rows += "B2,100,2027-01-05T06:10,\nB2,101,2027-01-05T06:49,\n"  # a tie on the start
    assert apply(client, HEADER + rows, 51).status_code == 200
    first = client.get(UPCOMING).json()
    assert len(first["items"]) == 50 and first["next_cursor"]
    second = client.get(UPCOMING, params={"cursor": first["next_cursor"]}).json()
    assert [i["new_minor"] for i in second["items"]] == [10100]
    assert second["next_cursor"] is None
    ids = [i["price_id"] for i in first["items"] + second["items"]]
    assert len(set(ids)) == 51


def test_cancel_batch_keeps_started_rows(env, db, clock):
    client, *_ = env
    start = clock.now() + timedelta(hours=1)
    local = (start + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")  # Baghdad wall time
    r = apply(client, HEADER + f"A1,1.50,{local},\nB2,2.00,2027-01-06,\n", 2)
    assert r.status_code == 200, r.text
    batch_id = r.json()["batch_id"]
    clock.advance(timedelta(hours=1))  # the first price starts at this very moment

    r = client.post(f"/api/price-lists/{batch_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json() == {"cancelled": 1}
    started, future = scheduled(db)
    assert started.cancelled_at is None
    assert future.cancelled_at == clock.now()
    assert client.get(UPCOMING).json()["items"] == []  # the started one is not upcoming
    since = {"from": start.isoformat()}
    (left,) = client.get(UPCOMING, params=since).json()["items"]
    assert left["price_id"] == str(started.id)

    assert client.post(f"/api/price-lists/{batch_id}/cancel").json() == {"cancelled": 0}
    entries = audits(db, "price_list.cancel")
    assert sorted(e.after["cancelled"] for e in entries) == [0, 1]
    assert {e.entity_id for e in entries} == {batch_id}
    err(client.post(f"/api/price-lists/{uuid4()}/cancel"), 404, "batch_not_found")


def test_needs_prices_edit(env, client_as, db):
    cashier = client_as("cashier")
    text = HEADER + "A1,1,2027-01-05,\n"
    err(check(cashier, text), 403, "forbidden")
    err(apply(cashier, text, 1), 403, "forbidden")
    err(cashier.post(f"/api/price-lists/{uuid4()}/cancel"), 403, "forbidden")
    assert cashier.get(UPCOMING).status_code == 200  # catalogue.view
    assert db.scalar(select(func.count()).select_from(Price)) == 1


def test_formula_injection_not_echoed(env):
    client, *_ = env
    cell = '=HYPERLINK("http://x")'
    quoted = '"' + cell.replace('"', '""') + '"'
    for raw in (quoted, "\"'" + cell.replace('"', '""') + '"'):  # also in exported form
        (error,) = check(client, HEADER + f"{raw},1,2027-01-05,\n").json()["errors"]
        assert error["code"] == "unknown_sku"
        assert error["message"] == f"Unknown SKU {cell!r}"  # quoted: never starts with "="


def test_apply_replays_by_batch_id_without_writing(env, db, clock):
    client, store, *_ = env
    batch_id = uuid4()
    soon = (clock.now() + timedelta(minutes=5)).astimezone(ZoneInfo(store.timezone))
    text = HEADER + f"A1,1.50,{soon:%Y-%m-%dT%H:%M},\nB2,2.00,2027-01-06,\n"
    first = apply(client, text, 2, batch_id=batch_id)
    assert first.status_code == 200, first.text
    assert first.json() == {
        "scheduled": 2,
        "batch_id": str(batch_id),
        "replayed_at": None,
    }
    clock.advance(timedelta(minutes=10))  # a row is now in the past: still the stored result
    again = apply(client, text, 2, batch_id=batch_id)
    assert again.status_code == 200, again.text
    assert_replay(again.json(), first.json())
    assert len(scheduled(db)) == 2
    assert len(audits(db, "price_list.apply")) == 1
    assert len([e for e in audits(db, "price.scheduled") if e.after.get("batch_id")]) == 2


@pytest.mark.parametrize(
    ("second", "expected_rows"),
    [
        (HEADER + "A1,1.50,2027-01-05,\n", 2),  # another row count
        (HEADER + "A1,9.99,2027-01-05,\n", 1),  # same count, another file
    ],
)
def test_apply_batch_id_reused_for_something_else_conflicts(env, db, second, expected_rows):
    client, *_ = env
    batch_id = uuid4()
    r = apply(client, HEADER + "A1,1.50,2027-01-05,\n", 1, batch_id=batch_id)
    assert r.status_code == 200, r.text
    r = apply(client, second, expected_rows, batch_id=batch_id)
    err(r, 409, "idempotency_conflict")
    assert len(scheduled(db)) == 1


def test_apply_needs_a_batch_id(env, db):
    client, *_ = env
    files = {"file": ("p.csv", (HEADER + "A1,1.50,2027-01-05,\n").encode())}
    r = client.post(APPLY, data={"expected_rows": 1}, files=files)
    assert r.status_code == 422, r.text
    assert scheduled(db) == []


def test_apply_takes_a_lock_on_the_batch_id(env, app_engine):
    """A second apply with the same batch_id waits for the first, then replays it."""
    client, *_ = env
    text = HEADER + "A1,1.50,2027-01-05,\n"
    batch_id = uuid4()
    with app_engine.connect() as other:
        key = func.hashtextextended(f"price-list:{batch_id}", 0)
        other.execute(select(func.pg_advisory_xact_lock(key)))
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(apply, client, text, 1, batch_id=batch_id)
            with pytest.raises(TimeoutError):
                running.result(timeout=0.5)
            other.rollback()  # releases the lock
            assert running.result(timeout=30).status_code == 200
