# Phase 2 — Checkout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The shop can trade on the system. A full day of trading can be run on several tills and then reconciled: scanning, weighed goods, baskets, suspend and resume, cash and recorded card payments, receipts, returns, shifts, cash counts and the Z report.

**Architecture:**
- **New API feature folders,** in the Phase 1 style:
  - `checkout`: the pure rules, tills, settings, supervisor approval, baskets and sales.
  - `shifts`: shifts and the drawer.
  - `returns`
  - `fiscal`: receipts.
  - `reports`: the Z report.
- **Pure rules** go in `checkout/rules.py` and `checkout/scale.py`. They hold the money, tax, rounding, tender, refund-share, business-day, card-number and scale-label logic. Services call them; they never round money themselves.
- **Baskets live on the server,** one row per scan. This makes a refresh, a crash or a move to another till lose nothing. It also means voids and overrides are recorded when they happen.
- **Completing a sale** turns the basket into a sale in one transaction. That transaction writes:
  - the sale, its lines and its payments
  - the receipt number, from a per-till counter row locked `FOR UPDATE`
  - the stock movements
  - the drawer entry
  - the audit row
- **The till** is a full-screen area of the existing React app at `/till`, outside the back-office shell.
- **Till access:**
  - A browser becomes a till when an admin registers it. That gives it a device cookie.
  - Staff sign in on it with their username and a PIN.
- **Receipts** are rendered in the browser and printed with `window.print()` on 80 mm paper. The cash drawer opens through the printer driver.

**Tech Stack:**
- **API:** the Phase 1 stack. No new Python dependencies.
- **Web:** the Phase 1 stack plus `jsbarcode`, which prints the receipt number as a Code 128 barcode so a receipt can be scanned for a return.

**Spec:** `docs/superpowers/specs/2026-12-18-supermarket-system-design.md`. Phase 2 is the §12 row "Checkout". The main sections are §6.1–6.4, §6.6, §7.1, §7.4, §7.5, §7.9 and §7.10. This plan cites spec sections as §n.

**Owner answers (2026-12-20):**
- **Printer:** any 80 mm thermal printer, printed through the browser. The drawer is opened by the printer driver.
- **Weighed goods:** a scale prints the labels, with the weight or the price inside the barcode. The barcodes are EAN-13 starting 20–29, and the layout is set per store.
- **Tills:** 4–10 in the first store.

**Not in this phase:**
- **Phase 3:** attaching a loyalty customer and loyalty points in the sale transaction, emailed receipts, promotions, gift cards and store credit.
- **Phase 5:** load tests at 50 tills and the summary tables.
- **Phase 6:** offline tills.

The sale transaction and `sales` schema leave room for these without changing anything this plan builds.

## Global Constraints

Everything in the Phase 1 plan's Global Constraints still applies:
- Python 3.14, PostgreSQL 18 and Node.js 26.
- Money in integer minor units (`_minor`), with an exponent of 0, 2 or 3.
- UUIDv7 ids.
- An injected `Clock`.
- Pure rules modules.
- `require(...)` on every endpoint.
- Audit in the same transaction.
- The `sm_app` / `sm_owner` roles.
- `/api` routes and the error envelope `{"error": {"code", "message", "details"}}`.
- No card data.
- i18next with logical CSS.
- The commit trailer:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01Fx4Chj3NPAfBjzMxpdzAiv
  ```
- The test DB URL.

The Phase 1 rulings that later code relied on also still apply:
- **Request handling:**
  - `SessionDep` and the dependencies built on it use `Depends(..., scope="function")`.
  - A 422 response's `details` carry only `loc`, `msg` and `type`.
  - A request carrying `X-Background-Poll: 1` never extends a session.
- **Locking:** a read-modify-write locks with `FOR UPDATE` plus `populate_existing()`, in sorted id order.
- **Migrations:** they use frozen literals, never imports of application constants, and grant to `sm_app` through `migrations.helpers.grant_app(table, privileges)`.
- **Money parsing:** `parse_amount` refuses any fraction digits beyond the currency's exponent (R37a). Money and quantities are capped at 2^53−1 (R20).
- **Roles:** the admin role always holds every permission (R37b). An actor assigns or edits only roles within their own permissions (R30–R33).
- **Web text direction:**
  - `dir` follows the resolved language (R22).
  - User text gets `dir="auto"`.
  - SKUs, barcodes and receipt codes get `dir="ltr"`.

Phase 2 adds:
- **Rounding.** Every rounding of money in checkout goes through `checkout.rules.divide_round`. No other code divides money.
  - The rounding mode is the store setting `tax_rounding`: `half_up` (the default) or `half_even`.
  - Half-up rounds halves away from zero (§6.1).
- **Weights and prices.**
  - Quantities are pieces for `each` products and grams for `weight` products.
  - The price of a `weight` product is per kilogram.
  - A weighed line's amount is `divide_round(grams × price_per_kg, 1000)`.
- **Tax.**
  - Tax is computed per line and then summed (§7.9).
  - With tax-inclusive prices (`stores.prices_include_tax`, the §14 default) a line's tax is `divide_round(amount × rate_bp, 10000 + rate_bp)` and the total is the sum of the amounts.
  - With tax-exclusive prices, a line's tax is `divide_round(amount × rate_bp, 10000)` and the total is the sum of amount plus tax.
- **What a sale keeps.**
  - A sale stores each line's name, SKU, unit price, original price, discount, tax rate, tax class code and tax as they were at the time of sale (§6.1). Nothing on a sale is recomputed from current data afterwards.
  - The price of a basket line is fixed when the line is added. A price change during the basket does not reprice it.
- **No card data (§2).**
  - The reference of a recorded tender is 1–40 printable characters.
  - It is refused (`card_number`) if, once spaces and dashes are removed, it is 13–19 digits that pass the Luhn check.
  - Nothing else about a card is accepted or stored.
- **Till-only actions.**
  - Selling, shifts, drawer entries, returns at the till and no-sale run only in a till session: one signed in on a registered till.
  - They use `require_till(...)`, which answers `403 till_required` otherwise.
- **Supervisor approval (§7.1).**
  - An action the actor lacks the permission for may carry `approval: {"username", "pin"}` from a supervisor on the same store.
  - The audit row records both people: `actor_user_id` and `approved_by`.
  - A wrong PIN counts towards that supervisor's lockout, exactly like a failed login.
- **Business day (§6.6).**
  - Every sale, return and shift stores `business_day`, computed by `checkout.rules.business_day(at, store.timezone, store.business_day_cutoff)`.
  - Reports filter on `business_day`, never on raw dates.
- **Database privileges.**
  - `sm_app` gets `SELECT, INSERT` only on `sales`, `sale_lines`, `sale_payments`, `returns`, `return_lines`, `drawer_entries`, `cash_movements`.
  - Corrections are new rows, never edits (§6.3, §6.4).
- **Partitioning.** Sales tables are not partitioned in Phase 2. The design target is about 5,000 sales a day. The live tables stay well within a single index's comfort for years. Partitioning and archive belong with the summary tables and retention in Phase 5.
- **API types and contracts.**
  - Every new endpoint declares a pydantic `response_model`.
  - The web app uses the generated `web/src/api/schema.ts` types (`npm run gen:api`) for checkout data, not hand-written copies. This closes the Phase 1 deferred minor on hand-written types.
- **Till UI.**
  - It is usable by keyboard alone.
  - Its text is at least 18 px and its contrast meets WCAG AA (§11).
  - Its function-key map is fixed in `web/src/features/till/keys.ts`.

## Review Focus

These are the inputs most likely to hurt a real shop that the spec implies but doesn't spell out. Each one has a test in the task named.

1. **A till that loses the network after the server commits a sale retries with the same key, possibly twice at once.** The result must be exactly one sale, one receipt number, one set of stock movements and one drawer entry. → Task 7 `test_concurrent_retries_with_same_key_make_one_sale`.
2. **A line of 3 items is returned one item at a time.** The three refunds must add up to exactly the amount paid for the line, never a minor unit more. The same holds for the tax refunded. → Task 1 `test_refund_shares_sum_exactly_to_line_total` and Task 9 `test_three_single_returns_refund_exact_line_total`.
3. **A cashier types the card number into the approval-code box.** It must be refused and never stored, even with spaces or dashes in it. → Task 1 `test_reference_that_is_a_card_number_is_refused` and Task 7 `test_card_number_reference_rejected_and_nothing_written`.
4. **A sale at 01:30 before a 04:00 cut-off belongs to the previous trading day.** It must appear in that day's Z report, and a basket suspended at 23:00 must stay resumable until 04:00. → Task 1 `test_business_day_before_cutoff_is_previous_day` and Task 10 `test_sale_after_midnight_counts_in_previous_day_z`.
5. **Two tills press "resume" on the same suspended basket at the same moment.** Exactly one till gets it; the other is told it was taken. → Task 6 `test_two_tills_resume_same_basket_one_wins`.

---

## File Structure

```
api/src/supermarket/
  checkout/
    rules.py            pure: rounding, line amounts, tax, totals, cash rounding, tenders,
                        refund shares, business day, card-number check, denomination counts
    scale.py            pure: scale-label layouts and decoding
    settings_models.py  CheckoutSettings model
    settings_service.py get/update checkout settings
    settings_routes.py  /api/settings/checkout
    tills_models.py     Till, TillCounter
    tills_service.py    till CRUD, device registration
    tills_routes.py     /api/tills, /api/till/device
    till_auth.py        PIN login, require_till, till session checks
    approval.py         supervisor approval
    basket_models.py    Basket, BasketLine
    basket_service.py   scan, lines, voids, overrides, suspend/resume
    basket_routes.py    /api/baskets/...
    sale_models.py      Sale, SaleLine, SalePayment, StoreCounter
    sale_service.py     complete_basket, manual sales, lookups
    sale_routes.py      /api/baskets/current/complete, /api/sales/...
  shifts/
    models.py           Shift, DrawerEntry, CashMovement
    service.py          open/close, drawer entries, cash movements, expected cash
    routes.py           /api/shifts/...
  returns/
    models.py  service.py  routes.py
  fiscal/
    __init__.py         FiscalModule protocol, active module
    plain.py            PlainReceiptModule
    routes.py           /api/sales/{id}/receipt, /api/returns/{id}/receipt, /api/till/no-sale
  reports/
    z_report.py         Z report queries and assembly
    routes.py           /api/reports/z
  migrations/versions/0009_product_plu.py … 0015_returns_manual.py
