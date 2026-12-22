# Phase 3 — Pricing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prices and promotions work the way a real supermarket runs them, and every discount is explained on the receipt. The phase adds:
- scheduled price lists
- a promotions engine
- member prices
- markdown stickers for items near expiry
- shelf labels
- loyalty points
- gift cards and store credit
- emailed receipts

**Architecture:**
- **One pure promotions engine.** `pricing/promotions.py` uses the standard library only. It has no database and no HTTP (§3, §5.4), so the Phase 6 till agent can run the same code.
  - It takes the basket lines, the active promotion rules, the moment and whether a member is attached.
  - It returns a discount per line and the list of promotions applied.
  - Services call it; nothing else computes a promotion.
- **Discounts are stored on the line.**
  - A sale line's `amount_minor` becomes the amount after promotions. Tax is computed on that amount, and returns already refund `amount_minor`.
  - The refund is therefore the price actually paid, including promotion discounts (§7.4), with no new refund maths.
  - Each discount is also stored per line and per promotion in `sale_discounts`, so the receipt and the reports can explain it.
- **Baskets are priced on every read.**
  - A basket line keeps the price fixed when it was scanned (Phase 2 rule).
  - Promotions are applied on top of that price, at the moment of the read.
  - Completing the sale prices it again at that moment. If the total moved since the cashier last saw it, the sale is refused with `409 total_changed`, and the till shows the new total.
- **Two new append-only ledgers,** on the stock-ledger pattern (§6.3, §7.11):
  - `loyalty_entries`, with a balance row per member in `loyalty_accounts`.
  - `stored_value_entries`, with a balance row per gift card or store-credit account in `stored_value_accounts`.
  - Spending a balance locks its row `FOR UPDATE` inside the sale or return transaction, so a balance can never be spent twice (§7.11).
  - The nightly ledger check also verifies both ledgers.
- **Shop-issued codes.** A markdown sticker, a member card, a gift card and a store-credit note each carry a code that this system issued or registered beforehand.
  - The till scans them in the existing scan box, after the product-barcode lookup.
  - These codes spend or identify something, so they never travel in a URL and are logged and displayed only masked.
- **New API feature folders:**
  - `pricing/` gains promotions, price lists, markdowns and shelf labels.
  - `customers/` holds customers and loyalty.
  - `stored_value/` holds gift cards and store credit.
  - `mail/` holds the receipt e-mail outbox.

**Tech Stack:**
- **API:** the Phase 1 and 2 stack. No new Python dependencies. Mail goes through the standard library's `smtplib`.
- **Web:** the Phase 2 stack. `jsbarcode` (already present) draws EAN-13 on labels and stickers and Code 128 on store-credit notes.

**Spec:** `docs/superpowers/specs/2026-12-18-supermarket-system-design.md`. Phase 3 is the §12 row "Pricing". The main sections are §5.4, §7.4 (attach customer, gift cards, store credit, emailed receipt), §7.6 and §7.11. This plan cites spec sections as §n. Phase 2's rulings are in `docs/superpowers/plans/2026-12-22-phase-2-decisions.md`.

**Owner answers (2026-12-22):**
- **Labels:** shelf labels are printed on A4 sticker sheets from an office printer. Markdown stickers are printed on a small label printer. Both are printed from the browser.
- **Members:** identified at the till by scanning a member card's barcode, or by typing their phone number.
- **Gift cards:** pre-printed plastic cards with barcodes, bought in batches. A card holds no value until a till sells and activates it.

**Not in this phase:**
- **Phase 4:** markdown stickers tied to stock batches and expiry dates. In Phase 3 a sticker records the product, the reduced price and an optional "use by" date typed by the clerk; Phase 4 adds `batch_id`.
- **Phase 5:** promotion uplift and cost reports (§7.12), per-customer targeted offers beyond members-only promotions, and load tests.
- **Phase 6:** offline tills. The engine is written to be reused there; nothing here depends on the server being reachable mid-scan except loyalty and stored-value spending, which §5.4 already lists as server-only.
- **Phase 7:** online orders.

**Open owner decisions carried from Phase 2:** first receipt copy free or always approved; cash refunds for card sales; granting `shifts.force_close`. Phase 3 does not change them.

## Global Constraints

Everything in the Phase 1 and Phase 2 plans' Global Constraints still applies:
- Python 3.14, PostgreSQL 18 and Node.js 26.
- Money in integer minor units (`_minor`) with an exponent of 0, 2 or 3, capped at `MAX_AMOUNT_MINOR = 2**53 − 1`.
- UUIDv7 ids.
- An injected `Clock`.
- Pure rules modules.
- `require(...)` / `require_till(...)` on every endpoint.
- Audit in the same transaction.
- The `sm_app` / `sm_owner` roles; migrations grant through `migrations.helpers.grant_app(table, privileges)` and use frozen literals.
- `/api` routes and the error envelope `{"error": {"code", "message", "details"}}`.
- No card data (§2): free text is refused with `card_number` through `checkout.free_text.refuse_card_text`.
- Every money rounding goes through `checkout.rules.divide_round` with the store's `tax_rounding` mode.
- Every new endpoint declares a pydantic `response_model`. The web uses `web/src/api/schema.ts` (`npm run gen:api`).
- i18next (en and ar) with logical CSS; user text `dir="auto"`; codes, SKUs and barcodes `dir="ltr"`.
- Print rules are scoped under `body.printing-*` and every `@page` is named.
- Idempotency keys for every money-moving POST; the web keeps key slots outside components and keeps a slot whose outcome is unknown across sign-out (`clearSessionKeys` with `keepUnknown`).
- The commit trailer:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01Fx4Chj3NPAfBjzMxpdzAiv
  ```

Phase 3 adds:
- **Lock order (extends Phase 2 ruling L1).** Take locks in this order:
  1. `authorize()`, in its own session
  2. the shift `FOR UPDATE`
  3. baskets, in sorted id order
  4. `till_counters`
  5. `markdown_labels`, in sorted id order
  6. the member's `loyalty_accounts` row
  7. `stored_value_accounts`, in sorted id order
  8. stock, in sorted product order

  Returns take the sale lock first, then the same order from step 6.
- **Promotion rules (§7.6), exactly:**
  - A promotion is active at moment `t` when `starts_at <= t < ends_at`, it is not cancelled, and its store set holds the store.
  - Order: `priority` descending, then `id` ascending.
  - Non-stackable item promotions run first in that order. Each unit of a line is consumed by at most one of them. Ruling: this covers simple percent, amount and fixed-price promotions too, not only multi-buys.
  - Stackable promotions run next, in the same order, on the already-discounted amount. Only `percent_off` may be stackable.
  - Last comes the first basket-threshold promotion, in order, whose `min_spend_minor` the basket meets. At most one applies.
  - Members-only promotions apply only when a member is attached.
  - Lines with `price_source` other than `price` (`label`, `override`, `markdown`) take no item or stackable promotion. They do count toward a basket threshold and share its discount.
  - The same lines, rules and moment always give the identical result.
- **Allocation.** Any discount shared by several lines (a bundle, a basket threshold) is split with `pricing.promotions.allocate(total, weights)`, cumulative `divide_round`. The shares always sum exactly to the total. A line's discount never exceeds its amount.
- **Shop-issued codes.** These are markdown sticker, member card, gift card and store-credit codes.
  - They are refused at registration if they collide with a product barcode or with another code kind. `pricing.codes.code_in_use(session, code) -> str | None` returns the kind already holding it.
  - They never appear in a URL path or query; lookups are POST bodies.
  - In audit rows, receipts after the sale, e-mails and API lists they appear masked as `•••• last4` (`stored_value.mask_code`).
  - Till scan order: product barcode → markdown sticker → member card → gift card or store-credit note → scale label → `404 unknown_barcode`.
- **Stored value is not a sale of goods (§7.4).**
  - A gift-card load is not a sale line. It has no tax, no stock and no promotion, and earns no points.
  - It is paid by cash or recorded tenders only.
  - The outstanding balance is reported as money owed to customers, never as sales.
- **Personal data (§7.11).**
  - A customer holds only: name, phone, e-mail, member card code, consent flags.
  - Deletion anonymises the row; past sales keep `customer_id`.
  - Till lookups return at most 5 matches, by exact phone or card code only, showing a name and the last 4 phone digits.
- **Database privileges.**
  - `sm_app` gets `SELECT, INSERT` only on `sale_discounts`, `loyalty_entries`, `stored_value_entries`, `sale_card_loads`.
  - Balance rows (`loyalty_accounts`, `stored_value_accounts`) get `SELECT, INSERT, UPDATE` on named columns only.

## Review Focus

These are the inputs most likely to hurt a real shop that the spec implies but doesn't spell out. Each one has a test in the task named.

1. **Two tills spend the same gift card at the same moment.** The balance is 30.00, and each till tenders 20.00. Exactly one sale completes; the other is refused `409 stored_value_insufficient` and writes nothing. The balance ends at 10.00 and the ledger sums to it. → Task 9 `test_concurrent_redemptions_never_overspend`.
2. **A "3 for 5.00" bundle and a "spend 20 get 2 off" threshold in the same basket, then the items come back one at a time.** Each refund is the line's allocated share. The refunds sum exactly to what was paid, and no single return is refunded more than its line's net amount. → Task 3 `test_single_returns_after_multibuy_and_threshold_sum_to_net_paid`.
3. **A promotion ends at 18:00. The basket is scanned at 17:58 and paid at 18:01.** The sale is priced at 18:01. The till, still showing the 17:58 total, is answered `409 total_changed` with the new basket, never charged silently. → Task 3 `test_promotion_ended_before_payment_gives_total_changed`.
4. **The same markdown sticker is scanned twice,** on one till or on two at once (a photocopy or a re-used sticker). It sells once. The second scan is refused `409 markdown_used` or `409 markdown_in_basket`, and the losing sale is refused at completion. → Task 5 `test_sticker_sells_once_across_two_tills`.
5. **A member asks to be deleted.**
   - Their name, phone, e-mail and card code are gone.
   - Their past sales and the Z report are unchanged.
   - Pending receipt e-mails are purged.
   - Their points balance is expired with a ledger entry, so the liability report stays right.
   → Task 7 `test_delete_anonymises_but_keeps_sales` and Task 11 `test_delete_purges_pending_emails`.

---

## File Structure

```
api/src/supermarket/
  pricing/
    promotions.py         pure engine: PromoRule, PromoLine, price_basket, allocate, describe
    promotion_models.py   Promotion, PromotionTarget, PromotionStore
    promotion_service.py  create/update/end/cancel, active_rules, preview
    promotion_routes.py   /api/promotions...
    price_lists.py        scheduled price import (CSV) and upcoming changes
    price_list_routes.py  /api/price-lists..., /api/prices/upcoming
    codes.py              code_in_use across products, stickers, member cards, stored value
    markdown_models.py    Markdown, MarkdownLabel
    markdown_service.py   create stickers, find for scan, mark sold
    markdown_routes.py    /api/markdowns...
    shelf_labels.py       label content, out-of-date check, printed records
    shelf_label_routes.py /api/shelf-labels...
  checkout/
    basket_pricing.py     adapter: basket lines + rules -> PricedBasket (net lines, totals, applied)
  customers/
    models.py  service.py  routes.py  till_routes.py
    loyalty.py            accounts, ledger, earn/redeem/reverse, expiry
    loyalty_rules.py      pure: points_earned, points_for_amount, points_share
  stored_value/
    models.py  service.py  routes.py  till_routes.py  reports.py
  mail/
    models.py  outbox.py  render.py  sender.py
  migrations/versions/0017_promotions.py … 0026_email_outbox.py
