"""Till latency check: p95 of POST /api/baskets/current/scan must be <= 150 ms (spec §7.4) and
p95 of POST /api/baskets/current/complete, for sales of 15 lines, <= 500 ms (§8.1).

    cd api && uv run python ../scripts/scan-latency.py seed   # once: products, batches, till ...
    cd api && uv run python ../scripts/scan-latency.py run    # 300 timed scans, 100 timed sales

`seed` signs in as the administrator, imports 2,000 products with barcodes in 20 categories
under one parent, creates 200 active promotions (half on products, half on categories, so a
scan is priced against all of them), makes 5 of the categories track expiry and gives each of
their products 3 open batches, creates till LAT, registers a device for it, sets the
till user's PIN and prints the device token on stdout (the only thing it prints there).
`run` signs in on that till with the device token and the PIN, opens a shift if none is open,
times 300 scans of random products (voiding the basket every 50 scans), prints p50 and p95,
completes 100 sales of 15 different products, half of them batch-tracked, paid by card, prints
the p50 and p95 of the request that completes a sale, closes the shift and exits 1 if either
p95 is over its limit.

The batches are received through the application's own `record_movement`, on the database the
API uses, so that stock, movements, batches and entries agree (`supermarket verify-ledger`).
The baskets of the timed sales are filled the same way, with the till's own `scan` function: that
is not timed, and 1,500 more requests, each pricing its basket, would take two minutes.

Every secret comes from the environment, never from argv, and is never printed:
  SCAN_API_URL           API base URL (default http://127.0.0.1:8000)
  E2E_P2_ADMIN_PASSWORD  seed only: the administrator's password
  SUPERMARKET_DATABASE_URL  the API's database
  SCAN_USERNAME          the till user (a supervisor, so it may void its own baskets)
  SCAN_PIN               that user's PIN (seed sets it, run signs in with it)
  SCAN_DEVICE_TOKEN      run only: the device token that seed printed

Standard library and httpx only, except where the application itself is used, as said above.
"""

import csv
import io
import os
import random
import statistics
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

PRODUCTS = 2000
SCANS = 300
VOID_EVERY = 50
P95_LIMIT_MS = 150.0
SALES = 100
SALE_LINES = 15
SALE_P95_LIMIT_MS = 500.0
GROUPS = 20
TRACKED_GROUPS = 5  # groups 00 to 04 track expiry
# Per tracked product: (days to expiry, quantity). The first batch has expired and holds one
# unit, so later sales go on to the next ones; the last lasts for many runs.
BATCHES = [(-3, 1), (10, 2), (60, 10_000)]
PROMOTIONS = 200  # half target products, half categories
PROMO_PRODUCTS = 5  # products per product promotion
TILL_CODE = "LAT"
TILL_COOKIE = "sm_till"
FLOAT_COUNTS = {"1000": 10}


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        sys.exit(f"{name} is not set")
    return value


def check_digit(body: str) -> str:
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return str((10 - total % 10) % 10)


def barcode(n: int) -> str:
    """EAN-13 for product n (prefix 629: never a scale-label prefix 20-29)."""
    body = f"629{n:09d}"
    return body + check_digit(body)


def is_tracked(n: int) -> bool:
    return n % GROUPS < TRACKED_GROUPS


def fail(what: str, res: httpx.Response) -> None:
    try:
        code = res.json()["error"]["code"]
    except ValueError, KeyError, TypeError:
        code = "?"
    sys.exit(f"{what} failed: HTTP {res.status_code} ({code})")


def expect(res: httpx.Response, what: str, *ok: int) -> httpx.Response:
    if res.status_code not in (ok or (200,)):
        fail(what, res)
    return res


def client(base: str) -> httpx.Client:
    return httpx.Client(base_url=base, timeout=30.0)