web/src/features/
  till/                 the till app (route /till)
  tills/                back office: tills admin, checkout settings
  reports/              back office: Z report
  manual-sales/         back office: enter sales after the fact
docs/operations/till-setup.md
docs/operations/manual-sale-procedure.md
scripts/e2e.sh          extended: phase 2 acceptance
scripts/scan-latency.py
web/e2e/phase2.spec.ts
```

---

### Task 1: Checkout rules

**Files:**
- Create: `api/src/supermarket/checkout/__init__.py`, `api/src/supermarket/checkout/rules.py`
- Test: `api/tests/test_checkout_rules.py`

**Interfaces:**
- Consumes: nothing beyond the standard library (`zoneinfo` is allowed). The module must stay pure.
- Produces (all in `supermarket.checkout.rules`):
  - `class Rounding(StrEnum)`: `HALF_UP = "half_up"`, `HALF_EVEN = "half_even"`.
  - `divide_round(numerator: int, denominator: int, mode: Rounding = Rounding.HALF_UP) -> int`
    - Exact integer arithmetic; no floats or `Decimal` rounding of floats.
    - `denominator > 0`.
    - Symmetric for negative numerators.
  - `line_amount(*, unit_type: Literal["each", "weight"], quantity: int, unit_price_minor: int, mode: Rounding) -> int`
  - `line_tax(*, amount_minor: int, rate_bp: int, prices_include_tax: bool, mode: Rounding) -> int`
  - `@dataclass(frozen=True) class TaxedLine: amount_minor: int; rate_bp: int`
  - `@dataclass(frozen=True) class TaxBand: rate_bp: int; amount_minor: int; tax_minor: int`
  - `@dataclass(frozen=True) class Totals: amount_minor: int; tax_minor: int; total_minor: int; bands: tuple[TaxBand, ...]`
    - Bands are sorted by `rate_bp`.
  - `basket_totals(lines: Sequence[TaxedLine], *, prices_include_tax: bool, mode: Rounding) -> Totals`
  - `cash_due(amount_minor: int, increment_minor: int) -> int`
    - Rounds half-up to the nearest multiple of the increment.
    - An increment of 1 changes nothing.
    - It is used for both cash sales and cash refunds.
  - `@dataclass(frozen=True) class TenderIn: method: str; is_cash: bool; amount_minor: int`
  - `@dataclass(frozen=True) class Settlement: non_cash_minor: int; cash_applied_minor: int; cash_tendered_minor: int; change_minor: int; rounding_minor: int`
  - `class TenderError(ValueError)` with `.code` set to one of `"no_tenders"`, `"non_positive"`, `"non_cash_over_total"`, `"underpaid"`, `"overpaid"`.
  - `settle(total_minor: int, tenders: Sequence[TenderIn], cash_increment_minor: int) -> Settlement`
  - `refund_share(*, line_amount_minor: int, line_quantity: int, returned_before: int, refunded_before_minor: int, returning: int) -> int`
    - Cumulative: `divide_round(line_amount × (returned_before + returning), line_quantity) − refunded_before_minor`, rounding half-up.
    - So any sequence of partial returns sums exactly to the line amount.
    - `ValueError("over_return")` if `returned_before + returning > line_quantity`.
  - `business_day(at: datetime, timezone: str, cutoff: time) -> date`
  - `business_day_end(day: date, timezone: str, cutoff: time) -> datetime`
    - The UTC instant the business day ends: `day + 1` at the cut-off, in the store's zone.
  - `is_card_number(text: str) -> bool`
  - `clean_reference(text: str) -> str`
    - Strips the text.
    - Raises `ValueError("reference_invalid")` for empty, over 40 characters or non-printable input.
    - Raises `ValueError("card_number")` when `is_card_number` is true.
  - `count_total(counts: Mapping[int, int], denominations: Sequence[int]) -> int`
    - Raises `ValueError("unknown_denomination")` for a denomination not configured.
    - Raises `ValueError("negative_count")` for a negative count.

- [ ] **Step 1: Write the failing tests**

```python
def test_divide_round_half_up_and_half_even():
    assert divide_round(5, 2) == 3 and divide_round(-5, 2) == -3
    assert divide_round(5, 2, Rounding.HALF_EVEN) == 2 and divide_round(7, 2, Rounding.HALF_EVEN) == 4
    assert divide_round(10**15 + 1, 2) == 5 * 10**14 + 1          # no float loss

def test_weight_line_amount_rounds_once():
    # 0.755 kg at 12.99/kg = 9.80745 → 981 (exponent 2)
    assert line_amount(unit_type="weight", quantity=755, unit_price_minor=1299, mode=Rounding.HALF_UP) == 981
    assert line_amount(unit_type="each", quantity=3, unit_price_minor=250, mode=Rounding.HALF_UP) == 750

def test_inclusive_and_exclusive_tax():
    assert line_tax(amount_minor=1150, rate_bp=1500, prices_include_tax=True, mode=Rounding.HALF_UP) == 150
    assert line_tax(amount_minor=1000, rate_bp=1500, prices_include_tax=False, mode=Rounding.HALF_UP) == 150

def test_totals_tax_per_line_then_summed_with_bands():
    t = basket_totals([TaxedLine(333, 1500), TaxedLine(333, 1500), TaxedLine(500, 0)],
                      prices_include_tax=True, mode=Rounding.HALF_UP)
    assert t.tax_minor == 43 + 43 and t.total_minor == 1166
    assert [b.rate_bp for b in t.bands] == [0, 1500]

def test_cash_due_rounds_to_increment_iqd():
    assert cash_due(1130, 250) == 1250 and cash_due(1124, 250) == 1000 and cash_due(1125, 250) == 1250
    assert cash_due(1130, 1) == 1130

def test_settle_split_tender_with_change_and_rounding():
    s = settle(1130, [TenderIn("card", False, 500), TenderIn("cash", True, 1000)], 250)
    assert (s.non_cash_minor, s.cash_applied_minor, s.change_minor, s.rounding_minor) == (500, 750, 250, 120)

def test_settle_refusals():
    for total, tenders, code in [
        (100, [], "no_tenders"),
        (100, [TenderIn("card", False, 150)], "non_cash_over_total"),
        (100, [TenderIn("cash", True, 50)], "underpaid"),
        (100, [TenderIn("card", False, 100), TenderIn("cash", True, 10)], "overpaid"),
        (100, [TenderIn("cash", True, 0)], "non_positive"),
    ]:
        with pytest.raises(TenderError) as e:
            settle(total, tenders, 1)
        assert e.value.code == code

def test_refund_shares_sum_exactly_to_line_total():
    done_qty = done_minor = 0
    for _ in range(3):
        share = refund_share(line_amount_minor=1000, line_quantity=3, returned_before=done_qty,
                             refunded_before_minor=done_minor, returning=1)
        done_qty, done_minor = done_qty + 1, done_minor + share
    assert done_minor == 1000
    with pytest.raises(ValueError, match="over_return"):
        refund_share(line_amount_minor=1000, line_quantity=3, returned_before=3,
                     refunded_before_minor=1000, returning=1)

def test_business_day_before_cutoff_is_previous_day():
    at = datetime(2026, 3, 10, 22, 30, tzinfo=UTC)   # 01:30 next day in Asia/Baghdad (UTC+3)
    assert business_day(at, "Asia/Baghdad", time(4, 0)) == date(2026, 3, 10)
    assert business_day_end(date(2026, 3, 10), "Asia/Baghdad", time(4, 0)) == datetime(2026, 3, 11, 1, 0, tzinfo=UTC)

def test_business_day_end_across_dst_change():
    # Europe/London springs forward 2026-03-29 01:00 UTC; the day ending at 04:00 local is 03:00 UTC
    assert business_day_end(date(2026, 3, 28), "Europe/London", time(4, 0)) == datetime(2026, 3, 29, 3, 0, tzinfo=UTC)

def test_reference_that_is_a_card_number_is_refused():
    for pan in ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111"]:
        with pytest.raises(ValueError, match="card_number"):
            clean_reference(pan)
    assert clean_reference(" 123456 ") == "123456"
    assert clean_reference("4111111111111112") == "4111111111111112"   # fails Luhn: not a card

def test_count_total():
    assert count_total({25000: 2, 250: 3}, [25000, 250]) == 50750
    with pytest.raises(ValueError, match="unknown_denomination"):
        count_total({7: 1}, [25000])
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `cd api && uv run pytest tests/test_checkout_rules.py -q`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement `checkout/rules.py` with the signatures above**

Implement `divide_round` with `divmod` on absolute values. Compare `2 × remainder` with the denominator to decide halves, then restore the sign.

- [ ] **Step 4: Run the tests and confirm they pass; add `checkout/rules.py` to the pure-module import check**

Run: `cd api && uv run pytest tests/test_checkout_rules.py -q && uv run ruff check src tests`
Expected: all pass, ruff clean.

Phase 1 has a test that the rules modules import no SQLAlchemy, FastAPI or psycopg; find it with `grep -rn "csv_io" api/tests`. Add `checkout/rules.py` to its list.

- [ ] **Step 5: Commit** `git commit -m "Add pure checkout rules: rounding, tax, tenders, refunds, business day"`

---

### Task 2: Scale labels and product PLU

**Files:**
- Create: `api/src/supermarket/checkout/scale.py`, `api/migrations/versions/0009_product_plu.py`
- Modify:
  - `catalogue/models.py`: `plu`.
  - `catalogue/service.py`: `ProductInput`, `ProductPatch` and the output.
  - `catalogue/routes.py`.
  - `catalogue/csv_io.py` and `catalogue/importer.py`: an optional `plu` column.
  - `web/src/features/products/` form and detail: a PLU field.
- Test: `api/tests/test_scale.py`, additions to `api/tests/test_catalogue.py` and `api/tests/test_import.py`