web/src/features/
  promotions/           back office: list, editor, preview
  price-lists/          back office: scheduled price import, upcoming changes
  labels/               back office: markdown stickers, shelf labels (print)
  customers/            back office: customers, history, export/delete
  stored-value/         back office: gift card batches, card lookup, liability report
  till/                 member attach, enrol, gift card load, new tenders, promotion display
docs/operations/pricing-and-loyalty.md
```

---

### Task 1: The promotions engine (pure)

**Files:**
- Create: `api/src/supermarket/pricing/promotions.py`
- Test: `api/tests/test_promotions_engine.py`

**Interfaces:**
- Consumes: `checkout.rules.divide_round`, `Rounding`, `line_amount`.
- Produces (all frozen dataclasses, standard library only):
  - `Kind = Literal["percent_off", "amount_off", "fixed_price", "x_for_price", "buy_x_get_y", "basket_threshold"]`.
  - `PromoRule(id: UUID, kind: Kind, priority: int, stackable: bool, members_only: bool, starts_at: datetime, ends_at: datetime, x: int | None, y: int | None, percent_bp: int | None, amount_minor: int | None, price_minor: int | None, min_spend_minor: int | None, product_ids: frozenset[UUID], category_ids: frozenset[UUID], name: Mapping[str, str])`.
  - `PromoLine(line_id: UUID, position: int, product_id: UUID, category_ids: frozenset[UUID], unit_type: Literal["each", "weight"], quantity: int, unit_price_minor: int, amount_minor: int, eligible: bool)`.
    - `category_ids` holds the product's category and all its ancestors.
    - `eligible` means `price_source == "price"`.
  - `Application(promotion_id: UUID, discount_minor: int)`.
  - `LinePricing(line_id: UUID, discount_minor: int, net_minor: int, applications: tuple[Application, ...])`.
  - `Applied(promotion_id: UUID, kind: Kind, name: Mapping[str, str], saving_minor: int, line_ids: tuple[UUID, ...])`.
  - `PricingResult(lines: tuple[LinePricing, ...], applied: tuple[Applied, ...], discount_minor: int)`.
    - `lines` is in input order.
    - `applied` is in application order.
  - `price_basket(lines: Sequence[PromoLine], rules: Sequence[PromoRule], *, at: datetime, is_member: bool, mode: Rounding) -> PricingResult`.
  - `allocate(total: int, weights: Sequence[int], mode: Rounding) -> list[int]`.
    - Cumulative `divide_round(total × cumulative_weight, Σweights)`; the shares sum to `total`.
    - If every weight is 0, the whole total goes to the first item.
  - `targets(rule: PromoRule, line: PromoLine) -> bool`: the product is listed, or one of the line's `category_ids` is.
  - `validate_rule(rule: PromoRule) -> None`. It raises `ValueError(code)` with exactly these codes:
    - `percent_invalid`: `percent_bp` outside 1–10000.
    - `x_invalid`: `x_for_price` needs `x >= 2`; `buy_x_get_y` needs `x >= 1` and `y >= 1`.
    - `value_missing`: the kind's value field is absent.
    - `targets_required`: an item promotion has no targets.
    - `targets_forbidden`: `basket_threshold` with targets.
    - `stackable_kind`: a stackable promotion that is not `percent_off`.
    - `period_invalid`: `ends_at <= starts_at`.
    - `amount_invalid`: an amount outside 1–`MAX_AMOUNT_MINOR`.

Kind semantics. "Available units" means units not consumed by an earlier non-stackable promotion.
- **`percent_off`:**
  - Every available target unit gets `percent_bp` off.
  - Per line: `divide_round(k × unit_price × bp, 10000)` for `each`, or `divide_round(amount × bp, 10000)` for a whole `weight` line.
- **`amount_off`:** `each` lines only; `min(amount_minor, unit_price)` off each available unit.
- **`fixed_price`:**
  - The unit (or per-kg) price becomes `price_minor` when that is lower.
  - `each`: `k × (unit_price − price)`. `weight`: `amount − line_amount(grams, price)`.
- **`x_for_price`:** `each` only.
  - Sort the available target units by unit price descending, then line position.
  - Take full bundles of `x`. Each bundle's discount is `max(0, Σprices − price_minor)`, allocated over its units by price.
  - Units left over stay available.
  - With several products in the targets, this is mix-and-match.
- **`buy_x_get_y`:** `each` only.
  - Use the same sort and take bundles of `x + y`.
  - The last `y` units of each bundle, the cheapest, get `percent_bp` off. 10000 means free.
- **`basket_threshold`:**
  - The subtotal is Σ net of all lines.
  - The discount is `min(amount_minor, subtotal)` or `divide_round(subtotal × bp, 10000)`.
  - It is allocated over all lines by net amount.
- **A `weight` line** is one unit. Only `percent_off` and `fixed_price` apply to it.

- [ ] **Step 1: Write the failing tests** (2-decimal currency, `HALF_UP`, `at = 2026-12-22T12:00Z` unless stated):
  - `test_allocate_sums_exactly`: `allocate(100, [1, 1, 1]) == [33, 34, 33]`. A random property loop of 500 cases checks that the sum is always the total.
  - `test_percent_off_line`: 3 × 1.99 at 10% → discount 60, net 537.
  - `test_amount_off_capped_at_unit_price`: 2 × 0.50 with 1.00 off → discount 100.
  - `test_fixed_price_weight_line`: 1,255 g at 12.99/kg, fixed 9.99/kg → net `line_amount(1255, 999) = 1254`, discount 376.
  - `test_three_for_five`: 4 × 1.99, "3 for 5.00" → one bundle, discount 97, the fourth unit at full price.
  - `test_mix_and_match_uses_highest_priced_units_first`: group A 2.50 × 2 and B 1.00 × 2, "any 3 for 5.00". The bundle is A, A, B, so the discount is 100. The remaining B is full price.
  - `test_buy_two_get_one_free_cheapest_free`.
  - `test_buy_one_get_one_half_price`: `percent_bp=5000`.
  - `test_higher_priority_consumes_units_first`: "3 for 5.00" at priority 10 and "10% off" at priority 5 on the same product, 4 units. The bundle takes 3 units and 10% applies to the 4th only.
  - `test_stackable_applies_on_discounted_price`: "3 for 5.00" then a stackable 5% → the 5% is on 500 (+ the 4th unit).
  - `test_only_first_qualifying_threshold_applies`: thresholds at 50/5 off (priority 10) and 20/2 off (priority 5). A 60.00 basket gets 5 off only; a 30.00 basket gets 2 off.
  - `test_threshold_on_total_after_item_discounts`.
  - `test_members_only_ignored_without_member`.
  - `test_label_override_markdown_lines_get_threshold_only`.
  - `test_inactive_outside_period`: at `ends_at` exactly → not applied.
  - `test_ties_break_by_id`.
  - `test_line_discount_never_exceeds_amount`: 100% stackable after a fixed price → net 0, never negative.
  - `test_same_input_same_result`: the result is identical with rules and lines shuffled.
  - `test_validate_rule_codes`: one case per code above.

- [ ] **Step 2: Run** `cd api && uv run pytest tests/test_promotions_engine.py -q` → FAIL (module missing).
- [ ] **Step 3: Implement** `promotions.py`. No imports outside the standard library and `checkout.rules`.
- [ ] **Step 4: Run** the tests → PASS; `uv run ruff check src tests` clean.
- [ ] **Step 5: Commit** `git commit -m "Add the pure promotions engine"`

---

### Task 2: Promotions storage and back-office API

**Files:**
- Create: `pricing/promotion_models.py`, `pricing/promotion_service.py`, `pricing/promotion_routes.py`, `api/migrations/versions/0017_promotions.py`
- Modify: `auth/permissions.py` (`PROMOTIONS_MANAGE = "promotions.manage"`, granted to manager; admin has all), `app.py` (router)
- Test: `api/tests/test_promotions_api.py`

**Interfaces:**
- Consumes: `promotions.PromoRule`, `validate_rule`, `price_basket`; `pricing.service.current_prices`; `catalogue.models.Category`.
- Produces:
  - **`promotions` table:**
    - Columns:
      - `id`
      - `name jsonb` (`{locale: text}`, 1–60 chars each, at least the store's default locale)
      - `kind`
      - `priority int` (0–1000)
      - `stackable bool`
      - `members_only bool`
      - `starts_at`, `ends_at`
      - `x`, `y`
      - `percent_bp`, `amount_minor bigint`, `price_minor bigint`, `min_spend_minor bigint`
      - `created_by`, `created_at`
      - `updated_at`
      - `cancelled_at`, `cancelled_by`
      - `ended_early_at`
    - CHECKs: `ends_at > starts_at` and `kind in (...)`.
    - Index `(starts_at, ends_at)`.
  - **`promotion_targets`:** `(promotion_id, product_id NULL, category_id NULL)`, CHECK that exactly one is set, unique per promotion.
  - **`promotion_stores`:** `(promotion_id, store_id)` PK.
  - **Grants:** `sm_app` gets `SELECT, INSERT, UPDATE` on `promotions` and `SELECT, INSERT, DELETE` on targets.
  - **Service:**
    - `create_promotion(ctx, body: PromotionIn) -> Promotion`.
      - Validates through `validate_rule`; a `ValueError(code)` becomes `422` with that code.
      - Unknown products or categories → `422 target_unknown`.
      - The store set is `[ctx.store_id]`.
      - Audit `promotion.create`.
    - `update_promotion(ctx, id, body) -> Promotion`.
      - Only while `starts_at > now` and not cancelled. Otherwise `409 promotion_started` or `409 promotion_cancelled`.
      - Audit `promotion.update` with before and after.
    - `end_promotion(ctx, id) -> Promotion`.
      - Only while active: sets `ends_at = now`, `ended_early_at = now`.
      - `409 promotion_not_active` otherwise.
      - Audit `promotion.end`.
    - `cancel_promotion(ctx, id) -> Promotion`.
      - Only before start. Audit `promotion.cancel`.
    - `active_rules(session, store_id, at) -> list[PromoRule]`.
      - Returns the rules active at `at`, plus those starting within the next 24 h, so a basket priced near a start uses one query.
      - The engine filters by moment itself.
      - At most 2 queries: promotions with targets, then the category tree.
    - `category_ancestors(session, category_ids) -> dict[UUID, frozenset[UUID]]`.
      - Loads the whole category tree in one query.
    - `preview(ctx, body: PreviewIn) -> PreviewOut`.
      - `PreviewIn {lines: [{product_id, quantity}], at?, is_member}` prices the lines at current prices.
      - It returns the engine result with names, net amounts and totals. Nothing is written.
  - **Routes:**
    - Reads need `catalogue.view`; writes need `promotions.manage`.
    - `GET /api/promotions?status=upcoming|active|ended|cancelled&cursor`
    - `GET /api/promotions/{id}`
    - `POST /api/promotions`
    - `PUT /api/promotions/{id}`
    - `POST /api/promotions/{id}/end`
    - `POST /api/promotions/{id}/cancel`
    - `POST /api/promotions/preview`
  - **`PromotionOut`:** all columns plus `status` (computed at now), `targets [{product_id, sku, name} | {category_id, name}]` and `summary {kind, x, y, percent_bp, amount_minor, price_minor, min_spend_minor}` for the web's description text.

- [ ] **Step 1: Write the failing tests:**
  - `test_create_and_list_by_status`.
  - `test_validation_codes_map_to_422`: one case per `validate_rule` code.
  - `test_update_refused_after_start`: 409 `promotion_started`.
  - `test_end_early_sets_end_now_and_audits`.
  - `test_cancel_only_before_start`.
  - `test_active_rules_includes_category_descendants`: a promotion on Dairy reaches a product in Dairy › Milk.
  - `test_preview_matches_engine`: "3 for 5.00", 4 units → total 699 at 1.99.
  - `test_cashier_cannot_create`: 403.
  - `test_name_with_card_number_refused`: 422 `card_number`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS (also the full suite: `uv run pytest -q`).
- [ ] **Step 5: Commit** `git commit -m "Add promotions storage, admin API and preview"`

---

### Task 3: Promotions in baskets, sales, receipts, returns and the Z report

**Files:**
- Create: `checkout/basket_pricing.py`, `api/migrations/versions/0018_sale_discounts.py`
- Modify:
  - `checkout/basket_service.py`, `basket_routes.py` (responses use `PricedBasket`)
  - `checkout/sale_service.py` (pricing at completion, `expected_total_minor`, `sale_discounts`)
  - `checkout/sale_models.py`
  - `fiscal/document.py`, `fiscal/plain.py` (promotions on the receipt)
  - `reports/z_report.py` (`promotions` section)
  - `scripts/scan-latency.py` (seed 200 active promotions)
- Test: `api/tests/test_basket_promotions.py`, `api/tests/test_sale_promotions.py`

**Interfaces:**
- Consumes: Task 1 and Task 2 (`active_rules`, `category_ancestors`, `price_basket`).
- Produces:
  - **`basket_pricing.py`:**
    - `PricedLine(line: BasketLine, discount_minor: int, net_minor: int, applications: tuple[Application, ...])`.
    - `PricedBasket(lines: list[PricedLine], applied: list[Applied], totals: rules.Totals, discount_minor: int)`.
      - `totals` is computed with `rules.basket_totals` on the net amounts.
    - `price_lines(ctx, lines: list[BasketLine], *, at: datetime, is_member: bool) -> PricedBasket`.
      - Only live lines are priced.
      - `eligible = price_source == "price"`.
  - **`BasketOut`:**
    - `totals` now reflects the net amounts.
    - `LineOut` gains `promotion_discount_minor`, `net_minor` and `applications [{promotion_id, discount_minor}]`.
    - `BasketOut` gains `promotions [{promotion_id, name, kind, saving_minor, line_ids}]` and `discount_minor`.
    - The existing `discount_minor` per line keeps its Phase 2 meaning: original − amount, i.e. the override or label difference.
  - **`sale_discounts` table:** `id, sale_id, sale_line_id NULL, promotion_id, name jsonb, kind, discount_minor bigint > 0`.
    - One row per line per promotion; a threshold also gets a row per line.
    - Grants `SELECT, INSERT`.
  - **Completion:**
    - `POST /api/baskets/current/complete` body gains `expected_total_minor: int` (required).
    - The basket is priced at `now` inside the locks.
    - If `totals.total_minor != expected_total_minor` → `409 total_changed` with `details {"total_minor"}`, and nothing is written.
    - `SaleLine.amount_minor = net`.
    - `SaleLine.discount_minor` = original amount − net, i.e. the override, label and promotion discount together.
    - `Sale.discount_minor = Σ` of the line discounts.
    - The `sale.complete` audit gains `promotions: [{promotion_id, saving_minor}]`.
  - **Receipt:**
    - `ReceiptLine` gains `promotions: [{name: str, discount_minor}]`, localised.
    - `ReceiptDoc` gains `promotions: [{name, saving_minor}]` and `savings_minor`.
    - The receipt prints, under each line, the promotion name and `−saving`. Under the total it prints "You saved X".
  - **Z report:** `promotions: [{promotion_id, name, count_sales, discount_minor}]` from `sale_discounts`, for the business day and till filter. `SalesSection.discount_minor` already includes these discounts.
  - **Returns:** no code change. Tests prove that returns refund the net amounts.

- [ ] **Step 1: Write the failing tests:**
  - `test_basket_shows_multibuy_saving_and_net_totals`.
  - `test_basket_reprices_when_promotion_starts`: the clock moves past `starts_at`, GET → discounted.
  - `test_members_only_needs_member`: no member yet (Task 7 adds members), so the promotion does not apply. The member-attached case is added in Task 7.
  - `test_override_line_takes_no_item_promotion`.
  - `test_completion_stores_net_amounts_and_discount_rows`: tax computed on net; Σ `sale_discounts` = `sale.discount_minor` − override discounts.
  - `test_promotion_ended_before_payment_gives_total_changed` (Review Focus 3): the promotion ends at 18:00, scanned 17:58, completed 18:01 with the old total → 409 `total_changed`. Retrying with the new total → 201, no discount rows.
  - `test_single_returns_after_multibuy_and_threshold_sum_to_net_paid` (Review Focus 2): "3 for 5.00" + "spend 20 get 2 off" on 3 × 1.99 + 8 × 2.00. Return each unit separately; Σ refunds = Σ net; each ≤ its line net.
  - `test_receipt_lists_promotions_and_savings`.
  - `test_z_report_promotions_section`.
  - `test_replay_with_same_key_ignores_expected_total`: a stored sale is replayed even if the promotion has since ended.
  - `scripts/scan-latency.py` seeds 200 active promotions (half on categories). Its p95 limit stays 150 ms.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** the full suite → PASS. Existing Phase 2 tests that complete baskets now send `expected_total_minor`; update the shared helper `complete()` in `tests/test_sales.py` to read it from the basket first.
- [ ] **Step 5: Commit** `git commit -m "Price baskets and sales with promotions and explain them on receipts"`

---

### Task 4: Scheduled price lists

**Files:**
- Create: `pricing/price_lists.py`, `pricing/price_list_routes.py`, `api/migrations/versions/0019_price_batches.py`
- Modify: `app.py`
- Test: `api/tests/test_price_lists.py`

**Interfaces:**
- Consumes: `pricing.service.schedule_price`, `cancel_price`, `current_prices`; `core.money.parse_amount`; the Phase 1 CSV helpers in `catalogue/csv_io.py` (encoding detection, row limits, upload size limit).
- Produces:
  - **CSV:**
    - Header: `sku,price,effective_from,effective_to`.
    - `effective_from` is required; `effective_to` is optional.
    - Both are ISO 8601 local date-times (`2027-01-05T06:00`), read in the store's timezone, or dates (`2027-01-05` = the business-day cut-off of that date).
    - At most 20,000 rows.
  - **`check_price_list(ctx, data: bytes) -> PriceListCheck {rows, errors: [{line, column, code, message}], changes: [{product_id, sku, current_minor, new_minor, effective_from, effective_to}]}`.**
    - It validates every row and writes nothing.
    - Error codes: `unknown_sku`, `invalid_price`, `invalid_date`, `effective_in_past`, `invalid_period`, `duplicate_sku_period` (the same SKU and `effective_from` twice in one file).
  - **`apply_price_list(ctx, data: bytes, *, expected_rows: int) -> PriceListResult {scheduled: int, batch_id: UUID}`.**
    - All or nothing, in one transaction. It re-runs the check, and any error → `422 price_list_invalid` with the errors.
    - Each row goes through `schedule_price`.
    - One audit `price_list.apply` with `{batch_id, rows, filename}`; per-row audits keep the Phase 1 `price.scheduled` action with `batch_id` in `after`.
    - `expected_rows` mismatch → `409 price_list_changed`.
  - **`upcoming_prices(ctx, *, from_: datetime, to: datetime, cursor) -> page of {price_id, product_id, sku, name, current_minor, new_minor, effective_from, effective_to, created_by_username}`,** ordered by `effective_from`.
  - **`cancel_batch(ctx, batch_id) -> int`.**
    - Cancels the batch's prices that have not started yet; any that already started are kept.
    - It returns the count. Audit `price_list.cancel`.
  - **Routes** (`prices.edit`; the GET needs `catalogue.view`):
    - `POST /api/price-lists/check` (multipart)
    - `POST /api/price-lists/apply` (multipart + `expected_rows`)
    - `POST /api/price-lists/{batch_id}/cancel`
    - `GET /api/prices/upcoming?from&to&cursor`
  - **`prices` table:** gains `batch_id uuid NULL` and an index on it, in `0019_price_batches.py`.

- [ ] **Step 1: Write the failing tests:**
  - `test_check_reports_every_error_with_line_numbers`.
  - `test_apply_schedules_all_or_nothing`.
  - `test_date_only_means_business_day_cutoff` (store cut-off 04:00).
  - `test_dst_local_time_converted_correctly` (store timezone Europe/London, 2027-03-28T01:30 → refused `invalid_date`: that time does not exist).
  - `test_upcoming_lists_in_order`.
  - `test_cancel_batch_keeps_started_rows`.
  - `test_needs_prices_edit`.
  - `test_formula_injection_not_echoed`: a SKU cell `=HYPERLINK(...)` → `unknown_sku`, and the message escapes it the Phase 1 way.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `git commit -m "Add scheduled price list import and upcoming price changes"`

---

### Task 5: Markdown stickers

**Files:**
- Create: `pricing/codes.py`, `pricing/markdown_models.py`, `pricing/markdown_service.py`, `pricing/markdown_routes.py`, `api/migrations/versions/0020_markdowns.py`
- Modify:
  - `checkout/basket_service.py`: `_find_scanned` order, `price_source="markdown"`, the line column `markdown_label_id`.
  - `checkout/sale_service.py`: locks the sticker and marks it sold.
  - `checkout/settings_models.py` and `checkout/settings_service.py`: `markdown_prefix`, `markdown_max_bp` and `markdown_label_size`.
  - `catalogue/service.py`: `add_barcode` refuses a code that `code_in_use` reports.
  - `auth/permissions.py`: `MARKDOWNS_CREATE = "markdowns.create"`, granted to stock_clerk, supervisor and manager.
- Test: `api/tests/test_markdowns.py`

**Interfaces:**
- Consumes: `normalise_barcode`, `gtin_check_digit`, `pricing.service.current_prices`, `line_amount`.
- Produces:
  - **`codes.code_in_use(session, code: str) -> Literal["product", "markdown", "member_card", "stored_value"] | None`.**
    - It checks the code exactly and in its GTIN-normalised form.
    - Tasks 7 and 9 extend it to member cards and stored value.
  - **`markdowns` table:**
    - Columns:
      - `id`, `store_id`, `product_id`
      - `unit_type`
      - `quantity_grams int NULL` (for weight)
      - `original_minor bigint`: the shelf amount for that quantity at creation
      - `price_minor bigint`
      - `use_by date NULL`
      - `reason text`
      - `label_count int` (1–200)
      - `created_by`, `created_at`
      - `cancelled_at`, `cancelled_by`
  - **`markdown_labels` table:** `id, markdown_id, code char(13) unique, sold_sale_id NULL, sold_at NULL, voided_at NULL`.
    - The code is `markdown_prefix` (2 digits) + 10-digit serial from sequence `markdown_label_serial` + the GTIN check digit.
    - Grants: `SELECT, INSERT` and `UPDATE (sold_sale_id, sold_at, voided_at)`.
  - **Settings:**
    - `markdown_prefix char(2)`, default `'29'`.
      - It must be 20–29 and must not equal any `scale_layouts` prefix: `422 markdown_prefix_clash`, checked both ways.
    - `markdown_max_bp int`, default 9000. A larger reduction needs `prices.edit`; without it the answer is `403 markdown_over_limit`.
    - `markdown_label_size`: one of `58x40`, `50x30`, `40x30`; default `58x40`.
  - **Service:**
    - `create_markdown(ctx, body: MarkdownIn{product_id, price, quantity_grams?, use_by?, reason, label_count}) -> Markdown`.
      - `price` is parsed with the store exponent.
      - It needs a current price: `409 no_price`.
      - It must be lower than the original: `422 markdown_not_lower`.
      - A weight product needs `quantity_grams` 1–100,000: `422 weight_required`.
      - `reason` is 1–200 characters and card-guarded.
      - Audit `markdown.create`.
    - `cancel_markdown(ctx, id) -> int`.
      - Voids the unsold stickers and returns their count.
      - Audit `markdown.cancel`.
    - `find_label(session, code) -> MarkdownLabel | None`.
    - `list_markdowns(ctx, cursor)`.
    - `labels_for_print(ctx, markdown_id) -> [{code, name, original_minor, price_minor, use_by, quantity_grams}]`.
      - Only unsold, unvoided stickers. Audit `markdown.print`.
  - **Scanning a sticker:**
    - The line takes `price_source="markdown"` and `markdown_label_id`.
    - `each`: quantity 1. `weight`: `quantity_grams`, with `amount_minor = price_minor` and `unit_price_minor` = the derived per-kg price.
    - `original_price_minor` = the shelf price at creation.
    - Refusals:
      - `409 markdown_used`: already sold.
      - `409 markdown_void`: voided or cancelled.
      - `409 markdown_in_basket`: on a live line of any open or suspended basket.
      - `409 markdown_other_store`.
    - `set_quantity` on a markdown line → `409 label_priced`.
  - **Completion:** lock the basket's stickers `FOR UPDATE` in sorted id order (step 5 of the lock order). Any already sold → `409 markdown_used`, and nothing is written. Set `sold_sale_id` and `sold_at`.
  - **Routes** (`markdowns.create`):
    - `POST /api/markdowns`
    - `GET /api/markdowns?cursor`
    - `POST /api/markdowns/{id}/labels` (returns the print data)
    - `POST /api/markdowns/{id}/cancel`

- [ ] **Step 1: Write the failing tests:**
  - `test_create_generates_valid_ean13_codes_with_prefix`.
  - `test_reduction_over_limit_needs_prices_edit`.
  - `test_scan_sticker_sells_at_reduced_price_without_promotions`: an active 10% promotion on the product does not apply to the sticker line.
  - `test_weight_sticker_line`.
  - `test_sticker_sells_once_across_two_tills` (Review Focus 4): two tills, two connections, a barrier, the same sticker on both baskets via a forced insert → exactly one sale; the other 409 `markdown_used`.
  - `test_second_scan_while_in_basket_refused`.
  - `test_prefix_clash_with_scale_layout_refused_both_ways`.
  - `test_product_barcode_cannot_take_a_sticker_code`.
  - `test_cancel_voids_unsold_only`.
  - `test_return_of_sticker_item_refunds_reduced_price`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `git commit -m "Add markdown stickers that sell once at a reduced price"`

---

### Task 6: Shelf labels

**Files:**
- Create: `pricing/shelf_labels.py`, `pricing/shelf_label_routes.py`, `api/migrations/versions/0021_shelf_label_prints.py`
- Modify: `checkout/settings_*`: `shelf_label_sheet`, one of `a4_3x8` (70×37 mm), `a4_3x7` (70×42.4 mm), `a4_2x7` (99.1×38.1 mm) or `a4_4x10` (48.5×25.4 mm); default `a4_3x8`.
- Test: `api/tests/test_shelf_labels.py`

**Interfaces:**
- Consumes: `current_prices`, `active_rules`, `promotions.targets`, `barcodes_for_display`.
- Produces:
  - **`LabelContent`:**
    - Fields:
      - `product_id`, `sku`, `name`
      - `unit_type`
      - `price_minor`
      - `unit_price_text_kind`: `per_kg` | `each`
      - `barcode` (the first display barcode, or null)
      - `promotion {summary, ends_at} | null`: the highest-ordered non-member item promotion active at `at` that targets the product
      - `member_price_minor | null`: the lowest members-only `fixed_price` active at `at`
      - `content_hash`
    - `content_hash` is the SHA-256 of the canonical JSON of the fields except the hash itself.
  - **`label_content(session, store_id, product_ids, at) -> list[LabelContent]`.** Batch: one prices query, one rules query.
  - **`out_of_date(ctx, *, at, category_id=None, cursor) -> page of LabelContent`.**
    - It lists products with a current price whose `content_hash` differs from the last printed hash for the store, or that were never printed.
    - Ordered by category, then SKU.
  - **`shelf_label_prints` table:** `store_id, product_id, content_hash, printed_at, printed_by`, PK `(store_id, product_id)`; upserted.
  - **`record_printed(ctx, items: [{product_id, content_hash}]) -> int`.**
    - Records what was printed. Audit `shelf_labels.printed` with a count.
  - **Routes** (`catalogue.view` for reads, `catalogue.edit` to record):
    - `POST /api/shelf-labels/content {product_ids, at?}` (≤ 500 ids)
    - `GET /api/shelf-labels/out-of-date?at&category_id&cursor`
    - `POST /api/shelf-labels/printed`
  - The default `at` is the next business-day start, so labels printed in the evening show the morning's prices.

- [ ] **Step 1: Write the failing tests:**
  - `test_content_shows_price_promotion_and_member_price`.
  - `test_scheduled_price_tomorrow_makes_label_out_of_date_for_tomorrow`.
  - `test_printed_label_drops_out_until_content_changes`.
  - `test_promotion_end_changes_hash`.
  - `test_weight_product_label_is_per_kg`.
  - `test_record_needs_catalogue_edit`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `git commit -m "Add shelf label content and out-of-date tracking"`

---

### Task 7: Customers and attaching a member at the till

**Files:**
- Create: `customers/models.py`, `customers/service.py`, `customers/routes.py`, `customers/till_routes.py`, `api/migrations/versions/0022_customers.py`
- Modify:
  - `checkout/basket_models.py` and `checkout/sale_models.py`: `customer_id NULL` on both.
  - `checkout/basket_service.py`: scanning a member card attaches; `is_member` is passed to pricing.
  - `checkout/sale_service.py`
  - `pricing/codes.py`: adds `member_card`.
  - `auth/permissions.py`:
    - `CUSTOMERS_VIEW = "customers.view"`: supervisor and manager.
    - `CUSTOMERS_MANAGE = "customers.manage"`: manager.
    - `CUSTOMERS_ENROL = "customers.enrol"`: cashier and up; added to `TILL_SESSION_PERMISSIONS`.
- Test: `api/tests/test_customers.py`, `api/tests/test_basket_customer.py`

**Interfaces:**
- Produces:
  - **`customers` table:**
    - Columns:
      - `id`
      - `name text NULL` (1–80)
      - `phone text NULL`
      - `phone_digits text NULL`: digits only, 7–15, indexed
      - `email text NULL` (lower-cased, ≤ 254, simple `local@domain.tld` check)
      - `card_code text NULL UNIQUE` (6–20 of `[0-9A-Z]`, upper-cased)
      - `marketing_consent bool`, `email_receipts bool`
      - `created_at`, `updated_at`
      - `deleted_at NULL`
      - `created_store_id`
    - CHECK: at least one of phone, email and card code, unless deleted.
    - Customers are not per-store (Phase 6 multi-store).
  - **Service:**
    - `create_customer(ctx, body) -> Customer`.
      - The card code is refused if `code_in_use` → `409 code_in_use {kind}`.
      - Audit `customer.create`. The audit stores the masked card code and no phone or e-mail; `after` carries only field names.
    - `update_customer`: audit `customer.update`, field names only.
    - `search_customers(ctx, q, cursor)`: back office; name prefix, phone digits, e-mail or card.
    - `customer_history(ctx, id, cursor) -> page of {sale_id, receipt_code, occurred_at, total_minor}`.
    - `export_customer(ctx, id) -> dict`: the profile, sales summary, points ledger and stored-value accounts. Audit `customer.export`.
    - `delete_customer(ctx, id, reason)`.
      - Sets name, phone, phone_digits, email and card_code to NULL, both consents to false, and `deleted_at`.
      - Task 8 adds the points expiry; Task 11 adds the outbox purge.
      - Audit `customer.delete`.
  - **Till:**
    - `POST /api/till/customers/lookup {phone? | card_code?}` → `[{id, name, phone_last4}]` (≤ 5, exact match only, never a deleted customer). Needs `till.sell`.
    - `POST /api/till/customers {name, phone?, email?, card_code?, email_receipts, marketing_consent}` needs `customers.enrol`. It returns the same short form.
    - `POST /api/baskets/current/customer {customer_id}` and `DELETE /api/baskets/current/customer` need `till.sell`. Each is audited `basket.customer_attach` or `basket.customer_detach`.
    - Scanning a member card in the scan box attaches the customer and returns the basket with `customer {id, name, phone_last4}`.
  - **Pricing:** `is_member = basket.customer_id is not None`.
  - **Completion:** copies `customer_id` to the sale.
  - **Back office routes:**
    - `GET /api/customers?q&cursor` (`customers.view`)
    - `GET /api/customers/{id}` (`customers.view`)
    - `GET /api/customers/{id}/history` (`customers.view`)
    - `POST /api/customers`, `PUT /api/customers/{id}` (`customers.manage`)
    - `POST /api/customers/{id}/export` (`customers.manage`)
    - `POST /api/customers/{id}/delete {reason}` (`customers.manage`)

- [ ] **Step 1: Write the failing tests:**
  - `test_phone_lookup_exact_digits_only`: a customer saved as "+44 7700 900123" is found by "447700900123" (same digits), not by "07700900123" (other digits) and not by a partial number. The guide tells staff to type the number as it was enrolled.
  - `test_lookup_returns_name_and_last4_only`.
  - `test_scan_member_card_attaches_and_prices_members_only_promotion`.
  - `test_card_code_clashing_with_barcode_refused`.
  - `test_audit_rows_hold_no_phone_or_email`.
  - `test_delete_anonymises_but_keeps_sales` (Review Focus 5, first half).
  - `test_export_contains_profile_and_history`.
  - `test_cashier_can_enrol_but_not_search_back_office`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `git commit -m "Add customers and attach members to baskets"`

---

### Task 8: Loyalty points

**Files:**
- Create: `customers/loyalty_rules.py`, `customers/loyalty.py`, `api/migrations/versions/0023_loyalty.py`
- Modify:
  - `checkout/settings_*`: loyalty fields; tender kind `points`.
  - `checkout/sale_service.py`: points tender and earning.
  - `returns/service.py`: reversal and points refunds.
  - `fiscal/*`: points on the receipt.
  - `reports/z_report.py`: `loyalty` section.
  - `ops/jobs.py`, `ops/worker.py`: `loyalty_expiry`, and `verify_ledger` also checks points.
  - `customers/service.py`: delete expires the balance.
- Test: `api/tests/test_loyalty_rules.py`, `api/tests/test_loyalty.py`

**Interfaces:**
- Produces:
  - **Settings** (migration backfill scales with the store's exponent via `power(10, currency_exponent)`):
    - `loyalty_enabled bool` (false)
    - `earn_points int` (1) per `earn_per_minor bigint` (10^exp)
    - `redeem_points int` (100) for `redeem_value_minor bigint` (10^exp)
    - `min_redeem_points int` (0)
    - `points_expiry_months int` (0 = never; 0–120)
    - Validation codes: `loyalty_rate_invalid` and `points_expiry_invalid`.
  - **Tender kinds** gain `points`. At most one, and its code must be `points`; `tender_points_invalid` otherwise.
  - **`loyalty_rules.py` (pure):**
    - `points_earned(eligible_minor, earn_points, earn_per_minor) -> int`: floor.
    - `points_for_amount(amount_minor, redeem_points, redeem_value_minor) -> int`. It raises `ValueError("points_amount_invalid")` unless `amount × redeem_points` is divisible by `redeem_value_minor`.
    - `points_share(total_points, eligible_minor, refunded_before_minor, refunding_minor, reversed_before) -> int`: cumulative floor, so the shares never exceed the total.
  - **Tables:**
    - `loyalty_accounts (customer_id PK, balance int, last_activity_at, updated_at)`.
      - Grants: `SELECT, INSERT, UPDATE (balance, last_activity_at, updated_at)`.
    - `loyalty_entries (id, customer_id, kind, points int, balance_after int, sale_id NULL, return_id NULL, reason NULL, created_by NULL, approved_by NULL, created_at)`.
      - `kind` is one of `earned`, `redeemed`, `reversed`, `refunded`, `expired`, `adjusted`.
      - Grants `SELECT, INSERT`.
  - **Sale:**
    - A `points` tender needs an attached customer (`422 customer_required`) and `loyalty_enabled` (`422 loyalty_disabled`).
    - Points = `points_for_amount`. At least `min_redeem_points`, otherwise `422 points_below_minimum`.
    - Inside the locks (step 6): balance ≥ points, else `409 points_insufficient {balance}`. Write `redeemed`.
    - Earning: `eligible = goods total − points tender amount`. Write `earned` when > 0.
    - `last_activity_at = now`.
    - `SalePayment.reference` holds `"{points} pts"` for points.
  - **Return of a member's sale:**
    - Write `reversed` = `points_share` of the earned points by the refunded share. The balance may go negative; redemption is refused while it is ≤ 0.
    - A refund to method `points` (allowed only when the sale used points; the existing tender cap applies) writes `refunded`, which gives points back.
  - **Adjust:** `adjust_points(ctx, customer_id, points: int ≠ 0, reason)` needs `customers.manage`. Audit `loyalty.adjust`. `POST /api/customers/{id}/points/adjust`.
  - **`GET /api/customers/{id}/points?cursor`:** balance and entries.
  - **Expiry:**
    - `job_loyalty_expiry(engine, clock)`, daily at 01:30: for each account with balance > 0 and `last_activity_at < now − points_expiry_months` (per store setting of `created_store_id`), write `expired` (−balance).
    - Delete writes `expired` for any positive balance.
  - **Ledger check:** `verify_ledger` also asserts Σ entries = balance per account and reports mismatches like the stock check.
  - **Receipt:** `ReceiptDoc.loyalty {points_earned, points_redeemed, balance} | null`.
  - **Z report:** `loyalty {points_earned, points_redeemed, points_reversed}`.

- [ ] **Step 1: Write the failing tests:**
  - `test_points_earned_floor`.
  - `test_points_for_amount_must_be_whole`.
  - `test_points_share_never_exceeds_total`: property loop.
  - `test_sale_earns_points_on_goods_minus_points_tender`.
  - `test_points_tender_needs_member_and_balance`.
  - `test_concurrent_points_redemption_one_wins`: two tills, a barrier.
  - `test_return_reverses_points_and_can_go_negative`.
  - `test_refund_to_points_only_when_sale_used_points`.
  - `test_expiry_job_expires_inactive_balances`.
  - `test_verify_ledger_detects_points_mismatch`.
  - `test_delete_expires_balance`.
  - `test_receipt_shows_points`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `git commit -m "Add the loyalty points ledger, earning, redemption and expiry"`

---

### Task 9: Gift cards

**Files:**
- Create: `stored_value/models.py`, `stored_value/service.py`, `stored_value/routes.py`, `stored_value/till_routes.py`, `api/migrations/versions/0024_stored_value.py`
- Modify:
  - `checkout/basket_models.py`: `basket_card_loads`.
  - `checkout/basket_service.py`: load lines; totals include loads; scanning a gift card in the sell screen → `409 scanned_gift_card`.
  - `checkout/sale_service.py`: tender kind `gift_card`, `TenderBody.code`, activation and loads.
  - `checkout/sale_models.py`: `sale_card_loads`, `Sale.card_loads_minor`, `SalePayment.stored_value_account_id`.
  - `checkout/settings_*`: `gift_card_min_load_minor` (10^exp), `gift_card_max_balance_minor` (1000 × 10^exp), `gift_card_reload bool` (true), `gift_card_expiry_months` (0).
  - `pricing/codes.py`: adds `stored_value`.
  - `fiscal/*`, `reports/z_report.py`, `ops/jobs.py` (`stored_value_expiry`, ledger check)
  - `auth/permissions.py`: `GIFT_CARDS_MANAGE = "gift_cards.manage"` (manager).
- Test: `api/tests/test_gift_cards.py`, `api/tests/test_gift_card_concurrency.py`

**Interfaces:**
- Produces:
  - **`stored_value_accounts` table:**
    - Columns:
      - `id`
      - `kind`: `gift_card` | `store_credit`
      - `code text UNIQUE`
      - `batch_id NULL`
      - `status`: `inactive` | `active` | `blocked`
      - `balance_minor bigint >= 0`
      - `customer_id NULL`
      - `issued_store_id`
      - `activated_at`, `expires_at NULL`, `last_used_at`
      - `created_at`
    - Grants: `SELECT, INSERT, UPDATE (status, balance_minor, activated_at, expires_at, last_used_at, customer_id)`.
  - **`stored_value_entries` table:**
    - Columns: `id, account_id, kind, amount_minor bigint (signed), balance_after, sale_id NULL, return_id NULL, reason NULL, created_by NULL, approved_by NULL, created_at`.
    - `kind` is one of `issued`, `loaded`, `redeemed`, `refunded`, `expired`, `adjusted`.
    - Grants `SELECT, INSERT`.
  - **`gift_card_batches` table:** `id, name, card_count, created_by, created_at`.
  - **`basket_card_loads` and `sale_card_loads`:** `id, basket_id | sale_id, account_id, amount_minor, created_at`.
    - Baskets also get `voided_at, voided_by`.
  - **`mask_code(code) -> str`:** `"•••• " + last 4`.
  - **Registering a batch:**
    - `register_batch(ctx, name, codes: list[str]) -> Batch`. It needs `gift_cards.manage`.
    - Codes: 8–24 characters of `[0-9A-Za-z-]`, upper-cased; 1–5,000 per batch.
    - Refusals: `422 code_invalid`, a duplicate in the batch `422 code_duplicate {index}`, already used anywhere `409 code_in_use {index, kind}`.
    - Accounts are created `inactive`.
    - Audit `gift_cards.register` with count and batch id; no codes.
    - Route: `POST /api/gift-cards/batches` (JSON list, or a text/CSV upload with one code per line).
  - **Lookup:**
    - `POST /api/stored-value/lookup {code}` needs `till.sell` or `gift_cards.manage`.
    - It returns `{kind, status, balance_minor, expires_at, code_masked}`.
    - An unknown code → `404 stored_value_unknown`.
  - **Block:** `block_card` / `unblock_card` need `gift_cards.manage`, with a reason. Audit.
  - **Adjust:** `adjust_balance(ctx, account_id, amount_minor ≠ 0, reason)` needs `gift_cards.manage`; it is refused if the result would go below 0. Audit.
  - **Loads in a basket:**
    - `POST /api/baskets/current/card-loads {code, amount_minor}`.
    - The card must be a registered gift card, not blocked.
      - An `inactive` card is a first activation.
      - An `active` card needs `gift_card_reload`; otherwise `409 reload_disabled`.
    - The amount must be ≥ `gift_card_min_load_minor`, and the resulting balance ≤ `gift_card_max_balance_minor`: `422 load_invalid`.
    - Only one load per card per basket: `409 card_in_basket`.
    - `POST /api/baskets/current/card-loads/{id}/void`.
    - `BasketOut.card_loads [{id, code_masked, amount_minor}]`.
    - `totals.total_minor` includes the loads; `goods_total_minor` is added. Tax bands are unchanged.
  - **Completion:**
    - Lock every account touched (loads and tenders) in sorted id order (step 7).
    - For each load:
      - an inactive card becomes `active`, with `activated_at` and `expires_at` = now + expiry months (if non-zero), and an `issued` entry;
      - an active card gets a `loaded` entry.
    - Write `sale_card_loads`.
    - Gift-card and points tenders together must be ≤ the goods total: `422 stored_value_for_card_load`.
    - Tender kind `gift_card`, code `gift_card`, at most one configured; `TenderBody.code` is required (`422 code_required`).
      - The card must be active, not blocked and not expired. Otherwise `409 stored_value_inactive | stored_value_blocked | stored_value_expired`.
      - Balance ≥ amount, else `409 stored_value_insufficient {balance_minor}`.
      - Write a `redeemed` entry; `SalePayment.stored_value_account_id` and `reference = mask_code`.
      - The same card twice in one sale → `422 tender_duplicate_card`.
    - Points are earned on goods only.
  - **Return:**
    - `ReturnBody` gains `code: str | None`.
    - Method `gift_card` is allowed only when the sale paid by gift card; the body's `code` must be one of those cards. It writes `refunded` to that card, and the existing per-method cap applies.
    - Card loads are never returned through returns: `ReturnBody` lines are sale lines only.
  - **Expiry:** `job_stored_value_expiry`, daily at 01:45: active accounts with `expires_at <= now` and balance > 0 → `expired` entry.
  - **Ledger check:** extended to stored value.
  - **Receipt:**
    - `card_loads [{code_masked, amount_minor, balance_after}]`.
    - Stored-value payments show the masked code and the remaining balance.
  - **Z report:**
    - `stored_value {gift_cards_activated: int, loads_minor, redeemed_by_kind: {gift_card, store_credit}, refunded_to_cards_minor}`.
    - `SalesSection` gains `goods_total_minor` and `card_loads_minor`.
    - The tender identity (Phase 2 ruling P1) still holds with `sales.total` including loads; a test asserts it.

- [ ] **Step 1: Write the failing tests:**
  - `test_register_batch_refuses_duplicates_and_clashes`.
  - `test_sell_card_activates_on_completion_not_before`: a voided basket leaves it inactive.
  - `test_load_is_not_taxed_and_earns_no_points`.
  - `test_pay_with_gift_card_reduces_balance`.
  - `test_concurrent_redemptions_never_overspend` (Review Focus 1).
  - `test_blocked_and_expired_refused`.
  - `test_card_load_cannot_be_paid_by_gift_card`.
  - `test_refund_to_gift_card_only_to_card_used`.
  - `test_expiry_job_and_ledger_check`.
  - `test_z_identity_holds_with_loads`.
  - `test_codes_never_in_audit_in_clear`.
  - `test_lookup_is_post_and_masked`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `git commit -m "Add gift cards: batches, activation, loads and redemption"`

---

### Task 10: Store credit and the money-owed report

**Files:**
- Create: `stored_value/reports.py`
- Modify:
  - `stored_value/service.py`: `issue_store_credit`.
  - `returns/service.py`: method `store_credit`.
  - `returns/models.py`: `Return.stored_value_account_id`.
  - `checkout/settings_*`: `store_credit_refunds`, one of `off` | `no_receipt` | `always` (default `no_receipt`); `store_credit_expiry_months` (0); tender kind `store_credit`.
  - `fiscal/*`: the return receipt prints the credit note with a Code 128 barcode.
  - `reports/z_report.py`
  - `stored_value/routes.py`
  - migration `0025_store_credit.py`
- Test: `api/tests/test_store_credit.py`, `api/tests/test_liability_report.py`

**Interfaces:**
- Produces:
  - **Refund to store credit:**
    - Method `store_credit` needs the `store_credit` tender configured.
    - With a receipt it needs `store_credit_refunds == "always"`; without a receipt, `no_receipt` or `always`. Otherwise `422 method_not_allowed`.
    - Store credit is not capped by the sale's payments, like cash.
    - It creates an account: `kind="store_credit"`, `code = "SC" + 10 random Crockford base32 characters` (`secrets`), `active`, balance = refund, `expires_at` per setting, `customer_id` = the sale's customer, if any.
    - It writes an `issued` entry with `return_id`.
    - Audit `store_credit.issue` with the masked code.
  - **Redeeming:** tender kind `store_credit` works exactly like `gift_card` (Task 9 code path, kind check). A partly used note keeps its remaining balance.
  - **Return receipt:** `store_credit {code, amount_minor, expires_at}`. The full code is printed only on this receipt and its reprints, which need approval (Phase 2 rule).
  - **Money-owed report:** `GET /api/reports/stored-value?from&to` (`reports.view`) returns
    `{as_of, outstanding: {gift_card_minor, store_credit_minor, accounts: int}, period: {issued_minor, loaded_minor, redeemed_minor, refunded_minor, expired_minor, adjusted_minor} by kind, points: {outstanding_points, outstanding_value_minor}}`.
    - `outstanding_value_minor` = `divide_round(points × redeem_value_minor, redeem_points)`.
  - **Z report:** `stored_value.store_credit_issued_minor`. Refunds by method include `store_credit`. The identity still holds.

- [ ] **Step 1: Write the failing tests:**
  - `test_no_receipt_refund_as_store_credit_when_enabled`.
  - `test_receipt_refund_to_store_credit_needs_always`.
  - `test_credit_note_redeemed_in_two_sales`.
  - `test_code_is_unguessable_and_not_digits_only`.
  - `test_liability_report_balances_match_ledger`.
  - `test_z_identity_with_store_credit`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `git commit -m "Add store credit refunds and the money-owed report"`

---

### Task 11: Emailed receipts

**Files:**
- Create: `mail/models.py`, `mail/outbox.py`, `mail/render.py`, `mail/sender.py`, `api/migrations/versions/0026_email_outbox.py`
- Modify:
  - `core/settings.py`: `SM_SMTP_HOST`, `SM_SMTP_PORT` (587), `SM_SMTP_USER`, `SM_SMTP_PASSWORD`, `SM_SMTP_FROM`, `SM_SMTP_STARTTLS` (true). The password comes from the environment only and is added to the job scrubber's secrets.
  - `checkout/settings_*`: `receipt_email_enabled bool` (false).
  - `checkout/sale_service.py`: enqueue in the sale transaction.
  - `customers/service.py`: delete purges pending mail.
  - `ops/jobs.py`, `ops/worker.py`: `send_receipt_emails` every minute; `mail_retention` daily.
  - `docs/operations/` (Task 17)
- Test: `api/tests/test_receipt_email.py`

**Interfaces:**
- Produces:
  - **`email_outbox` table:**
    - Columns: `id, store_id, customer_id NULL, to_address, subject, body_text, body_html, sale_id NULL, status (pending|sent|failed), attempts, next_attempt_at, last_error NULL, created_at, sent_at NULL`.
    - Grants: `SELECT, INSERT, UPDATE (status, attempts, next_attempt_at, last_error, sent_at, to_address, body_text, body_html, subject)`, plus `DELETE`.
  - **Enqueue.** On sale completion, when `receipt_email_enabled`, the customer has an e-mail and `email_receipts`, enqueue one message.
    - Its body comes from `render.receipt_email(doc: ReceiptDoc) -> (subject, text, html)`.
    - The HTML is escaped with `html.escape` and has no external images.
  - **Sender.**
    - `sender.send(settings, message: EmailMessage)` uses `smtplib.SMTP` with `starttls(context=ssl.create_default_context())`.
    - Certificate verification always stays on.
  - **Job.**
    - `job_send_receipt_emails(engine, settings, clock, send=sender.send)` sends up to 50 pending messages.
    - Each message is locked `FOR UPDATE SKIP LOCKED`.
    - Backoff: 1, 5, 30 and 120 minutes. After 5 attempts the message is `failed`.
    - `last_error` is scrubbed.
    - With no `SM_SMTP_HOST` the job reports `{"skipped": "smtp_not_configured"}` and sends nothing.
  - **Retention.** `job_mail_retention`:
    - deletes `sent` rows after 30 days;
    - blanks the address and bodies of `failed` rows after 30 days.
  - **Customer deletion** deletes that customer's `pending` and `failed` rows.

- [ ] **Step 1: Write the failing tests:**
  - `test_enqueued_only_with_consent_and_setting`.
  - `test_job_sends_with_fake_smtp_and_marks_sent`: `send` is injected.
  - `test_backoff_then_failed`.
  - `test_password_scrubbed_from_errors`.
  - `test_html_is_escaped`: a product name `<script>` is escaped.
  - `test_delete_purges_pending_emails` (Review Focus 5, second half).
  - `test_retention_job`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `git commit -m "Add emailed receipts through an outbox and the worker"`

---

### Task 12: Web — promotions, scheduled price lists and upcoming changes

**Files:**
- Create:
  - `web/src/features/promotions/{PromotionListPage,PromotionEditor,PromotionPreview,promotionText}.tsx|ts` and their tests
  - `web/src/features/price-lists/{PriceListPage,UpcomingPricesPage}.tsx` and tests
- Modify: the router and nav (shown when the user holds the permission), `i18n/locales/{en,ar}.json`, `npm run gen:api`.

**Interfaces:**
- `promotionText(summary, t, formatMoney) -> string`. It is the single place that turns a promotion into words, used by the editor, labels, till and receipt. Examples:
  - `x_for_price` with x=3 and price 500 → "3 for 5.00" / "٣ بـ ٥٫٠٠".
  - `buy_x_get_y` with x=2, y=1 and 10000 → "Buy 2 get 1 free".
  - `basket_threshold` with 2000 and 200 off → "Spend 20.00, get 2.00 off".
- **Editor:**
  - The fields shown follow the kind: targets come from product search and the category tree; start and end use the store-time pickers (`storeTime.ts`); priority, stackable (enabled only for percent), members only.
  - Server error codes map to field messages.
  - After start it is read-only, with "End now".
- **Preview panel:** add products and quantities and a member toggle; it shows the engine result, savings and totals from `POST /api/promotions/preview`.
- **Price list page:**
  - Upload → check → table of changes and errors → "Schedule N price changes" (sends `expected_rows`) → result with batch id and "Cancel this list".
  - It reuses the Phase 1 import page's upload and error-table components.
- **Upcoming changes page:** a date range in store time and a paged table.

- [ ] **Step 1: Write failing tests:**
  - `promotionText` cases in en and ar.
  - The editor hides the fields of other kinds.
  - `stackable` is disabled except for percent.
  - A 422 `x_invalid` shows on the X field.
  - The preview renders savings.
  - Price-list errors render with line numbers.
  - Apply sends `expected_rows`.
  - A 409 `price_list_changed` re-runs the check.
- [ ] **Step 2–4:** `cd web && npm test` FAIL → implement → PASS; `npm run typecheck`; `npm run lint`.
- [ ] **Step 5: Commit** `git commit -m "Web: promotions, scheduled price lists and upcoming changes"`

---

### Task 13: Web — the till shows promotions, savings and total changes

**Files:**
- Modify:
  - `web/src/features/till/{BasketView,SellScreen,PayScreen,Receipt,checkoutApi,payRules}.tsx|ts`, `receipt.css`, `features/reports/ZReportPage.tsx`, and their tests.

**Interfaces:**
- **Basket view:** each line shows its promotion names and `−saving` under the line; the totals area shows "Savings".
- **Pay:**
  - The pay screen sends `expected_total_minor` = the total it shows.
  - On `409 total_changed` it refreshes the basket, shows "The total changed to X (a promotion started or ended). Check with the customer." and keeps the entered tenders cleared.
  - The payment key is kept: the refused request wrote nothing, so the next attempt may reuse it. It is not an unknown outcome, so the form does not lock to Retry.
- **Receipt:** promotion lines, "You saved X", the 80 mm layout; snapshot updated.
- **Z report page:** a Promotions section (name, sales, discount).

- [ ] **Step 1: Write failing tests:**
  - The line shows its saving.
  - `total_changed` shows the message and the new total, and does not lock to Retry.
  - The receipt prints the promotion lines.
  - The Z section renders.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck; lint.
- [ ] **Step 5: Commit** `git commit -m "Web: promotions and savings at the till, on receipts and the Z report"`

---

### Task 14: Web — markdown stickers and shelf labels

**Files:**
- Create:
  - `web/src/features/labels/{MarkdownPage,MarkdownStickers,ShelfLabelsPage,ShelfLabelSheet,sheets}.tsx|ts`
  - `labels.css`
  - their tests
- Modify: `features/tills/CheckoutSettingsPage.tsx` (markdown prefix, limit, sticker size, sheet layout), router, nav, locales.

**Interfaces:**
- **`sheets.ts`:** presets with page margins, columns, rows, label width and height, and gaps.

  | Preset | Labels | Label size | Top margin | Left margin | Gap |
  |---|---|---|---|---|---|
  | `a4_3x8` | 3 × 8 | 70 × 37 mm | 0 | 0 | none |
  | `a4_3x7` | 3 × 7 | 70 × 42.4 mm | 0 | 0 | none |
  | `a4_2x7` | 2 × 7 | 99.1 × 38.1 mm | 15.15 mm | 4.65 mm | 2.5 mm column gap |
  | `a4_4x10` | 4 × 10 | 48.5 × 25.4 mm | 21.5 mm | 8 mm | none |

- **`ShelfLabelSheet`:**
  - It prints under `body.printing-labels` with `@page labels { size: A4; margin: 0 }`.
  - Each label: the name (2 lines max, `dir="auto"`), the price (large), the unit price line, the EAN-13 barcode (jsbarcode), the promotion text from `promotionText` with "until {date}", and the member price.
  - A "Start at label N" option uses part-used sheets.
- **`ShelfLabelsPage`:**
  - The "Out of date" list (category filter, "at" date defaulting to tomorrow's opening).
  - Pick products and print.
  - "Mark as printed" posts the content hashes. It is separate from printing, so a failed print does not mark them.
- **`MarkdownPage`:**
  - Product search, reduced price, weight (for weight products), use-by, reason and count → create → print.
  - `MarkdownStickers` prints under `body.printing-stickers` with `@page stickers { size: 58mm 40mm; margin: 0 }`. The size comes from the setting.
  - Each sticker: "REDUCED", the name, the old price struck through, the new price, use-by, EAN-13.
- **Settings:** the new fields; a 422 `markdown_prefix_clash` shows on the field.

- [ ] **Step 1: Write failing tests:**
  - The sheet lays out 24 labels for `a4_3x8`, starting at label 5.
  - Print CSS rules are all under `body.printing-labels` (the Phase 2 CSS test pattern).
  - A sticker shows the struck-through old price.
  - Mark-as-printed sends the hashes.
  - The prefix clash message shows on the field.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck; lint.
- [ ] **Step 5: Commit** `git commit -m "Web: markdown stickers and A4 shelf labels"`

---

### Task 15: Web — customers and loyalty

**Files:**
- Create:
  - `web/src/features/customers/{CustomerListPage,CustomerDetailPage,CustomerForm}.tsx` and tests
  - `web/src/features/till/{CustomerDialog,EnrolDialog}.tsx` and tests
- Modify: `till/{SellScreen,PayScreen,BasketView,Receipt,keys,clearKeys usage}`, `CheckoutSettingsPage.tsx` (loyalty section, `points` tender), `ReturnsScreen.tsx` (refund to points), locales.

**Interfaces:**
- **Till:**
  - Key `F7` ("Customer"), added to `keys.ts`, opens `CustomerDialog`.
  - In it the cashier scans or types a card code, or types a phone number, which calls `POST /api/till/customers/lookup`.
  - Matches show as name + `•••• 1234`. Choosing one attaches it.
  - "New member" opens `EnrolDialog` (needs `customers.enrol`).
  - The basket header shows the member's name and points balance, with "Remove".
  - Scanning a member card in the scan box attaches the member and shows a toast.
- **Pay:**
  - The "Points" tender appears when it is configured and a member is attached.
  - It shows the balance and the maximum spendable amount.
  - The amount is checked with the same whole-points rule before sending (`payRules.pointsFor`).
- **Back office:**
  - Search, detail (profile, history, points ledger, adjust points), edit.
  - "Export" downloads JSON.
  - "Delete" uses a confirm dialog with a reason and explains what is kept.
- **Receipt:** "Points earned / used / balance".

- [ ] **Step 1: Write failing tests:**
  - Phone lookup posts digits and renders the masked match.
  - The card scan attaches.
  - The points tender is hidden without a member.
  - The whole-points rule refuses an invalid amount.
  - The delete dialog requires a reason.
  - Export triggers a download.
  - The receipt prints the points.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck; lint.
- [ ] **Step 5: Commit** `git commit -m "Web: customers, members at the till and loyalty points"`

---

### Task 16: Web — gift cards, store credit and the money-owed report

**Files:**
- Create:
  - `web/src/features/stored-value/{GiftCardBatchesPage,CardLookupPage,StoredValueReportPage}.tsx` and tests
  - `web/src/features/till/{CardLoadDialog,StoredValueTender}.tsx` and tests
- Modify: `till/{SellScreen,PayScreen,ReturnsScreen,Receipt,keys}`, `CheckoutSettingsPage.tsx` (gift card and store-credit settings, tenders), `ZReportPage.tsx` (stored value), locales.

**Interfaces:**
- **Till:**
  - Key `F8` ("Gift card") opens `CardLoadDialog`: scan the card, which shows its status and balance via the lookup, then an amount within min and max → added as a load row in the basket.
  - In the pay screen, the gift card and store credit tenders ask for a code scan, show the balance, and default the amount to `min(balance, remaining)`.
  - A `409 stored_value_insufficient` shows the balance and keeps the screen editable (a definite refusal).
- **Returns:** "Store credit" appears when allowed. The receipt prints the credit note with a Code 128 barcode and expiry.
- **Back office:**
  - Batches: paste or upload codes → register → count.
  - Card lookup: code → status, balance, history, block/unblock, adjust.
  - Money-owed report: outstanding by kind, the period movements, points outstanding.
- **Z report:** the stored value section; "Goods sales" and "Gift cards sold" shown apart.

- [ ] **Step 1: Write failing tests:**
  - The load dialog refuses an amount over the max.
  - The gift card tender defaults to `min(balance, remaining)`.
  - Insufficient stays editable.
  - The return receipt prints the credit-note code.
  - Batch registration shows the index of a clashing code.
  - The report renders.
  - The Z report separates loads.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck; lint.
- [ ] **Step 5: Commit** `git commit -m "Web: gift cards, store credit and the money-owed report"`

---

### Task 17: Operations guide and Phase 3 acceptance run

**Files:**
- Create: `docs/operations/pricing-and-loyalty.md`, `web/e2e/phase3.spec.ts`
- Modify: `scripts/e2e.sh` (seed for phase 3, run the phase 3 spec, `PHASE 3 ACCEPTANCE OK`), `docs/operations/till-setup.md` (new keys and tenders).

**Interfaces:**
- **The guide** is plain language for the shop. It covers:
  - writing promotions: how priority, stackable and members-only combine, with worked examples;
  - checking a promotion with the preview;
  - price lists: the CSV format;
  - printing shelf labels and keeping them current;
  - markdown stickers;
  - enrolling members and handling their data requests;
  - ordering gift cards (codes 8–24 letters or digits, unique; send the code list to the printer and register the same list);
  - store-credit rules;
  - setting up mail (`SM_SMTP_*`; the password only in the environment);
  - reading the money-owed report.
- **`phase3.spec.ts`,** one shop day:
  1. A manager creates "3 for 5.00" on a product and "spend 20 get 2 off", and previews them.
  2. A price list schedules a price for tomorrow; the shelf labels page lists it as out of date for tomorrow; labels are printed and marked.
  3. A markdown sticker is created and printed; the till sells it; scanning it again is refused.
  4. The cashier enrols a member, scans their card, and completes a sale. The receipt shows the promotion lines, "You saved" and points earned.
  5. A gift card batch is registered; the till sells a card for 50.00 and then pays part of a sale with it; the balance is shown.
  6. A no-receipt return is refunded as store credit; the credit note is redeemed in a new sale.
  7. A promotion is ended early while a basket is open; paying gives "The total changed", and paying again succeeds.
  8. The Z report shows the promotions, loyalty and stored value sections, and its tender identity holds. The money-owed report matches.
- **The scan latency check** (with 200 active promotions and 2,000 products) keeps p95 ≤ 150 ms.

- [ ] **Step 1:** Write `phase3.spec.ts` and the guide.
- [ ] **Step 2: Run** `bash scripts/e2e.sh` → expect `PHASE 1 ACCEPTANCE OK`, `PHASE 2 ACCEPTANCE OK`, `PHASE 3 ACCEPTANCE OK` and the scan p95 ≤ 150 ms. The Playwright runs use `--trace off`.
- [ ] **Step 3:** Full suites: `cd api && uv run pytest -q && uv run ruff check src tests`; `cd web && npm test && npm run typecheck && npm run lint`.
- [ ] **Step 4: Commit** `git commit -m "Phase 3 operations guide and acceptance run"`