def seed() -> None:
    base = env("SCAN_API_URL", "http://127.0.0.1:8000")
    username = env("SCAN_USERNAME")
    with client(base) as c:
        expect(
            c.post(
                "/api/auth/login",
                json={"username": "admin", "password": env("E2E_P2_ADMIN_PASSWORD")},
            ),
            "admin login",
        )
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(
            ["sku", "name", "category", "unit_type", "tax_class", "barcodes", "price", "status"]
        )
        for n in range(1, PRODUCTS + 1):
            sku, name = f"LAT-{n:04d}", f"Latency item {n:04d}"
            category = f"Latency > Group {n % GROUPS:02d}"
            w.writerow([sku, name, category, "each", "STD", barcode(n), 500 + n, "active"])
        files = {"file": ("latency.csv", out.getvalue().encode(), "text/csv")}
        res = expect(
            c.post("/api/catalogue/import", params={"dry_run": "false"}, files=files),
            "import",
        )
        report = res.json()
        if report.get("errors"):
            sys.exit(f"import reported {len(report['errors'])} errors")
        ids = product_ids(c)
        if len(ids) != PRODUCTS:
            sys.exit(f"found {len(ids)} seeded products, expected {PRODUCTS}")
        parent, groups = seeded_categories(c)
        seed_promotions(c, ids, parent, groups)
        for group in groups[:TRACKED_GROUPS]:
            url = f"/api/categories/{group}"
            expect(c.patch(url, json={"track_expiry": True}), "track expiry")
        store_id = expect(c.get("/api/auth/me"), "signed-in user").json()["store"]["id"]
        tracked = [ids[f"LAT-{n:04d}"] for n in range(1, PRODUCTS + 1) if is_tracked(n)]
        seed_batches(UUID(store_id), [UUID(p) for p in tracked])
        till = expect(
            c.post("/api/tills", json={"code": TILL_CODE, "name": "Latency check"}),
            "create till",
            201,
        ).json()
        expect(c.post(f"/api/tills/{till['id']}/register-device"), "register device")
        token = c.cookies.get(TILL_COOKIE)
        if not token:
            sys.exit("register device: no device cookie")
        users = expect(c.get("/api/users"), "list users").json()
        user = next((u for u in users if u["username"] == username), None)
        if user is None:
            sys.exit(f"no user {username}")
        expect(c.put(f"/api/users/{user['id']}/pin", json={"pin": env("SCAN_PIN")}), "set PIN", 204)
        expect(c.post("/api/auth/logout"), "logout", 204)
    print(token)
    print(
        f"seeded {PRODUCTS} products, {len(tracked) * len(BATCHES)} batches, "
        f"{PROMOTIONS} promotions and till {TILL_CODE}",
        file=sys.stderr,
    )


def product_ids(c: httpx.Client) -> dict[str, str]:
    """sku -> id of the seeded products."""
    ids: dict[str, str] = {}
    after = None
    while True:
        params = {"search": "lat-", "limit": "200"} | ({"after": after} if after else {})
        page = expect(c.get("/api/products", params=params), "list products").json()
        ids |= {p["sku"]: p["id"] for p in page["items"] if p["sku"].startswith("LAT-")}
        after = page["next_cursor"]
        if not after:
            return ids


KINDS: list[dict] = [
    {"kind": "percent_off", "percent_bp": 500},
    {"kind": "amount_off", "amount_minor": 20},
    {"kind": "fixed_price", "price_minor": 450},
    {"kind": "x_for_price", "x": 3, "price_minor": 1300},
    {"kind": "buy_x_get_y", "x": 2, "y": 1, "percent_bp": 5000},
]


def promotion(n: int, values: dict, targets: dict[str, list[str]]) -> dict:
    return {
        "name": {"en": f"Latency promotion {n:03d}"},
        "priority": n % 10,
        "ends_at": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
        **values,
        **targets,
    }