**Interfaces:**
- Consumes: `catalogue.barcodes.gtin_check_digit`, `InvalidBarcode`.
- Produces:
  - `@dataclass(frozen=True) class ScaleLayout: pattern: str; value_kind: Literal["weight_g", "price_minor"]; value_scale: int = 1`
    - `pattern` is 13 characters long.
    - It starts with a 2-digit literal prefix `20`–`29`. Literal digits may only appear at the start.
    - The rest uses these letters:
      - `I` item code digits (1–6 of them, consecutive).
      - `V` value digits (4–6, consecutive).
      - `X` ignored digits, such as a scale-internal price check digit.
      - `C` the final EAN check digit, exactly one, last.
    - `value_scale` multiplies the read value. For example, 10 for a label that prints weight in units of 10 g.
  - `parse_layouts(raw: list[dict]) -> list[ScaleLayout]`
    - Raises `ValueError("layout_invalid")` for a bad pattern.
    - Raises `ValueError("layout_overlap")` if two layouts share a prefix.
  - `@dataclass(frozen=True) class ScaleRead: item_code: str; value_kind: str; value: int`
    - `item_code` has its leading zeros stripped; `"0"` if every digit is zero.
  - `read_scale_barcode(scanned: str, layouts: Sequence[ScaleLayout]) -> ScaleRead | None`
    - Accepts the 13-digit scan, or its normalised 14-digit form with a leading `0`.
    - Returns `None` when no layout's prefix matches.
    - Raises `InvalidBarcode("check_digit")` when the final check digit is wrong.
  - `normalise_plu(text: str) -> str`
    - 1–6 ASCII digits, leading zeros stripped.
    - Otherwise `ValueError("plu_invalid")`.
  - `products.plu text NULL UNIQUE` (migration 0009).
    - Exposed as `plu: str | None` on product input, patch and output.
    - Settable from the CSV column `plu`.
    - A PLU that already belongs to another product fails with `409 plu_taken`. In an import it fails with a line-numbered error like duplicate barcodes.

- [ ] **Step 1: Write the failing tests**

```python
WEIGHT = ScaleLayout(pattern="21IIIIIVVVVVC", value_kind="weight_g")
PRICE = ScaleLayout(pattern="22IIIIXVVVVVC", value_kind="price_minor")

def _ean(body12: str) -> str:
    return body12 + str(gtin_check_digit(body12))

def test_reads_weight_label():
    assert read_scale_barcode(_ean("210012301255"), [WEIGHT, PRICE]) == ScaleRead("123", "weight_g", 1255)

def test_reads_price_label_and_normalised_form():
    code = _ean("220123904500")
    assert read_scale_barcode("0" + code, [WEIGHT, PRICE]) == ScaleRead("123", "price_minor", 4500)

def test_other_prefix_is_not_a_scale_label():
    assert read_scale_barcode("5901234123457", [WEIGHT]) is None

def test_bad_check_digit_raises():
    with pytest.raises(InvalidBarcode):
        read_scale_barcode("2100123012550", [WEIGHT])   # correct check digit is not 0

def test_layout_validation():
    for bad in ["19IIIIIVVVVVC", "21IIIIIVVVVV", "21IVIVIVVVVVC", "21IIIIIIIVVVC"]:
        with pytest.raises(ValueError):
            parse_layouts([{"pattern": bad, "value_kind": "weight_g"}])
    with pytest.raises(ValueError, match="layout_overlap"):
        parse_layouts([{"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g"},
                       {"pattern": "21IIIIXVVVVVC", "value_kind": "price_minor"}])
```

Catalogue and import tests:
- `test_plu_round_trip_and_uniqueness`: create with `plu="00123"`, read back `"123"`, a second product with `"123"` gives `409 plu_taken`.
- `test_import_plu_column`: a CSV with a `plu` column sets it; a duplicate PLU in the file is reported with both line numbers.

- [ ] **Step 2: Run them and confirm they fail.** Run `cd api && uv run pytest tests/test_scale.py tests/test_catalogue.py tests/test_import.py -q`.

- [ ] **Step 3: Implement**
  - Write `checkout/scale.py` and add it to the pure-module check.
  - Migration `0009_product_plu`: `ALTER TABLE products ADD COLUMN plu text UNIQUE` with a `CHECK (plu ~ '^[1-9][0-9]{0,5}$' OR plu = '0')`.
  - Wire `plu` through the catalogue service, routes, CSV export and import, and audit snapshots.
  - Web: add a PLU input to the product form, with `dir="ltr"`, `inputMode="numeric"` and en+ar strings. Regenerate `schema.ts` with `npm run gen:api`.

- [ ] **Step 4: Run the tests and confirm they pass:** `cd api && uv run pytest -q`; `cd web && npm run typecheck && npm test`. Expected: all pass.

- [ ] **Step 5: Commit** `git commit -m "Add scale label decoding and product PLU"`

---

### Task 3: Tills, checkout settings, permissions, audit columns

**Files:**
- Create:
  - `api/migrations/versions/0010_tills_settings.py`
  - `checkout/settings_models.py`, `checkout/settings_service.py`, `checkout/settings_routes.py`
  - `checkout/tills_models.py`, `checkout/tills_service.py`, `checkout/tills_routes.py`
- Modify:
  - `auth/permissions.py`
  - `audit/models.py`, `audit/service.py`
  - `core/context.py`
  - `stores/service.py`: `create_store` also creates the settings row.
  - `app.py`
- Test: `api/tests/test_tills.py`, `api/tests/test_checkout_settings.py`, additions to `api/tests/test_audit.py`

**Interfaces:**
- Consumes: `require`, `CtxDep`, `audit.service.record`, `Settings.cookie_secure`.
- Produces:
  - **New permissions.** Each is added to `Permission` and `DEFAULT_ROLE_PERMISSIONS`. Supervisor holds every cashier permission, and manager every supervisor one (§7.1).

    | Permission | Value | Lowest default role |
    |---|---|---|
    | `TILL_SELL` | `"till.sell"` | cashier |
    | `TILL_VOID_BASKET` | `"till.void_basket"` | supervisor |
    | `TILL_PRICE_OVERRIDE` | `"till.price_override"` | supervisor |
    | `TILL_NO_SALE` | `"till.no_sale"` | supervisor |
    | `TILL_CASH_MOVEMENT` | `"till.cash_movement"` | supervisor |
    | `REFUNDS_ISSUE` | `"refunds.issue"` | supervisor |
    | `REFUNDS_NO_RECEIPT` | `"refunds.no_receipt"` | supervisor |
    | `REFUNDS_LARGE` | `"refunds.large"` | manager |
    | `REPORTS_VIEW` | `"reports.view"` | manager |
    | `SALES_MANUAL_ENTRY` | `"sales.manual_entry"` | manager |
    | `TILLS_MANAGE` | `"tills.manage"` | admin only |

    Migration 0010 inserts the new pairs into `role_permissions` for the default roles that exist. It uses frozen literals and ignores conflicts.
  - **`require_any(*perms) -> Callable[..., Ctx]`** in `auth/deps.py`: like `require`, but passes when the actor holds at least one of `perms`. It is used wherever this plan says "needs X or Y".
  - **Context and audit.**
    - `Ctx` gains `till_id: UUID | None = None`.
    - `audit_log` gains `till_id uuid NULL` and `approved_by uuid NULL`.
    - `audit.service.record(..., approved_by: UUID | None = None)` fills `till_id` from `ctx.till_id`. So does `entry_values`.
  - **Tills.**
    - `tills`: `id, store_id, code (^[A-Z0-9]{1,8}$, unique per store), name, is_active, device_token_hash bytea UNIQUE NULL, device_registered_at, created_at`.
    - `till_counters`: `till_id PK, next_receipt_number int NOT NULL DEFAULT 1`. It is created with the till.
    - `sm_app` gets `SELECT, INSERT, UPDATE` on both.
  - **Checkout settings.** `checkout_settings` has `store_id PK` and these columns:

    | Column | Type and default | Rule |
    |---|---|---|
    | `tax_rounding` | text, `'half_up'` | |
    | `cash_rounding_minor` | int, `1` | ≥ 1 |
    | `denominations` | bigint[], `'{}'` | each > 0, unique |
    | `tenders` | jsonb | default below |
    | `refund_limit_minor` | bigint NULL | NULL means no limit |
    | `price_override_max_bp` | int, `5000` | 0–10000 |
    | `blind_close` | bool, `true` | |
    | `till_idle_lock_minutes` | int, `5` | 1–240 |
    | `receipt_header` | jsonb, `'{}'` | |
    | `scale_layouts` | jsonb, `'[]'` | |
    | `updated_at` | | |

    - The default `tenders` is `[{"code":"cash","kind":"cash","label":{"en":"Cash","ar":"نقدًا"}},{"code":"card","kind":"recorded","label":{"en":"Card","ar":"بطاقة"},"requires_reference":true}]`.
    - The `receipt_header` keys are `legal_name`, `address`, `tax_id`, `phone` and `footer`, each up to 200 characters.
    - Migration 0010 adds a row for every existing store.
  - **Settings service and routes.**
    - `get_checkout_settings(session, store_id) -> CheckoutSettings`
    - `update_checkout_settings(ctx, patch: CheckoutSettingsPatch) -> CheckoutSettings`
      - Validates the scale layouts with `parse_layouts`.
      - Tender codes match `^[a-z][a-z0-9_]{0,19}$`.
      - Exactly one tender has kind `cash`, with code `cash`.
      - Writes the audit action `settings.checkout.update` with before and after.
    - `GET /api/settings/checkout` needs `till.sell` or `settings.manage`. The till needs the tenders, layouts and header.
    - `PUT /api/settings/checkout` needs `settings.manage`.
  - **Tills service.**
    - `create_till(ctx, *, code, name) -> Till`
    - `update_till(ctx, till_id, *, name=None, is_active=None) -> Till`
      - Deactivating a till also revokes its till sessions.
    - `register_device(ctx, till_id) -> str`
      - Returns a new raw token: `secrets.token_urlsafe(32)`.
      - Stores its SHA-256 and replaces any earlier device.
    - `till_for_device(session, raw_token: str | None) -> Till | None`
      - Returns only an active till.
    - Audit actions: `till.create`, `till.update`, `till.register_device`.
  - **Tills routes.**
    - These need `tills.manage`:
      - `GET /api/tills`
      - `POST /api/tills`
      - `PATCH /api/tills/{id}`
      - `POST /api/tills/{id}/register-device`, which sets the cookie `sm_till`: httpOnly, `Secure` per `cookie_secure`, `SameSite=Strict`, path `/api`, max-age 10 years.
    - `GET /api/till/device` is public. It answers `{"till": {"id","code","name"}, "store": {"id","name","currency_code","currency_exponent","default_locale"}}` or `404 not_a_till`.

