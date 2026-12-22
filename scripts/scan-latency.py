"""Scan latency check (spec §7.4): p95 of POST /api/baskets/current/scan must be <= 150 ms.

    cd api && uv run python ../scripts/scan-latency.py seed   # once: products, promotions, till LAT
    cd api && uv run python ../scripts/scan-latency.py run    # 300 timed scans

`seed` signs in as the administrator, imports 2,000 products with barcodes in 20 categories
under one parent, creates 200 active promotions (half on products, half on categories, so a
scan is priced against all of them), creates till LAT, registers a device for it, sets the
till user's PIN and prints the device token on stdout (the only thing it prints there).
`run` signs in on that till with the device token and the PIN, opens a shift if none is open,
times 300 scans of random products (voiding the basket every 50 scans), prints p50 and p95,
closes the shift and exits 1 if p95 > 150 ms.

Every secret comes from the environment, never from argv, and is never printed:
  SCAN_API_URL           API base URL (default http://127.0.0.1:8000)
  E2E_P2_ADMIN_PASSWORD  seed only: the administrator's password
  SCAN_USERNAME          the till user (a supervisor, so it may void its own baskets)
  SCAN_PIN               that user's PIN (seed sets it, run signs in with it)
  SCAN_DEVICE_TOKEN      run only: the device token that seed printed

Standard library and httpx only.
"""

import csv
import io
import os
import random
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx

PRODUCTS = 2000
SCANS = 300
VOID_EVERY = 50
P95_LIMIT_MS = 150.0
GROUPS = 20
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
        seed_promotions(c)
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
        f"seeded {PRODUCTS} products, {PROMOTIONS} promotions and till {TILL_CODE}",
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


def seed_promotions(c: httpx.Client) -> None:
    """Kinds and values cycle so every engine path is exercised on the timed scans."""
    ids = product_ids(c)
    if len(ids) != PRODUCTS:
        sys.exit(f"found {len(ids)} seeded products, expected {PRODUCTS}")
    cats = expect(c.get("/api/categories"), "list categories").json()
    parent = next(
        x["id"] for x in cats if x["parent_id"] is None and x["name"] == {"en": "Latency"}
    )
    groups = sorted((x for x in cats if x["parent_id"] == parent), key=lambda x: x["name"]["en"])
    if len(groups) != GROUPS:
        sys.exit(f"found {len(groups)} latency categories, expected {GROUPS}")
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
            target = groups[n % GROUPS]["id"]
            bodies.append(promotion(n, KINDS[n % len(KINDS)], {"category_ids": [target]}))
    for i, body in enumerate(bodies):
        expect(c.post("/api/promotions", json=body), f"promotion {i + 1}", 201)


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile."""
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * q // 100))  # ceil(n*q/100)
    return ordered[int(rank) - 1]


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
        expect(c.post("/api/shifts/current/close", json={"counts": FLOAT_COUNTS}), "close shift")
        expect(c.post("/api/auth/logout"), "logout", 204)

    p50 = statistics.median(timings)
    p95 = percentile(timings, 95)
    print(
        f"scan latency over {len(timings)} scans ({PRODUCTS} products): "
        f"p50 {p50:.1f} ms, p95 {p95:.1f} ms, max {max(timings):.1f} ms "
        f"(limit p95 {P95_LIMIT_MS:.0f} ms)"
    )
    if p95 > P95_LIMIT_MS:
        print(f"SCAN LATENCY FAILED: p95 {p95:.1f} ms > {P95_LIMIT_MS:.0f} ms", file=sys.stderr)
        sys.exit(1)
    print("SCAN LATENCY OK")


if __name__ == "__main__":
    commands = {"seed": seed, "run": run}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit("usage: scan-latency.py seed|run")
    commands[sys.argv[1]]()