def seeded_categories(c: httpx.Client) -> tuple[str, list[str]]:
    """The ids of the parent category and of its groups, 00 first."""
    cats = expect(c.get("/api/categories"), "list categories").json()
    parent = next(
        x["id"] for x in cats if x["parent_id"] is None and x["name"] == {"en": "Latency"}
    )
    groups = sorted((x for x in cats if x["parent_id"] == parent), key=lambda x: x["name"]["en"])
    if len(groups) != GROUPS:
        sys.exit(f"found {len(groups)} latency categories, expected {GROUPS}")
    return parent, [g["id"] for g in groups]


@contextmanager
def app_ctx(actor: tuple[UUID | None, str, str], store_id: UUID, till_id: UUID | None = None):
    """The context the application's services take, on the API's database; the caller commits."""
    from sqlalchemy.orm import Session

    import supermarket.app  # noqa: F401 - every model, so that foreign keys resolve
    from supermarket.core.clock import SystemClock
    from supermarket.core.context import Actor, Ctx
    from supermarket.core.db import make_engine

    engine = make_engine(env("SUPERMARKET_DATABASE_URL"))
    try:
        with Session(engine) as session:
            yield Ctx(session, SystemClock(), Actor(*actor), store_id, till_id=till_id)
    finally:
        engine.dispose()


def seed_batches(store_id: UUID, products: list[UUID]) -> None:
    """Receive BATCHES of every product, latest expiry first."""
    from supermarket.stock.batches import NewBatch
    from supermarket.stock.rules import MovementType
    from supermarket.stock.service import record_movement

    with app_ctx((None, "latency seed", "cli"), store_id) as ctx:
        today = ctx.clock.now().date()
        for product_id in sorted(products):
            for days, quantity in reversed(BATCHES):
                record_movement(
                    ctx,
                    product_id=product_id,
                    movement_type=MovementType.RECEIVED,
                    quantity_delta=quantity,
                    reason="latency check",
                    new_batch=NewBatch(None, today + timedelta(days=days)),
                )
        ctx.session.commit()