- [ ] **Step 1: Write the failing tests**
  - `test_default_roles_have_new_permissions`: cashier has `till.sell` and not `refunds.issue`; supervisor ⊇ cashier; manager ⊇ supervisor; `tills.manage` only on admin.
  - `test_migration_grants_new_permissions_to_existing_roles`: read `role_permissions` after migrating.
  - `test_register_device_sets_cookie_and_replaces_old`: the second registration makes the first token resolve to `None`.
  - `test_device_endpoint_unknown_cookie_404` and `test_inactive_till_is_not_a_till`.
  - `test_till_code_unique_per_store` gives `409 till_code_taken`.
  - `test_checkout_settings_validation`: a bad tender code, two cash tenders, an overlapping scale layout and `cash_rounding_minor=0` each give 422 with a specific `code`.
  - `test_settings_update_audited_with_before_after`.
  - `test_audit_records_till_and_approver`: `record(ctx_with_till, ..., approved_by=sup.id)` stores both.
  - `test_sm_app_cannot_update_audit_till_columns`: still insert-only.

- [ ] **Step 2: Run them and confirm they fail**
- [ ] **Step 3: Implement migration 0010, the models, the services and the routes; register the routers in `app.py`**
- [ ] **Step 4: Run the whole API suite and ruff; confirm they pass**
- [ ] **Step 5: Commit** `git commit -m "Add tills, checkout settings, checkout permissions, audit till and approver"`

---

### Task 4: Till PIN login, till sessions and supervisor approval

**Files:**
- Create: `checkout/till_auth.py`, `checkout/approval.py`, `api/migrations/versions/0011_pins_till_sessions.py`
- Modify:
  - `auth/models.py`: `User.pin_hash`, `UserSession.till_id`.
  - `auth/service.py`: `set_pin`, lockout shared with PIN.
  - `auth/admin_routes.py`: `PUT /api/users/{id}/pin`.
  - `auth/deps.py`: `current_ctx` reads `till_id`.
  - `auth/routes.py`: `/api/auth/me` adds `till`.
- Test: `api/tests/test_till_auth.py`, `api/tests/test_approval.py`

**Interfaces:**
- Consumes: `till_for_device`, `get_checkout_settings`, `auth.passwords` hashing, the Phase 1 lockout settings, and `_ensure_assignable` (R30).
- Produces:
  - **Schema.** `users.pin_hash text NULL` and `user_sessions.till_id uuid NULL REFERENCES tills`.
  - **Setting a PIN.** `set_pin(ctx, user_id, pin: str) -> None`
    - The PIN is 4–8 ASCII digits; otherwise `422 pin_invalid`.
    - It is hashed with Argon2id.
    - It follows the R30 rule: only for users whose role is assignable by the actor.
    - Audit action `user.set_pin`; no PIN value appears anywhere.
    - The route is `PUT /api/users/{id}/pin {pin}` and needs `users.manage`.
  - **Till login.** `till_login(session, clock, settings, *, device_token, username, pin) -> LoginResult`
    - Requires an active till for the device; otherwise `403 not_a_till`.
    - The user must be on the till's store and have `till.sell`; otherwise `403`.
    - The same lockout counters as password login apply.
    - A user with no PIN fails exactly like a wrong PIN, with the same timing (dummy verify).
    - The session it creates has `till_id` set.
    - Till sessions expire after `checkout_settings.till_idle_lock_minutes` of inactivity instead of `session_idle_minutes`. The absolute limit is unchanged. Background polls still don't slide them.
  - **Till routes.**
    - `POST /api/till/login {username, pin}` sets the `sm_session` cookie. It answers 200 with the same body as `/api/auth/me`.
    - `/api/auth/me` gains `till: {id, code, name} | null`.
  - **`current_ctx`.**
    - For a session with `till_id`, the request must also carry an `sm_till` cookie that resolves to that same active till; otherwise `401`.
    - The `Ctx` then has `till_id` set and `actor.source == "till"`.
  - **`require_till(*perms) -> Callable[..., Ctx]`**
    - Like `require`, but also `403 till_required` when `ctx.till_id is None`.
    - Use it as `Annotated[Ctx, Depends(require_till(P.X), scope="function")]`.
  - **Approval.**
    - `class ApprovalIn(BaseModel): username: str; pin: str`. It is reused by every guarded body.
    - `authorize(ctx, permission: Permission, approval: ApprovalIn | None) -> UUID | None`. It returns `None` when the actor holds the permission. Otherwise, in order:
      - `403 approval_required`, with `details {"permission": "..."}`, when no approval was given.
      - `403 approval_invalid` for:
        - a wrong PIN, which counts a failure on the approver;
        - a locked or inactive approver, another store, or an approver without the permission;
        - an approver who is the actor themself.
      - Otherwise it returns the approver's id.
    - It must be called only inside a till ctx; otherwise `403 till_required`.

- [ ] **Step 1: Write the failing tests**
  - `test_pin_login_requires_registered_till`: without the cookie you get `403 not_a_till`; with a token for an inactive till, the same.
  - `test_pin_login_wrong_pin_locks_after_max_failures`, using `login_max_failures`, and `test_user_without_pin_fails_like_wrong_pin`.
  - `test_pin_login_user_from_other_store_refused`.
  - `test_till_session_unusable_without_till_cookie`: the session cookie alone answers 401 on `/api/auth/me`.
  - `test_till_session_idle_expiry_uses_till_setting`: advance the `FixedClock` by 6 minutes with the 5-minute setting, and you get 401.
  - `test_require_till_refuses_backoffice_session` gives `403 till_required`.
  - `test_set_pin_validation_and_r30` and `test_set_pin_audit_has_no_pin`.
  - Approval:
    - `test_authorize_holder_needs_no_approval`
    - `test_authorize_missing_returns_approval_required`
    - `test_authorize_wrong_pin_counts_failure_on_approver`
    - `test_authorize_cannot_approve_self`
    - `test_authorize_approver_without_permission_refused`

- [ ] **Step 2: Run them and confirm they fail**
- [ ] **Step 3: Implement migration 0011 and the code above**
- [ ] **Step 4: Run the API suite and confirm it passes**
- [ ] **Step 5: Commit** `git commit -m "Add till PIN login, till sessions and supervisor approval"`

---

### Task 5: Shifts, drawer and cash movements

**Files:**
- Create: `shifts/__init__.py`, `shifts/models.py`, `shifts/service.py`, `shifts/routes.py`, `api/migrations/versions/0012_shifts.py`
- Test: `api/tests/test_shifts.py`

**Interfaces:**
- Consumes: `require_till`, `authorize`, `rules.count_total`, `rules.business_day`, `get_checkout_settings`, `audit.record`.
- Produces:
  - **`shifts` table:** `id, store_id, till_id, user_id, business_day date, opened_at, opening_float_minor, opening_counts jsonb NULL, closed_at NULL, closed_by NULL, closing_counts jsonb NULL, counted_minor NULL, expected_minor NULL, variance_minor NULL`.
    - Partial unique indexes on `(till_id) WHERE closed_at IS NULL` and `(user_id) WHERE closed_at IS NULL`.
    - `sm_app` gets `SELECT, INSERT, UPDATE`.
  - **`drawer_entries` table:** `id, shift_id, kind text, amount_minor bigint (signed), reference_type, reference_id, created_at`.
    - `kind` is one of `float`, `sale`, `refund`, `paid_in`, `paid_out`, `pickup`.
    - `sm_app` gets `SELECT, INSERT` only.
    - Every movement of physical cash in a drawer is one row here, and nowhere else.
  - **`cash_movements` table:** `id, shift_id, kind (paid_in|paid_out|pickup), amount_minor > 0, reason text NOT NULL, created_by, approved_by NULL, created_at`.
    - `sm_app` gets `SELECT, INSERT` only.
  - **Service functions.**
    - `open_shift(ctx, *, opening_float_minor: int | None, counts: dict[int, int] | None) -> Shift`
      - Give exactly one of the two arguments; the counts are totalled with `count_total`.
      - Writes a `float` drawer entry.
      - Fails with `409 shift_open` for this till or this user.
      - Audit action `shift.open`.
    - `current_shift(ctx) -> Shift | None`: the open shift of this till.
    - `require_own_shift(ctx) -> Shift`
      - `409 no_shift` when the till has none.
      - `409 shift_not_yours` when the open shift belongs to another user.
      - Used by every selling and refunding call from Task 6 on.
    - `add_drawer_entry(ctx, shift: Shift, *, kind: str, amount_minor: int, reference: tuple[str, UUID] | None) -> None`
    - `record_cash_movement(ctx, *, kind, amount_minor, reason, approval: ApprovalIn | None) -> CashMovement`
      - Needs `till.cash_movement` through `authorize`.
      - The signed drawer entry is positive for `paid_in` and negative otherwise.
      - Audit action `cash.paid_in`, `cash.paid_out` or `cash.pickup`, with `approved_by`.
    - `expected_cash(session, shift_id) -> int`: the sum of `drawer_entries.amount_minor`.
    - `close_shift(ctx, *, counts: dict[int, int]) -> Shift`
      - Locks the shift `FOR UPDATE`.
      - Fails with `409 basket_open` if the till has an open basket with live lines. This check is added in Task 6; until then leave a guarded hook. Task 6 fills it.
      - Fails with `409 denominations_not_configured` when the store has none.
      - Stores the counted, expected and variance figures; audit action `shift.close`.
  - **Routes** (all `require_till(TILL_SELL)`):
    - `POST /api/shifts/open`.
    - `GET /api/shifts/current`. This returns `expected_minor` only when `blind_close` is false or the actor has `reports.view`; otherwise the field is `null`.
    - `POST /api/shifts/current/cash-movements`.
    - `POST /api/shifts/current/close`, which returns the expected, counted and variance figures.

- [ ] **Step 1: Write the failing tests**
  - `test_open_with_counts_totals_float`, `test_one_open_shift_per_till_and_per_user`.
  - `test_blind_close_hides_expected_from_cashier_until_closed`, and the setting off shows it.
  - `test_paid_out_needs_supervisor_approval_and_records_both`.
  - `test_pickup_reduces_expected_cash`.
  - `test_close_variance`: float 100,000, paid in 5,000, pickup 50,000, counted 54,750 → expected 55,000, variance −250.
  - `test_close_unknown_denomination_422`, `test_close_without_denominations_409`.
  - `test_cash_movements_insert_only_for_sm_app`.
  - `test_other_user_cannot_sell_on_open_shift` (`require_own_shift`).

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Add shifts, drawer entries and cash movements"`

---

### Task 6: Baskets

**Files:**
- Create: `checkout/basket_models.py`, `checkout/basket_service.py`, `checkout/basket_routes.py`, `api/migrations/versions/0013_baskets.py`
- Modify: `shifts/service.py`: the `basket_open` check in `close_shift`.
- Test: `api/tests/test_baskets.py`, `api/tests/test_basket_concurrency.py`

**Interfaces:**
- Consumes:
  - `normalise_barcode`, `read_scale_barcode`, `parse_layouts`.
  - `pricing.service.current_prices` and `pricing.tax_service.current_rate_bp`.
  - `rules.line_amount` and `basket_totals`.
  - `require_own_shift`, `authorize`, `business_day_end`.
- Produces:
  - **`baskets` table:** `id, store_id, till_id NULL, shift_id NULL, status, created_by, created_at, suspended_at, suspended_by, expires_at NULL, closed_at NULL, sale_id NULL`.
    - `status` is one of `open`, `suspended`, `completed`, `voided`.
    - A partial unique index on `(till_id) WHERE status='open'`.
  - **`basket_lines` table:** `id, basket_id, position, product_id, sku, name jsonb, unit_type, tax_class_id, tax_class_code, tax_rate_bp, barcode NULL, quantity, unit_price_minor, original_price_minor, price_source, amount_minor, voided_at NULL, voided_by NULL, void_approved_by NULL, override_by NULL, override_approved_by NULL, override_reason NULL, created_at`.
    - `price_source` is one of `price`, `label` or `override`.
    - `sm_app` gets `SELECT, INSERT, UPDATE` on both tables.
  - **Response models.**
    - `BasketOut {id, status, lines: [LineOut], totals: {amount_minor, tax_minor, total_minor, bands}, suspended_at, expires_at}`.
    - `LineOut` carries the line columns plus `discount_minor = original amount − amount`.
  - **Service functions.** Each takes the ctx; each locks the basket `FOR UPDATE` first; each needs `require_own_shift`.
    - `current_basket(ctx) -> Basket | None`
    - `scan(ctx, code: str) -> Basket`
      - A scale label is decoded first. Its PLU finds the product:
        - `weight_g`: the quantity is the label weight × `value_scale`, priced at the current per-kg price.
        - `price_minor`: the amount is the label price and `price_source="label"`.
          - For a `weight` product the grams are `divide_round(label × 1000, price_per_kg)`, and at least 1.
          - For an `each` product the quantity is 1.
      - Otherwise the code goes through `normalise_barcode` and the barcode lookup.
      - It creates the basket if none is open.
      - Errors:
        - `404 unknown_barcode` with `details {"code": the scan}`, including an unknown PLU.
        - `409 no_price` with `details {"product_id"}`.
        - A `weight` product scanned from a plain barcode needs a weight: `409 weight_required` with `details {"product_id"}`.
    - `add_product(ctx, product_id: UUID, quantity: int | None) -> Basket`
      - Used for search results and manual weight entry.
      - Quantity: `each` 1–9,999; `weight` 1–100,000 g.
    - `set_quantity(ctx, line_id, quantity) -> Basket`
      - Refused with `409 label_priced` for `price_source="label"`.
    - `void_line(ctx, line_id, reason: str | None) -> Basket`
      - The cashier may do this (§7.1).
      - Audit action `basket.void_line`.
    - `override_price(ctx, line_id, *, unit_price_minor: int, reason: str, approval) -> Basket`
      - Needs `till.price_override` via `authorize`.
      - A reduction over `price_override_max_bp` of the original gives `409 override_over_limit`. Increases are allowed.
      - Audit action `basket.price_override` with before and after.
    - `void_basket(ctx, reason: str, approval) -> None`
      - Needs `till.void_basket`.
      - Sets the status to `voided`; audit action `basket.void`.
    - `suspend(ctx) -> Basket`
      - Needs at least one live line.
      - Sets `till_id` and `shift_id` to NULL and `expires_at = business_day_end(today's business day)`.
      - Audit action `basket.suspend`.
    - `list_suspended(ctx) -> list[Basket]`: the store's baskets that have not expired, newest first.
    - `resume(ctx, basket_id) -> Basket`
      - Locks the target, then this till's open basket, in sorted id order.
      - Errors:
        - `409 basket_taken` unless the target is still `suspended`.
        - `409 basket_expired` after `expires_at`.
        - `409 basket_open` when this till's open basket has live lines. An empty open basket is set to `voided`, without audit.
  - **Routes** (`require_till(TILL_SELL)` unless noted):
    - `GET /api/baskets/current`
    - `POST /api/baskets/current/scan {code}`
    - `POST /api/baskets/current/lines {product_id, quantity}`
    - `PATCH /api/baskets/current/lines/{id} {quantity}`
    - `POST /api/baskets/current/lines/{id}/void {reason?}`
    - `POST /api/baskets/current/lines/{id}/override {unit_price_minor, reason, approval?}`
    - `POST /api/baskets/current/void {reason, approval?}`
    - `POST /api/baskets/current/suspend`
    - `GET /api/baskets/suspended`
    - `POST /api/baskets/{id}/resume`

- [ ] **Step 1: Write the failing tests**
  - `test_scan_each_product_uses_current_price_and_tax_rate`.
  - `test_scan_upc12_finds_ean13_registration`, carrying the Phase 1 lookup through `scan`.
  - `test_scan_weight_label`: PLU 123, 1,255 g at 12.99/kg gives an amount of 1,630.
  - `test_scan_price_label_charges_label_price`: label 4,500 for a product whose current price would give 4,480; amount 4,500, `price_source="label"`.
  - `test_unknown_barcode_and_unknown_plu_are_404_unknown_barcode`.
  - `test_plain_barcode_on_weight_product_needs_weight`.
  - `test_price_change_after_scan_does_not_reprice_line`.
  - `test_void_line_recorded_and_excluded_from_totals`.
  - `test_override_within_limit_with_supervisor_approval`; `test_override_over_limit_refused`; `test_override_without_permission_requires_approval`.
  - `test_suspend_expires_at_business_day_end` (store cut-off 04:00) and `test_resume_after_expiry_409`.
  - `test_resume_on_another_till`.
  - `test_two_tills_resume_same_basket_one_wins`: two sessions on two connections, with a barrier; exactly one 200 and one `409 basket_taken`.
  - `test_close_shift_refused_with_open_basket`.
  - `test_scan_requires_own_open_shift`.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Add server-side baskets with scale labels, voids, overrides, suspend and resume"`

---

### Task 7: Completing a sale

**Files:**
- Create: `checkout/sale_models.py`, `checkout/sale_service.py`, `checkout/sale_routes.py`, `api/migrations/versions/0014_sales.py`
- Test: `api/tests/test_sales.py`, `api/tests/test_sale_concurrency.py`

**Interfaces:**
- Consumes:
  - `basket_service` locking.
  - `rules.basket_totals`, `settle`, `clean_reference`, `business_day`.
  - `stock.service.record_movement(ctx, product_id=, movement_type=MovementType.SOLD, quantity_delta=-q, reason=None, reference=("sale", sale.id))`.
  - `shifts.service.add_drawer_entry`, `audit.record`.
- Produces:
  - **`sales` table:** `id, store_id, till_id NULL, shift_id NULL, basket_id NULL UNIQUE, idempotency_key uuid UNIQUE, receipt_code text, receipt_number int NULL, business_day, occurred_at, recorded_at, cashier_id, amount_minor, tax_minor, total_minor, discount_minor, cash_rounding_minor, cash_tendered_minor, change_minor, is_manual bool DEFAULT false, manual_note NULL`.
    - Unique on `(store_id, receipt_code)` and on `(till_id, receipt_number)`.
    - Indexes on `(store_id, business_day)` and `(till_id, business_day)`.
  - **`sale_lines` table:** `id, sale_id, position, product_id, sku, name jsonb, unit_type, quantity, unit_price_minor, original_price_minor, price_source, amount_minor, discount_minor, tax_class_code, tax_rate_bp, tax_minor`.
  - **`sale_payments` table:** `id, sale_id, method, is_cash, amount_minor, reference NULL`.
    - For cash, `amount_minor` is the cash applied, after rounding.
  - **Grants.** `sm_app` gets `SELECT, INSERT` only on all three. The test checks that UPDATE and DELETE fail.
  - **The sale service.** `complete_basket(ctx, *, idempotency_key: UUID, tenders: list[TenderBody]) -> tuple[Sale, bool]`
    - `TenderBody` is `{method: str, amount_minor: int, reference: str | None}`.
    - The `bool` is `created`. A replay of a completed key returns the existing sale with `False`.
    - A key used by a different basket gives `409 idempotency_conflict`.
    - Lock order is fixed: basket → `till_counters` row → stock (inside `record_movement`).
    - Every method must be a configured tender:
      - an unknown method gives `422 tender_unknown`;
      - a recorded tender with `requires_reference` and no reference gives `422 reference_required`;
      - a reference that fails `clean_reference` gives `422` with its code.
    - `settle` errors map to `422` with the same `code`.
    - An empty basket (no live lines) gives `422 basket_empty`.
    - Each line's tax is recomputed from the stored `tax_rate_bp` with `line_tax`. The sale totals come from `basket_totals`.
    - The receipt code is `f"{till.code}-{n:06d}"`; the counter is incremented in the same transaction.
    - Rows written:
      - one `SOLD` movement per live line;
      - one `sale` drawer entry of `+cash_applied` when the sale takes cash;
      - the basket set to `completed` with `sale_id`;
      - audit action `sale.complete`, with the receipt code and totals.
    - A concurrent replay with the same key waits on the basket lock, then sees `completed` and returns the existing sale. A unique violation on the key is caught and turned into the same replay result.
  - **Lookups.** `get_sale(ctx, sale_id) -> Sale` and `find_by_receipt(ctx, receipt_code) -> Sale`. Both are store-scoped and answer `404` for another store.
  - **Routes.**
    - `POST /api/baskets/current/complete {idempotency_key, tenders}` needs `require_till(TILL_SELL)`. It answers `201` when created and `200` on replay, with `SaleOut` including lines and payments.
    - `GET /api/sales/{id}` and `GET /api/sales/by-receipt/{code}` need `till.sell` or `reports.view`.