def seed_promotions(c: httpx.Client, ids: dict[str, str], parent: str, groups: list[str]) -> None:
    """Kinds and values cycle so every engine path is exercised on the timed scans."""
    bodies: list[dict] = []
    for n in range(PROMOTIONS // 2 - 1):  # on products, spread over the catalogue
        skus = [f"LAT-{(n * 20 + k * 401) % PRODUCTS + 1:04d}" for k in range(PROMO_PRODUCTS)]
        bodies.append(promotion(n, KINDS[n % len(KINDS)], {"product_ids": [ids[s] for s in skus]}))
    bodies.append(  # one basket threshold
        promotion(
            PROMOTIONS // 2 - 1,
            {"kind": "basket_threshold", "min_spend_minor": 5000, "amount_minor": 100},
            {},
        )
    )
    for n in range(PROMOTIONS // 2, PROMOTIONS):  # on a group; every tenth on the parent
        if n % 10 == 0:  # stackable, so it runs on top of the others
            values = {"kind": "percent_off", "percent_bp": 200, "stackable": True}
            bodies.append(promotion(n, values, {"category_ids": [parent]}))
        else:
            target = groups[n % GROUPS]
            bodies.append(promotion(n, KINDS[n % len(KINDS)], {"category_ids": [target]}))
    for i, body in enumerate(bodies):
        expect(c.post("/api/promotions", json=body), f"promotion {i + 1}", 201)


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile."""
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * q // 100))  # ceil(n*q/100)
    return ordered[int(rank) - 1]


def time_sales(c: httpx.Client, rng: random.Random) -> list[float]:
    """Milliseconds to complete each of SALES sales; filling the baskets is not timed."""
    from supermarket.checkout.basket_service import scan

    me = expect(c.get("/api/auth/me"), "signed-in user").json()
    actor = (UUID(me["id"]), me["username"], "till")
    tracked = [n for n in range(1, PRODUCTS + 1) if is_tracked(n)]
    others = [n for n in range(1, PRODUCTS + 1) if not is_tracked(n)]
    timings: list[float] = []
    with app_ctx(actor, UUID(me["store"]["id"]), UUID(me["till"]["id"])) as ctx:
        for i in range(SALES):
            half = (SALE_LINES + i % 2) // 2  # 7 and 8 in turn: half of all the lines
            picked = rng.sample(tracked, half) + rng.sample(others, SALE_LINES - half)
            rng.shuffle(picked)
            for n in picked:
                scan(ctx, barcode(n))
            ctx.session.commit()
            basket = expect(c.get("/api/baskets/current"), "current basket").json()
            total = basket["totals"]["total_minor"]
            body = {
                "basket_id": basket["id"],
                "idempotency_key": str(uuid4()),
                "tenders": [{"method": "card", "amount_minor": total, "reference": "LATENCY"}],
                "expected_total_minor": total,
            }
            start = time.perf_counter()
            res = c.post("/api/baskets/current/complete", json=body)
            timings.append((time.perf_counter() - start) * 1000)
            sale = expect(res, f"sale {i + 1}", 201).json()
            if len(sale["lines"]) != SALE_LINES:
                sys.exit(f"sale {i + 1} has {len(sale['lines'])} lines, expected {SALE_LINES}")
    return timings


def report(what: str, timings: list[float], limit: float) -> bool:
    """Print the figures; whether p95 is within the limit."""
    p95 = percentile(timings, 95)
    print(
        f"{what}: p50 {statistics.median(timings):.1f} ms, p95 {p95:.1f} ms, "
        f"max {max(timings):.1f} ms (limit p95 {limit:.0f} ms)"
    )
    return p95 <= limit


def run() -> None:
    base = env("SCAN_API_URL", "http://127.0.0.1:8000")
    host = urlsplit(base).hostname or "127.0.0.1"
    with client(base) as c:
        c.cookies.set(TILL_COOKIE, env("SCAN_DEVICE_TOKEN"), domain=host, path="/api")
        credentials = {"username": env("SCAN_USERNAME"), "pin": env("SCAN_PIN")}
        expect(c.post("/api/till/login", json=credentials), "till login")
        shift = expect(c.get("/api/shifts/current"), "current shift").json()
        if shift is None:
            expect(c.post("/api/shifts/open", json={"counts": FLOAT_COUNTS}), "open shift")
        void = {"reason": "latency check"}
        if expect(c.get("/api/baskets/current"), "current basket").json() is not None:
            expect(c.post("/api/baskets/current/void", json=void), "void", 204)

        rng = random.Random(7)
        timings: list[float] = []
        for i in range(SCANS):
            if i and i % VOID_EVERY == 0:
                expect(c.post("/api/baskets/current/void", json=void), "void", 204)
            code = barcode(rng.randint(1, PRODUCTS))
            start = time.perf_counter()
            res = c.post("/api/baskets/current/scan", json={"code": code})
            timings.append((time.perf_counter() - start) * 1000)
            expect(res, f"scan {i + 1}")
        expect(c.post("/api/baskets/current/void", json=void), "void", 204)
        sales = time_sales(c, rng)
        expect(c.post("/api/shifts/current/close", json={"counts": FLOAT_COUNTS}), "close shift")
        expect(c.post("/api/auth/logout"), "logout", 204)

    scans_ok = report(
        f"scan latency over {len(timings)} scans ({PRODUCTS} products)", timings, P95_LIMIT_MS
    )
    sales_ok = report(
        f"sale latency over {len(sales)} sales of {SALE_LINES} lines", sales, SALE_P95_LIMIT_MS
    )
    if not (scans_ok and sales_ok):
        slow = [w for w, ok in (("SCAN", scans_ok), ("SALE", sales_ok)) if not ok]
        print(f"{' AND '.join(slow)} LATENCY FAILED: p95 over the limit", file=sys.stderr)
        sys.exit(1)
    print("SCAN AND SALE LATENCY OK")


if __name__ == "__main__":
    commands = {"seed": seed, "run": run}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit("usage: scan-latency.py seed|run")
    commands[sys.argv[1]]()