- [ ] **Step 1: Write the failing tests**
  - `test_cash_sale_writes_everything_once`: one sale, its lines, a payment, a receipt code ending `-000001`, stock decreased, a drawer entry and an audit row.
  - `test_receipt_numbers_sequential_per_till_no_gaps`: a failed completion (underpaid) does not consume a number. Next is `-000002` after a good one.
  - `test_split_tender_with_change_and_iqd_rounding`: exponent 0, increment 250, total 1,130, card 500 and cash 1,000 give change 250 and rounding 120.
  - `test_card_number_reference_rejected_and_nothing_written`.
  - `test_replay_same_key_returns_same_sale_200`.
  - `test_concurrent_retries_with_same_key_make_one_sale`: three threads on separate connections; one sale, one stock movement per line, one drawer entry, and the counter advanced by 1.
  - `test_key_reused_for_other_basket_409`.
  - `test_sale_allowed_when_stock_goes_negative` (§6.3).
  - `test_sale_lines_keep_values_after_price_and_tax_change`.
  - `test_tax_exclusive_store_total_adds_tax`.
  - `test_sales_tables_insert_only_for_sm_app`.
  - `test_failure_mid_transaction_leaves_basket_open`: patch `record_movement` to raise; nothing is written and the basket is still `open` with its lines.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Complete sales atomically with idempotency and gapless per-till receipt numbers"`

---

### Task 8: Receipts, fiscal module and no-sale

**Files:**
- Create: `fiscal/__init__.py`, `fiscal/plain.py`, `fiscal/routes.py`
- Test: `api/tests/test_receipts.py`

**Interfaces:**
- Consumes: `Sale` and its lines and payments, `get_checkout_settings`, `Store`, `User.display_name`, `authorize`.
- Produces:
  - **The receipt document.**
    - `@dataclass ReceiptDoc` is JSON-serialisable.
    - Header fields: `kind ("sale"|"return"|"no_sale")`, `header: dict` (from `receipt_header`, with the store name as a fallback for `legal_name`), `receipt_code`, `till_code`, `cashier`.
    - `local_time` is an ISO string in the store's timezone.
    - Line fields: `lines: [{name, sku, quantity, unit_type, unit_price_minor, amount_minor, discount_minor, tax_rate_bp}]`.
    - Total fields: `amount_minor`, `tax_minor`, `total_minor`, `bands: [{rate_bp, amount_minor, tax_minor}]`.
    - Payment fields: `payments: [{method, label, amount_minor, reference}]`, `cash_tendered_minor`, `change_minor`, `cash_rounding_minor`.
    - The rest: `currency_code`, `currency_exponent`, `locale`, `is_copy`, `is_manual`, `barcode` (the receipt code).
  - **The fiscal module.**
    - `class FiscalModule(Protocol)` has:
      - `sale_receipt(session, sale_id, *, copy: bool) -> ReceiptDoc`
      - `return_receipt(session, return_id, *, copy: bool) -> ReceiptDoc`
      - `no_sale_slip(ctx, reason) -> ReceiptDoc`
    - `active_module() -> FiscalModule` returns `PlainReceiptModule()`. This is the only place a future fiscal device plugs in (§7.9).
    - Task 9 fills in `return_receipt`. Until then it raises `NotImplementedError` behind a test marked `xfail(strict=True)`, which Task 9 turns into a passing test.
  - **Routes.**
    - `GET /api/sales/{id}/receipt?copy=false|true` needs `till.sell` or `reports.view`.
    - A request with `copy=true` writes the audit action `receipt.reprint`.
    - `POST /api/till/no-sale {reason, approval?}` needs `require_till(TILL_SELL)` plus `authorize(TILL_NO_SALE)`. It writes the audit action `drawer.no_sale` (§6.4) and returns a `no_sale` slip. Printing it opens the drawer.

- [ ] **Step 1: Write the failing tests**
  - `test_receipt_has_legal_header_tax_bands_and_payments`.
  - `test_receipt_time_is_store_local`.
  - `test_reprint_marks_copy_and_audits`.
  - `test_no_sale_requires_supervisor_and_audits_both`.
  - `test_receipt_other_store_404`.
  - `test_active_module_is_plain`.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Add receipt documents behind a fiscal module seam, reprints and no-sale"`

---

### Task 9: Returns

**Files:**
- Create: `returns/__init__.py`, `returns/models.py`, `returns/service.py`, `returns/routes.py`, `api/migrations/versions/0015_returns_manual.py`
- Modify: `fiscal/plain.py` (`return_receipt`)
- Test: `api/tests/test_returns.py`

**Interfaces:**
- Consumes:
  - `find_by_receipt`.
  - `rules.refund_share`, `line_tax`, `cash_due`, `clean_reference`.
  - `record_movement` with `CUSTOMER_RETURN` and `DAMAGED`.
  - `require_own_shift`, `add_drawer_entry`, `authorize`.
  - The `till_counters` row, shared with sales.
- Produces:
  - **`returns` table:** `id, store_id, till_id, shift_id, sale_id NULL, idempotency_key UNIQUE, receipt_code, receipt_number, business_day, occurred_at, created_by, approved_by NULL, refund_minor, tax_minor, method, is_cash, reference NULL, cash_rounding_minor, reason`.
  - **`return_lines` table:** `id, return_id, sale_line_id NULL, product_id, quantity, unit_price_minor, refund_minor, tax_rate_bp, tax_minor, disposition`. `disposition` is `sellable` or `waste`.
  - **Grants.** `sm_app` gets `SELECT, INSERT` only.
  - **Migration 0015.** It also creates the per-store manual-sale counter used by Task 11: `store_counters`, with `store_id PK, next_manual_number int DEFAULT 1`. `sm_app` gets `SELECT, INSERT, UPDATE`.
  - **The return service.** `create_return(ctx, body: ReturnBody) -> tuple[Return, bool]`, idempotent like sales.
    - `ReturnBody` is `{idempotency_key, sale_id?, lines: [{sale_line_id? , product_id?, quantity, disposition}], method, reference?, reason, approval?}`.
    - **With a receipt (`sale_id` set).**
      - Every line names a `sale_line_id` of that sale.
      - The sale lines are locked `FOR UPDATE` in id order.
      - The quantity is at most what is left after earlier returns; otherwise `409 over_return` with `details {"sale_line_id", "remaining"}`.
      - The refund and the tax use `refund_share` on the line amount and on the line tax.
      - Needs `refunds.issue`.
      - `method` is `cash` or a recorded method used on the original sale; otherwise `422 method_not_allowed`.
    - **Without a receipt.**
      - Lines name a `product_id`, priced at the current price with `line_amount`.
      - Needs `refunds.no_receipt`; only `cash` is allowed (§7.4).
      - `reason` is required.
    - **Large refunds.** A refund total over `refund_limit_minor` also needs `refunds.large` via `authorize`. The `approved_by` recorded is that approver.
    - **Cash refunds.**
      - They use `cash_due` for the amount handed over and store the rounding.
      - They require the actor's own open shift and write a negative `refund` drawer entry.
    - **Stock.**
      - `sellable`: one `CUSTOMER_RETURN +q`.
      - `waste`: `CUSTOMER_RETURN +q` then `DAMAGED −q` with the reason `"customer return: waste"`.
    - The receipt code comes from the same till counter, with an `R` before the number: `f"{till.code}-R{n:06d}"`.
    - Audit action `refund.issue` or `refund.no_receipt`, with both people.
  - **Routes.**
    - `POST /api/returns` needs `require_till(TILL_SELL)`; permissions are checked inside with `authorize`.
    - `GET /api/sales/{id}/returnable` lists the lines with the quantity remaining.
    - `GET /api/returns/{id}/receipt`.

- [ ] **Step 1: Write the failing tests**
  - `test_three_single_returns_refund_exact_line_total`: a line of 3 with amount 1,000 → refunds 333, 334, 333 (cumulative shares). The tax shares sum to the line tax.
  - `test_cannot_return_more_than_sold_across_returns` and `test_concurrent_returns_same_line_never_exceed_quantity`.
  - `test_refund_uses_price_paid_not_current_price` (the price is raised after the sale).
  - `test_override_discount_refunded_at_discounted_amount`.
  - `test_no_receipt_return_needs_supervisor_cash_only_current_price`.
  - `test_refund_over_limit_needs_manager`.
  - `test_waste_disposition_writes_return_and_damage`; `test_sellable_disposition_returns_to_stock`.
  - `test_cash_refund_reduces_expected_cash`.
  - `test_refund_method_must_be_cash_or_original_tender`.
  - `test_return_receipt_code_shares_till_sequence`.
  - `test_return_receipt_document`, which removes the Task 8 xfail.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Add returns with and without receipt, refund shares and dispositions"`

---

### Task 10: Z report

**Files:**
- Create: `reports/__init__.py`, `reports/z_report.py`, `reports/routes.py`
- Test: `api/tests/test_z_report.py`

**Interfaces:**
- Consumes: the tables from Tasks 5–9 and the `store_id` and `business_day` indexes.
- Produces:
  - **`z_report(session, store_id, business_day: date, till_id: UUID | None) -> ZReport`.** `ZReport` is a pydantic model with these fields:

    | Field | Contents |
    |---|---|
    | `business_day`, `till` | `{id, code} \| null`; null means the whole store |
    | `sales` | `{count, amount_minor, tax_minor, total_minor, discount_minor, cash_rounding_minor}` |
    | `tax_bands` | `[{rate_bp, amount_minor, tax_minor}]`, net of refunds |
    | `tenders` | `[{method, sales_minor, refunds_minor, net_minor}]` |
    | `refunds` | `{count, with_receipt_minor, without_receipt_minor, total_minor}` |
    | `voids` | `{lines_count, lines_minor, baskets_count, baskets_minor}` |
    | `cash` | `{floats_minor, sales_minor, refunds_minor, paid_in_minor, paid_out_minor, pickups_minor, expected_minor}` |
    | `shifts` | `[{id, till_code, cashier, opened_at, closed_at, expected_minor, counted_minor, variance_minor}]` |
    | `variance_minor` | sum over closed shifts |
    | `open_shifts` | count |
    | `manual` | `{count, total_minor}`; store-wide only |

    - Everything is selected by `business_day`. A store report includes every till plus manual sales.
    - Voids come from voided basket lines, and from the lines of voided baskets. They have no `business_day` column, so they are selected by timestamp in the UTC range `[business_day_end(day − 1), business_day_end(day))`.
    - Aggregation is done in SQL with `GROUP BY`; no per-row Python loops over sale lines.
  - **Route.** `GET /api/reports/z?business_day=YYYY-MM-DD&till_id=` needs `reports.view`.

- [ ] **Step 1: Write the failing tests**

  `test_full_day_reconciles` builds a day on two tills through the services:
  - sales in cash, card and split;
  - one override;
  - one voided line and one voided basket;
  - one return with a receipt and one without;
  - a paid out and a pickup;
  - both shifts closed with a count.

  It then asserts:
  - the sum of `tenders.net_minor` equals `sales.total_minor − refunds.total_minor`, net of cash rounding;
  - `cash.expected_minor` equals the sum of the shift expecteds;
  - the store report equals the sum of the two till reports for every additive field;
  - the variance matches the counts.

  Also:
  - `test_sale_after_midnight_counts_in_previous_day_z`.
  - `test_open_shift_reported_without_variance`.
  - `test_z_requires_reports_view`.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Add the Z report per till and store"`

---

### Task 11: Manual sales entered after the fact

**Files:**
- Modify: `checkout/sale_service.py`, `checkout/sale_routes.py`
- Create: `docs/operations/manual-sale-procedure.md`
- Test: `api/tests/test_manual_sales.py`

**Interfaces:**
- Consumes: `store_counters` (Task 9), `rules`, `record_movement`, `clean_reference`, `current_rate_bp`.
- Produces:
  - **`create_manual_sale(ctx, body: ManualSaleBody) -> tuple[Sale, bool]`**
    - `ManualSaleBody` is `{idempotency_key, occurred_at: datetime (aware), till_id?: UUID, lines: [{product_id, quantity, unit_price_minor}], tenders: [TenderBody], note: str}`.
    - `occurred_at` must be in the past and no more than 14 days ago; otherwise `422 occurred_at_out_of_range`.
    - `note` is required, up to 500 characters; it is the paper slip reference and who wrote it.
    - The tax rate is the one in force at `occurred_at`.
    - The receipt code is `M-{n:06d}` from `store_counters`.
    - The sale has `is_manual=true`, no shift and no drawer entry. Its cash was counted on paper.
    - It writes the `SOLD` stock movements and the audit action `sale.manual`.
    - Idempotent like `complete_basket`.
  - **Route.** `POST /api/sales/manual` needs `sales.manual_entry`. It is a back-office session, not `require_till`.
  - **`manual-sale-procedure.md`.** A one-page printable procedure (§7.10), covering:
    - when to use it;
    - the paper slip columns: time, items, quantity, price, payment method, card approval code (never the card number), cashier;
    - keeping the cash separate;
    - entering the slips afterwards on the back-office screen.

    It also gives the UPS and spare-machine guidance.

- [ ] **Step 1: Write the failing tests**
  - `test_manual_sale_flagged_numbered_and_moves_stock`.
  - `test_manual_sale_uses_tax_rate_at_occurred_at`.
  - `test_manual_sale_business_day_from_occurred_at`.
  - `test_manual_sale_in_future_or_too_old_refused`.
  - `test_manual_sale_appears_in_store_z_manual_section`.
  - `test_manual_sale_requires_permission`.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Add manual sales entered after the fact and the manual-sale procedure"`

---

### Task 12: Web — back office for tills, settings and PINs

**Files:**
- Create:
  - `web/src/features/tills/TillsPage.tsx`, `CheckoutSettingsPage.tsx`, `api.ts`, and their tests.
- Modify:
  - `web/src/app/Shell.tsx`: add the `NAV_ITEMS` entries `{to:"/tills", label:"nav.tills", permission:"tills.manage"}` and `{to:"/settings/checkout", label:"nav.checkoutSettings", permission:"settings.manage"}`.
  - `web/src/app/App.tsx`.
  - `web/src/features/users/`: a "Set PIN" action.
  - The i18n en and ar files.

**Interfaces:**
- Consumes: the Task 3 and Task 4 endpoints and the generated `schema.ts` types.
- Produces:
  - **TillsPage.**
    - Lists the tills: code `dir="ltr"`, name, active, and device registered at.
    - Create, rename and activate/deactivate.
    - "Use this computer as till {code}" calls `register-device`, after a confirm dialog that explains any earlier device for that till stops working.
  - **CheckoutSettingsPage.** A form for every setting:
    - The denominations are entered as money in the store currency and sent as minor units through `parse`.
    - The tenders are an editable list.
    - The scale layouts are rows of pattern, kind and scale, with an inline preview that decodes a sample code typed in.
    - The receipt header fields.
    - The server's 422 codes are mapped to translated messages.
  - **Set PIN.** A dialog on the user row (users.manage). The PIN input has `inputMode="numeric"`, `autoComplete="off"` and `gcTime 0` on the mutation (R29 lesson).

- [ ] **Step 1: Write the failing Vitest tests**
  - `registers this browser after confirming`.
  - `denominations entered in major units are sent in minor units`: with exponent 2, "0.25" is sent as 25; with exponent 0, "250" as 250.
  - `scale layout preview decodes sample`.
  - `shows translated error for overlapping layouts`.
  - `PIN dialog never keeps the PIN after close`.
  - `nav hides tills for non-admin`.
  - The en and ar key parity test still passes.

- [ ] **Step 2: Run `npm test` and confirm they fail.** **Step 3: Implement.** **Step 4: Run `npm run typecheck && npm test` and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Web: tills admin, checkout settings and staff PINs"`

---

### Task 13: Web — till sign-in, lock and shifts

**Files:**
- Create:
  - `web/src/features/till/TillApp.tsx`, the route `/till/*`, rendered outside `Shell`.
  - `TillLogin.tsx`, `LockScreen.tsx`, `ShiftOpen.tsx`, `ShiftClose.tsx`, `CashMovementDialog.tsx`, `ApprovalDialog.tsx`, `useTillSession.ts`, `keys.ts`, `till.css`, and their tests.
- Modify: `web/src/app/App.tsx`, `web/src/api/client.ts` (see below), and the i18n files.

**Interfaces:**
- Consumes: `GET /api/till/device`, `POST /api/till/login`, `/api/auth/me`, the Task 5 endpoints, and `GET /api/settings/checkout`.
- Produces:
  - **TillApp.**
    - On mount it calls `GET /api/till/device`. On `404 not_a_till` it shows a translated "This computer is not registered as a till" screen with a link to `/`.
    - Otherwise it shows the till header (till code, cashier, local clock and a connection dot) and the routes below.
  - **Signing in and locking.**
    - `TillLogin` takes the username and the PIN, with a large numeric keypad usable by mouse, touch or keyboard.
    - `LockScreen` appears on a 401 from any till call, and after `till_idle_lock_minutes` with no key or pointer input. It keeps the username and asks only for the PIN. "Switch user" clears the username.
  - **`ApprovalDialog({permission, onApproved(approval)})`.**
    - Asks for a supervisor's username and PIN and resolves the `ApprovalIn` the caller resends.
    - It is shown automatically when a call answers `403 approval_required`.
    - On `approval_invalid` it shows a translated message and keeps the username.
    - The PIN is never kept after the dialog closes.
  - **Client change.** `api/client.ts` gains `withApproval(call: (approval?) => Promise<T>) => Promise<T>`. It runs the call, opens the dialog on `approval_required`, then retries once with the approval.
  - **Shifts.**
    - `ShiftOpen` takes the float by denomination, as a count per configured denomination, or as a single amount when none are configured.
    - `ShiftClose` is a blind count by denomination. The expected figure is not requested or shown until the close returns. The result screen shows expected, counted and variance, and has a printable shift slip.
    - `CashMovementDialog` covers paid in, paid out and pickup, with the amount and a required reason.
  - **`keys.ts`.** It exports `TILL_KEYS`:

    | Key | Action |
    |---|---|
    | F2 | search |
    | F3 | quantity |
    | F4 | void line |
    | F6 | price override |
    | F7 | suspend |
    | F8 | resume |
    | F9 | returns |
    | F10 | cash movement |
    | F11 | no-sale |
    | F12 | pay |
    | Escape | cancel dialog |

    Each key has a translated label shown on screen.

- [ ] **Step 1: Write the failing Vitest tests**
  - `shows not-a-till screen on 404`.
  - `locks after idle minutes and unlocks with PIN only`.
  - `401 shows lock screen keeping username`.
  - `withApproval retries once with supervisor approval`.
  - `approval PIN cleared after close`.
  - `close count does not show expected before submit`.
  - `open float by denominations totals correctly` (exponent 0 and exponent 2).
  - `till layout uses logical properties`: a snapshot of class names; no `left` or `right` in `till.css`, checked by a test that reads the file.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Web: till sign-in, lock screen, approvals and shifts"`

---

### Task 14: Web — the selling screen

**Files:**
- Create:
  - `web/src/features/till/SellScreen.tsx`, `ScanInput.tsx`, `BasketView.tsx`, `UnknownBarcodePrompt.tsx`, `ProductSearchDialog.tsx`, `WeightDialog.tsx`, `QuantityDialog.tsx`, `OverrideDialog.tsx`, `SuspendedList.tsx`, `useBasket.ts`, and their tests.

**Interfaces:**
- Consumes: the Task 6 endpoints, `GET /api/products?q=` (Phase 1 search), `formatMoney`, `formatQuantity` and `withApproval`.
- Produces:
  - **`ScanInput`.**
    - Always holds focus when no dialog is open.
    - Submits on Enter; scanners send Enter as their suffix.
    - Trims the input, and ignores an empty submit and a repeat of the same code within 50 ms.
    - Scans are queued and sent strictly in order, one at a time, so a burst of fast scans never reorders lines or loses one.
  - **`useBasket`.**
    - Uses TanStack Query with the key `["basket","current"]`.
    - Every mutation's response replaces the cache with the returned `BasketOut`. There is no client-side totalling: totals always come from the server.
  - **Error prompts.**
    - `unknown_barcode` opens `UnknownBarcodePrompt` with the code, and a choice of "search by name" or "call supervisor". It is not an error toast (§7.4).
    - `weight_required` opens `WeightDialog`, which takes kg with 3 decimals and sends grams.
    - `no_price` shows a translated prompt to call a supervisor.
  - **`BasketView`.**
    - Lines are large rows showing name, quantity (or kg), unit price, discount and amount.
    - Voided lines are struck through and kept visible.
    - The selected line moves with the arrow keys.
    - The total is large.
    - Money is shown with `formatMoney` for the store's currency and exponent. Numbers are `dir="ltr"`.
  - **Actions.** Override, void line, void basket, suspend and resume go through `withApproval` where they need it.
    - `SuspendedList` shows the time suspended, the item count, the total and when it expires.

- [ ] **Step 1: Write the failing Vitest tests**
  - `burst of scans is sent in order`: 5 scans within 20 ms produce 5 requests in order, each awaiting the previous.
  - `unknown barcode opens prompt not error`.
  - `weight dialog sends grams`.
  - `totals come from server response`.
  - `scan input regains focus after dialog closes`.
  - `override needing approval retries with supervisor`.
  - `resume taken basket shows translated message` (`basket_taken`).
  - `keyboard only: F2 opens search, Escape closes, F4 voids selected line`.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Web: selling screen with scanning, weights, voids, overrides, suspend and resume"`

---

### Task 15: Web — payment, receipt printing, returns and no-sale

**Files:**
- Create:
  - `web/src/features/till/PayScreen.tsx`, `Receipt.tsx`, `receipt.css`, `printDoc.ts`, `ReturnsScreen.tsx`, `NoSaleDialog.tsx`, and their tests.
- Modify: `web/package.json`: add `jsbarcode`.

**Interfaces:**
- Consumes: the Task 7, 8 and 9 endpoints, the settings `tenders`, and `withApproval`.
- Produces:
  - **`PayScreen`.**
    - Tender buttons come from the settings.
    - Cash has quick amounts: exact, plus the next round amounts based on `cash_rounding_minor` and the denominations.
    - A recorded tender needs an amount and, when `requires_reference`, a reference.
    - The screen shows the amount remaining and, once settled, the change in very large figures.
    - If the reference field is 13–19 digits passing Luhn, the screen warns locally and never sends it. The server still refuses it.
  - **Retrying a payment.**
    - When the payment screen opens, it creates one key with `crypto.randomUUID()` for this basket.
    - It reuses that key on every retry of a network failure or 5xx, and drops it only on success or when the basket changes.
    - On a network error it shows "Checking…" and retries with backoff 0.5, 1, 2 and 4 s, then offers a manual retry, still with the same key.
  - **`printDoc(doc: ReceiptDoc)`.**
    - Renders `Receipt` into a hidden print root and calls `window.print()`.
    - `receipt.css` has `@page { size: 80mm auto; margin: 0 }` and a 72 mm printable width.
    - It uses monospaced numbers and the receipt code as a Code 128 barcode (`jsbarcode` to SVG).
    - The receipt text direction follows the receipt locale.
    - After a sale it prints automatically; "Reprint last" is on the sell screen.
  - **`ReturnsScreen`.**
    - Scan or type the receipt code, then load `returnable`.
    - Pick quantities per line, up to what remains, and a disposition per line: sellable or waste.
    - Choose the method, cash or an original tender.
    - Approval is requested through `withApproval`.
    - It prints the return slip.
    - "No receipt" mode searches products and allows cash only.
  - **`NoSaleDialog`.** Takes a reason, gets approval, then prints the slip, which opens the drawer.

- [ ] **Step 1: Write the failing Vitest tests**
  - `retry after network error reuses idempotency key`.
  - `new basket gets new key`.
  - `card-number-looking reference blocked locally`.
  - `change shown in large figures after settle`.
  - `split tender remaining updates`.
  - `receipt renders tax bands and copy marker`.
  - `receipt css sets 80mm page` (reads the CSS file).
  - `returns cannot exceed remaining quantity`.
  - `no-receipt return offers cash only`.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Web: payments, receipt printing, returns and no-sale"`

---

### Task 16: Web — Z report and manual sales; till setup docs

**Files:**
- Create:
  - `web/src/features/reports/ZReportPage.tsx`, `web/src/features/manual-sales/ManualSalePage.tsx`, and their tests.
  - `docs/operations/till-setup.md`.
- Modify:
  - `Shell.tsx`: add the `NAV_ITEMS` entries `{to:"/reports/z", label:"nav.zReport", permission:"reports.view"}` and `{to:"/sales/manual", label:"nav.manualSales", permission:"sales.manual_entry"}`.
  - `App.tsx`, the i18n files, and `README.md` (links).

**Interfaces:**
- Consumes: `GET /api/reports/z`, `POST /api/sales/manual`, product search, and the settings `tenders`.
- Produces:
  - **`ZReportPage`.**
    - A business-day picker that defaults to the current business day computed from the store, plus a till select with "Whole store".
    - Every section of `ZReport` is shown. The variance is coloured, in both directions.
    - A print view on A4 and on 80 mm uses the same print helper as receipts.
  - **`ManualSalePage`.**
    - Date and time in the store's local time, with lines from product search, a quantity or kg, and a unit price prefilled from the current price and editable.
    - Tenders and a required note.
    - It sends `occurred_at` with the store offset.
    - One idempotency key per form, reused on retry.
    - After success it shows the `M-` code.
  - **`till-setup.md`.**
    - Registering a till browser.
    - Running Chrome or Edge in kiosk mode with `--kiosk --kiosk-printing` so receipts print without a dialog.
    - Setting the 80 mm printer as the default with zero margins.
    - Enabling "open cash drawer" in the printer driver.
    - Setting the scanner to send Enter after each code.
    - Setting up the scale's label layout and matching it on the checkout settings page.
    - Setting staff PINs.
    - A daily routine: open the shifts, take pickups, close with a count, print the Z report.

- [ ] **Step 1: Write the failing Vitest tests**
  - `z report shows sections and store-wide default`.
  - `manual sale sends occurred_at with store offset`.
  - `manual sale reuses key on retry`.
  - `nav items gated by permission`.

- [ ] **Step 2: Run them and confirm they fail.** **Step 3: Implement.** **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit** `git commit -m "Web: Z report and manual sales; till setup guide"`

---

### Task 17: Phase 2 acceptance run

**Files:**
- Modify: `scripts/e2e.sh`. It runs Phase 1, then Phase 2, and prints `PHASE 2 ACCEPTANCE OK` only if everything passed.
- Create:
  - `web/e2e/phase2.spec.ts`
  - `scripts/scan-latency.py`
  - `web/e2e/fixtures/scale-products.csv`: 2 weight products with PLUs and 1 each-product.

**Interfaces:**
- Consumes: everything above, plus the Phase 1 `scripts/e2e.sh` structure:
  - generated secrets passed only through env vars;
  - redacted output;
  - stopping only the processes it started.
- Produces: the Phase 2 "Done when" evidence (§12): a full day of trading run and reconciled.

**Steps:**

- [ ] **Step 1: Write `web/e2e/phase2.spec.ts`.** It uses two browser contexts as two registered tills, plus a back-office context. The test day is driven through the UI only, on a store with exponent 0, cash rounding 250, denominations and two scale layouts configured:

  1. The admin creates tills T01 and T02 and registers each context, sets the cashier and supervisor PINs, and configures the settings.
  2. Cashiers A and B sign in with their PINs and open their shifts by denomination.
  3. Till 1 sells:
     - scans an EAN-13 and a UPC-A;
     - scans a weight label and a price label;
     - scans an unknown barcode, which shows the prompt, then searches and adds the product;
     - pays with split tender (card with approval code, then cash with change);
     - the receipt is printed. `page.on("dialog")` and `window.print` are stubbed to capture the receipt DOM, which must contain the receipt code `T01-000001` and the tax band.
  4. Till 1 overrides a price, which requires a supervisor PIN, voids a line, and suspends. Till 2 resumes the same basket and completes it in cash.
  5. Till 2 returns one line of the first sale with the receipt, as sellable, and one product without a receipt, as waste, with approval.
  6. Till 1 records a paid out and a pickup with approval, and a no-sale.
  7. Both cashiers close blind. The count screens show no expected figure before submitting. Till 1 is counted exactly; till 2 is counted 250 short.
  8. The back office enters one manual sale, then opens the Z report for the store. It checks:
     - the tender totals match the sales made;
     - the variance shows −250;
     - the manual section shows 1;
     - the till sum equals the store totals.
  9. The run checks `uv run supermarket verify-ledger` and that the stock of each sold product dropped by the quantities sold, net of the return.

- [ ] **Step 2: Write `scripts/scan-latency.py`.**
  - It signs in on a registered till through the API, with the device token and PIN from the environment, against the running stack with 2,000 products.
  - It times 300 `POST /api/baskets/current/scan` calls, voiding the basket every 50.
  - It prints `p50` and `p95` and exits 1 if p95 > 150 ms (§7.4).
  - It uses only the standard library and `httpx`; `httpx` is already a test dependency, so check with `uv tree`.
- [ ] **Step 3: Extend `scripts/e2e.sh`.** Add the phase 2 steps: seed scale products, run `phase2.spec.ts` with `--trace off`, run `scan-latency.py`, run `verify-ledger`, and print the final line.
- [ ] **Step 4: Run** `bash scripts/e2e.sh`, plus the full suites: `cd api && uv run pytest -q && uv run ruff check src tests`; `cd web && npm run typecheck && npm test`; `bash scripts/check-deploy.sh`.
  - Expected: `PHASE 1 ACCEPTANCE OK`, then `PHASE 2 ACCEPTANCE OK`, then `DEPLOY CHECK OK`.
  - All unit suites pass.
- [ ] **Step 5: Commit** `git commit -m "Add the phase 2 acceptance run: a full trading day reconciled, scan latency"`
