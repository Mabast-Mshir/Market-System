# Phase 4 — Supply Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stock runs end to end: order it from a supplier, receive it with its cost and expiry date, sell the oldest first, write off waste, send goods back, and count what is really there.

**Architecture:**
- **One place changes stock.** `stock.service.record_movement` stays the only writer of stock movements and balances. It gains two duties, both under the balance row's lock it already takes: the weighted average cost, and which batch the quantity comes from.
- **Documents, then movements.** A delivery, a supplier return and a stock count are documents that people fill in over time. Nothing touches stock until the document is posted. Posting is one transaction, except for large counts, which the worker posts in chunks so tills are never blocked.
- **Batches sit beside the ledger.** `stock_batches` holds what is left of each delivery that has an expiry date, and the insert-only `stock_batch_entries` explains every change to it. Stock with no known batch is simply the balance minus the open batches.
- **Pages for a phone.** Receiving, counting, waste and expiry pages are designed at 360 px wide first and also work on a computer. They use the browser and a keyboard-type scanner (USB or Bluetooth), or typing.
- **New API folders:** `suppliers/` (suppliers, their products, the supply import), `purchasing/` (orders, suggestions, deliveries, supplier returns). `stock/` gains costing, batches and counts.

**Tech Stack:** the Phase 1–3 stack. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-18-supermarket-system-design.md`, cited as §n. Phase 4 is the §12 row "Supply"; the main sections are §6.3, §7.2, §7.7 and §7.8.

**Owner answers (2026-12-23):**
- **Devices:** staff use both phones/tablets and a computer for deliveries and counts.
- **Orders:** printed, saved as PDF, or copied as text into a messaging app. The system does not e-mail suppliers.
- **Expiry dates:** required only for products or categories the owner marks.
- **Supplier prices** are written before tax. Costs are entered as printed and stored without tax.
- **Gift card codes** mix letters and digits, so the bank-card check stays as it is.
- **Refunds go back the way they were paid** when a sale was paid by store credit, gift card or points. A supervisor can approve cash instead.

**Not in this phase:**
- **Phase 5:** the reports of §7.12 (stock value, margin, shrinkage and waste by reason, slow movers). Phase 4 stores what they need: the unit cost on every movement and a daily sales summary.
- **Phase 6:** transfers between stores.
- Supplier invoices to pay, camera scanning, and shelf locations. A count of one aisle is done by counting only what is scanned.

**Open owner decisions carried forward:** first receipt copy free or always approved; cash refunds for sales paid by bank card; granting `shifts.force_close`.

## Global Constraints

Everything in the Phase 1–3 plans' Global Constraints still applies, including: integer minor units, UUIDv7, the injected `Clock`, pure rules modules, `require(...)` on every endpoint, audit in the same transaction, `grant_app` with frozen literals in migrations, `response_model` everywhere, `refuse_card_text` on free text, shop-issued codes never in a URL, scoped print CSS, en/ar strings with logical CSS, key slots that survive an unknown outcome. The commit trailer is the one the session's attribution reminder gives.

Phase 4 adds:
- **Quantities** are integers in base units: pieces, or grams for weighed goods.
- **Unit cost** is an integer in micro-minor per base unit (`_micro`: minor × 1,000,000 per piece or per gram). A cost typed by a person is a pack cost in minor units with a pack size in base units; `unit_cost_micro = divide_round(pack_cost_minor × 1_000_000, pack_size, half_up)`. A pack cost is 0 to 10^12 minor; a pack size is 1 to 1,000,000. An unknown cost is NULL, never 0.
- **Weighted average cost.** Per store and product, on `stock_balances.avg_cost_micro`:
  - Receiving `r` units at cost `c` when the balance is `q` and the average is `a`: if `q <= 0` or `a` is NULL the new average is `c`; otherwise `divide_round(q×a + r×c, q + r, half_up)`.
  - Receiving at an unknown cost leaves the average unchanged.
  - No other movement changes the average, except a delivery correction (Task 8).
  - Every movement stores the unit cost it moved at: the delivery's cost for `received`, the average for everything else, NULL if unknown.
- **Batches.** A product tracks expiry when its own setting says so, else when its category or the nearest ancestor with a setting says so, else not.
  - Stock going out is drawn first from a batch the caller names, then from open batches by earliest expiry date, then oldest receipt, then id (FEFO, §7.8). What the batches cannot cover comes from stock with no known batch.
  - Invariant, always: `0 <= Σ quantity_remaining <= max(balance, 0)` per store and product. A delivery into negative stock opens its batch reduced by the shortfall.
  - Stock coming in without a batch (customer returns, upward corrections) has no known batch.
  - A sale is never blocked by an expired, missing or empty batch.
- **Lock order (extends Phase 3).** The purchasing or count document row, then the purchase order row, then `store_counters`, then everything in the Phase 3 order. Inside stock, in sorted product order: product `FOR SHARE`, then its balance row, then its batches. Batches are only ever changed while holding the balance row's lock.
- **Costs are private.** A user without `costs.view` never receives a cost, average or value in any response, export or print, and cannot set one.
- **Document numbers** come from `store_counters`: `PO-000001`, `GR-000001`, `SR-000001`, `SC-000001`.
- **New permissions** (all back office; none in `TILL_SESSION_PERMISSIONS` except the last):

  | Permission | Default roles |
  |---|---|
  | `suppliers.manage`, `purchase_orders.manage`, `goods_in.no_order`, `goods_in.correct`, `supplier_returns.manage`, `costs.view`, `stock_counts.post` | manager |
  | `goods_in.receive`, `stock_counts.count` | stock_clerk, manager |
  | `refunds.credit_as_cash` | supervisor, manager |

- **Database privileges.** `sm_app` gets `SELECT, INSERT` only on `stock_batch_entries`. `stock_batches` gets `SELECT, INSERT, UPDATE (quantity_remaining)`.

## Review Focus

1. **A clerk types 100 instead of 10 and posts the delivery.** The manager corrects the line. Stock, batch and average cost end as if 10 had been typed, although some was already sold. → Task 8 `test_correcting_a_mistyped_delivery_restores_stock_batch_and_cost`.
2. **The shop sells while it counts.** 12 in the system, the shelf is counted as 12, two sell, the count is posted. The balance is 10, not 12. → Task 11 `test_sales_after_the_count_entry_are_kept`.
3. **Two clerks receive the same order at once, or one posts twice after losing the connection.** Every unit is added once and the order's received quantities are right. → Task 7 `test_two_receipts_for_one_order_post_concurrently` and `test_posting_twice_adds_stock_once`.
4. **Two tills sell the last units of a batch at the same moment, while a delivery is posted.** No batch goes below zero, the invariant holds, and nothing deadlocks. → Task 2 `test_concurrent_sales_and_receipt_keep_batches_consistent`.
5. **A phone loses its connection halfway through a delivery or a count.** Every line already entered is on the server, and a line resent is not doubled. → Tasks 7 and 11, `test_resending_a_line_does_not_double_it`.

---

### Task 1: Weighted average cost

**Files:** Create `api/src/supermarket/stock/costing.py`, `api/migrations/versions/0027_stock_cost.py`, `api/tests/test_costing.py`, `api/tests/test_stock_cost.py`. Modify `stock/models.py`, `stock/service.py`, `stock/routes.py`, `auth/permissions.py`.

**Interfaces — Produces:**
- `costing.py` (pure): `MICRO = 1_000_000`; `unit_cost_micro(pack_cost_minor: int, pack_size: int) -> int` (ValueError `pack_cost_invalid`, `pack_size_invalid`); `average_after_receipt(balance: int, average: int | None, received: int, cost: int | None) -> int | None`; `average_after_removal(balance: int, average: int | None, removed: int, cost: int | None) -> int | None` (takes `removed` units at `cost` back out: `(q×a − r×c) / (q − r)`; keeps `average` when `q − r <= 0`, the result is negative, or either cost is NULL); `value_minor(quantity: int, average: int | None) -> int | None` (0 for a quantity ≤ 0).
- `stock_movements.unit_cost_micro bigint NULL`; `stock_balances.avg_cost_micro bigint NULL`; both CHECK ≥ 0.
- `record_movement(..., unit_cost_micro: int | None = None)`. The keyword is accepted only for `received` (else ValueError). It locks the balance row (creating it at 0 if missing) before computing, then writes the movement with its cost.
- `COSTS_VIEW`. `BalanceOut` and `MovementOut` gain `avg_cost_micro: int | None`, `value_minor: int | None` and `unit_cost_micro: int | None`, null without `costs.view`.

- [ ] **Step 1: Failing tests:** `test_average_worked_examples` (10 at 1.00 then 10 at 2.00 → 1.50; 3 at 1.00 then 7 at 1.10 → 1.07; from −5, receive 10 at 2.00 → 2.00; unknown cost keeps the average), `test_weight_cost_per_gram` (10.00 per 1,000 g → 1,000,000 micro), `test_removal_undoes_a_receipt` (property loop within 1 micro per unit), `test_sold_movement_stores_the_average`, `test_concurrent_receipts_give_the_exact_average` (two connections), `test_costs_hidden_without_permission`, `test_existing_phase3_rows_have_null_cost`.
- [ ] **Step 2–4:** FAIL → implement → PASS; the Phase 1–3 stock, sale and return tests stay green.
- [ ] **Step 5: Commit** `Add weighted average cost to the stock ledger`

### Task 2: Batches and expiry tracking

**Files:** Create `stock/batch_rules.py`, `stock/batches.py`, `api/migrations/versions/0028_batches.py`, `api/tests/test_batch_rules.py`, `api/tests/test_batches.py`. Modify `stock/service.py`, `stock/ledger_check.py`, `ops/jobs.py`, `catalogue/models.py`, `catalogue/service.py`, `catalogue/routes.py`, `scripts/scan-latency.py`, `scripts/e2e.sh`.

**Interfaces — Produces:**
- `batch_rules.draw(batches: Sequence[OpenBatch(id, expiry_date, received_at, remaining)], quantity: int, *, first: UUID | None) -> list[tuple[UUID, int]]` (pure).
- `categories.track_expiry bool NULL`, `products.track_expiry bool NULL`; `batches.tracks_expiry(session, product_ids) -> dict[UUID, bool]` (one product query, one category-tree query). `ProductInput`, `ProductPatch` and a new `PATCH /api/categories/{id} {track_expiry}` (`catalogue.edit`) set them; audited.
- `stock_batches (id, store_id, product_id, lot_code NULL ≤ 60, expiry_date, received_at, quantity_received > 0, quantity_remaining >= 0)`, with a partial index `(store_id, product_id, expiry_date) WHERE quantity_remaining > 0` and one on `(store_id, expiry_date)` with the same predicate.
- `stock_batch_entries (id, batch_id, movement_id, occurred_at, quantity_delta <> 0)`.
- `record_movement(..., new_batch: NewBatch(lot_code, expiry_date) | None, batch_id: UUID | None)`. `new_batch` only with `received`. A named batch that is empty falls through to FEFO.
- `verify_ledger` also reports batches whose entries do not sum to `quantity_remaining`, and products that break the invariant.
- `scan-latency.py run` also completes 100 sales of 15 lines, half of them batch-tracked, prints their p95 and fails above **500 ms** (§8.1).

- [ ] **Step 1: Failing tests:** `test_fefo_order_and_ties`, `test_named_batch_first_then_fefo`, `test_sale_draws_earliest_expiry_first`, `test_receipt_into_negative_stock_reduces_the_batch`, `test_expired_batch_never_blocks_a_sale`, `test_category_setting_is_inherited_and_overridden`, `test_concurrent_sales_and_receipt_keep_batches_consistent` (three connections), `test_ledger_check_finds_a_broken_batch`, `test_batch_entries_insert_only`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `Track batches and expiry dates, selling the earliest first`

### Task 3: Refunds go back the way they were paid

**Files:** Create `api/migrations/versions/0029_refund_as_paid.py` (seeds the permission), `api/tests/test_refund_as_paid.py`. Modify `returns/service.py`, `returns/routes.py`, `auth/permissions.py`, `web/src/features/till/ReturnsScreen.tsx`, `docs/operations/pricing-and-loyalty.md`, `web/e2e/phase3.spec.ts` if it relied on cash.

**Interfaces — Produces:**
- For a receipted return of a sale with tenders of kind `gift_card`, `store_credit` or `points` ("credit tenders"):
  - `cash_max = max(0, goods paid − Σ credit tenders − Σ earlier refunds of that sale not made to its credit tenders)`, where goods paid is `total_minor − card_loads_minor`.
  - A cash refund above `cash_max` needs approval with `refunds.credit_as_cash`; without it `403 approval_required {permission}`, and the details carry `cash_max_minor` and `methods` (each credit method still open, with what is left to refund to it).
  - `store_credit` becomes allowed for a sale that was paid with store credit, whatever `store_credit_refunds` says, up to the amount paid that way (always uncapped when the setting is `always`). It opens a new note.
- Sales without credit tenders behave exactly as before, and so do returns without a receipt.
- `GET /api/sales/{id}/returnable` changes from a list to `{lines: [...], refund_limits: {cash_max_minor | null, methods: [{method, remaining_minor}]}}` (its only caller is `ReturnsScreen.tsx`); the till preselects the credit method and shows the limits.

- [ ] **Step 1: Failing tests:** `test_note_paid_sale_refunds_to_store_credit_not_cash`, `test_gift_card_sale_cash_needs_approval`, `test_split_sale_allows_cash_up_to_the_cash_part` (30.00: 20.00 gift card, 10.00 cash), `test_supervisor_approves_cash_when_the_card_is_lost`, `test_repeated_partial_returns_cannot_pass_the_cash_limit`, `test_cash_only_sale_unchanged`; web: limits shown, credit method preselected, approval offered.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `Refund store credit, gift cards and points the way they were paid`

### Task 4: Suppliers, their products and stock levels

**Files:** Create `suppliers/{models,service,routes}.py`, `api/migrations/versions/0030_suppliers.py`, `api/tests/test_suppliers.py`. Modify `pricing/codes.py`, `auth/permissions.py`, `app.py`.

**Interfaces — Produces:**
- `suppliers (id, code UNIQUE 1–20 of [0-9A-Z-], name 1–120, contact_name, phone, email, address, notes ≤ 1000, lead_time_days 0–365 default 1, active, created_at, updated_at)`.
- `supplier_products (supplier_id, product_id, supplier_sku NULL ≤ 60, pack_size, pack_cost_minor NULL, case_barcode NULL UNIQUE, is_preferred, updated_at)`, PK `(supplier_id, product_id)`, at most one preferred supplier per product (partial unique index). The first supplier added to a product becomes preferred.
- `product_stock_levels (store_id, product_id, min_level >= 0, reorder_level >= min_level)`.
- `code_in_use` gains kind `case`: a case barcode clashes with every other code, both ways. The till does not sell by case barcode.
- `suppliers.service.scan_stock_code(ctx, code) -> StockScan {product_id, sku, name, unit_type, track_expiry, quantity, source}`: a product barcode gives 1 (no quantity for weight), a case barcode gives its pack size, a scale label gives its grams, a PLU or exact SKU gives 1. `404 unknown_barcode`. Route `POST /api/stock/scan {code}` needs `goods_in.receive`, `stock_counts.count` or `stock.record_waste`.
- `last_cost(session, product_id, supplier_id | None) -> int | None` (micro; that supplier's cost, else the preferred supplier's).
- Routes (`suppliers.manage` to write, `purchase_orders.manage` or `goods_in.receive` to read): `GET/POST /api/suppliers`, `GET/PUT /api/suppliers/{id}`, `GET /api/suppliers/{id}/products?cursor`, `PUT/DELETE /api/suppliers/{id}/products/{product_id}`, `GET/PUT /api/products/{id}/supply` (suppliers, levels, effective expiry tracking). Everything audited; a cost change records before and after.

- [ ] **Step 1: Failing tests:** `test_supplier_crud_and_audit`, `test_one_preferred_supplier_per_product`, `test_pack_cost_gives_unit_cost`, `test_case_barcode_clashes_both_ways`, `test_scan_product_case_scale_and_plu`, `test_costs_hidden_from_a_clerk`, `test_reorder_level_not_below_minimum`, `test_inactive_supplier_keeps_history`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `Add suppliers, supplier products, case barcodes and stock levels`

### Task 5: Supply import and export (CSV)

**Files:** Create `suppliers/supply_csv.py`, `suppliers/import_routes.py`, `api/tests/test_supply_import.py`.

**Interfaces — Produces:**
- Header `sku,supplier_code,supplier_sku,pack_size,pack_cost,case_barcode,preferred,min_level,reorder_level,track_expiry`. `sku` is required; an absent column or an empty cell changes nothing. `track_expiry` is `yes`, `no` or `inherit`. At most 100,000 rows.
- Check then apply, on the Phase 3 price-list pattern (client `batch_id`, file hash and `expected_rows`; replay returns the stored result; all or nothing; bulk writes; one batch audit plus `record_many`). `track_expiry` needs `catalogue.edit`.
- Export gives the same columns with the Phase 1 formula escaping; `pack_cost` is left out without `costs.view`.
- Routes `POST /api/supply/import/check`, `POST /api/supply/import/apply`, `GET /api/supply/export` (`suppliers.manage`).

- [ ] **Step 1: Failing tests:** `test_check_reports_errors_with_lines`, `test_apply_is_all_or_nothing_and_replays`, `test_empty_cells_change_nothing`, `test_export_round_trips`, `test_two_preferred_for_one_product_refused`, `test_query_count_does_not_grow_with_rows`.
- [ ] **Step 2–4:** FAIL → implement → PASS. Report the time for 50,000 rows (target under 30 s).
- [ ] **Step 5: Commit** `Import and export supplier products and stock levels`

### Task 6: Purchase orders

**Files:** Create `purchasing/{order_models,orders,order_routes}.py`, `api/migrations/versions/0031_purchase_orders.py`, `api/tests/test_purchase_orders.py`. Modify `stores/models.py` (`next_po_number`, `next_gr_number`, `next_sr_number`, `next_sc_number`).

**Interfaces — Produces:**
- `purchase_orders (id, store_id, number, supplier_id, status, expected_date NULL, notes, created_by, created_at, sent_at, closed_at, closed_short bool, cancelled_at)`. Status: `draft`, `sent`, `partly_received`, `received`, `cancelled`.
- `purchase_order_lines (id, order_id, position, product_id, supplier_sku, pack_size, packs 1–100,000, pack_cost_minor NULL, quantity_received default 0)`, one line per product per order.
- `create_order(ctx, supplier_id, lines, idempotency_key)`, `update_order` (draft only, whole-order replace with `expected_updated_at` → `409 order_changed`), `send_order` (default `expected_date` = today + lead time; needs a line), `cancel_order` (draft or sent, nothing received), `close_short` (partly received → received), `copy_order`.
- `on_order(session, store_id, product_ids) -> dict[UUID, int]`: Σ max(0, ordered − received) over sent and partly received orders.
- `order_text(order, locale) -> str`: a plain message for copying: shop name, order number, expected date, then `supplier code – name – packs × pack size`. No costs.
- Routes under `/api/purchase-orders` (`purchase_orders.manage`; the list and detail also for `goods_in.receive`, costs hidden).

- [ ] **Step 1: Failing tests:** `test_order_lifecycle`, `test_only_drafts_can_be_edited`, `test_stale_edit_refused`, `test_numbers_have_no_gaps_and_no_duplicates` (two connections), `test_cancel_refused_once_received`, `test_on_order_counts_open_orders_only`, `test_order_text_has_no_costs`, `test_replayed_create_makes_one_order`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `Add purchase orders`

### Task 7: Goods-in

**Files:** Create `purchasing/{receipt_models,receipts,receipt_routes}.py`, `api/migrations/versions/0032_goods_receipts.py`, `api/tests/test_goods_in.py`, `api/tests/test_goods_in_concurrency.py`.

**Interfaces — Produces:**
- `goods_receipts (id, store_id, number, supplier_id, order_id NULL, supplier_document ≤ 60, status draft|posted|cancelled, created_by, created_at, posted_by, posted_at)`. The number is given at posting.
- `goods_receipt_lines (id, receipt_id, product_id, order_line_id NULL, quantity >= 0, damaged_quantity >= 0, pack_size, pack_cost_minor NULL, lot_code, expiry_date NULL, batch_id NULL, movement_id NULL)`, with `quantity + damaged_quantity > 0`. Several lines may hold one product with different expiry dates.
- `start_receipt(ctx, id, supplier_id, order_id)` and `put_line(ctx, receipt_id, line_id, body)`: the client chooses the ids, so a resend is an update. `delete_line`, `cancel_receipt`.
- `difference(ctx, receipt_id) -> [{product_id, ordered, received_before, received_now, damaged, short, over}]`.
- `post_receipt(ctx, receipt_id)`, one transaction:
  1. Lock the receipt; if already posted, return it. Lock the order.
  2. Refuse `422 receipt_empty`, `422 expiry_required {line_ids}`, `422 already_expired {line_ids}` (expiry before the business day: record those as damaged), `409 order_closed`.
  3. In product order, write one `received` movement per line with quantity > 0, with its cost and batch.
  4. Update the order's received quantities and status, and the supplier product's `pack_cost_minor` when the receipt's cost is known and differs.
  5. Audit `goods_in.post` with the differences.
- Damaged-on-arrival goods never enter stock; they show as a difference. Receiving more than ordered is allowed and shown as over. Without an order it needs `goods_in.no_order`.
- **Cost:** from the order line, else the supplier product. Only `costs.view` may see or type it. A line with no known cost is accepted and listed as "cost missing".
- Routes under `/api/goods-in` (`goods_in.receive`).

- [ ] **Step 1: Failing tests:** `test_receive_against_order_updates_stock_cost_and_status`, `test_partial_then_rest`, `test_short_over_and_damaged_differences`, `test_expiry_required_only_for_tracked_products`, `test_two_expiry_dates_for_one_product`, `test_resending_a_line_does_not_double_it`, `test_posting_twice_adds_stock_once`, `test_two_receipts_for_one_order_post_concurrently`, `test_clerk_never_sees_or_sets_costs`, `test_no_order_needs_permission`, `test_posting_while_tills_sell_the_same_products` (no deadlock).
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `Receive deliveries with cost, batch and expiry`

### Task 8: Delivery corrections and returns to suppliers

**Files:** Create `purchasing/{corrections,supplier_returns,supplier_return_routes}.py`, `api/migrations/versions/0033_corrections_supplier_returns.py`, `api/tests/test_delivery_corrections.py`, `api/tests/test_supplier_returns.py`. Modify `stock/rules.py` (`RECEIPT_CORRECTION = "receipt_correction"`, any sign) and the movement CHECK.

**Interfaces — Produces:**
- `correct_line(ctx, receipt_id, line_id, {quantity, pack_size, pack_cost_minor, lot_code, expiry_date, reason, idempotency_key})` (`goods_in.correct`; changing a cost also needs `costs.view`):
  - It records the correction in the insert-only `goods_receipt_corrections` and movements for the change; the original line is never edited. The effective line is the latest correction.
  - The average is recomputed as `average_after_removal` of the old quantity and cost, then `average_after_receipt` of the new.
  - The batch changes by the quantity difference, never below 0; anything already sold beyond it leaves the balance negative, as §6.3 allows. A changed expiry date closes the old batch and opens a new one with what is left.
  - The order's received quantity and status follow.
- `supplier_returns` and `supplier_return_lines (product_id, quantity, batch_id NULL, reason)`; `create_supplier_return(ctx, body with idempotency_key)` posts at once with `supplier_return` movements at the average cost, an optional supplier credit note number and expected credit amount. Audit `supplier_return.post`. A void posts the opposite as a `receipt_correction` and needs a reason.
- Routes: `POST /api/goods-in/{id}/lines/{line_id}/correct`, `/api/supplier-returns`.

- [ ] **Step 1: Failing tests:** `test_correcting_a_mistyped_delivery_restores_stock_batch_and_cost`, `test_correct_cost_only`, `test_correct_after_most_was_sold`, `test_correct_expiry_date_moves_the_batch`, `test_correction_replay_is_single`, `test_correction_reopens_the_order`, `test_supplier_return_draws_the_named_batch`, `test_supplier_return_void`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `Correct posted deliveries and return goods to suppliers`

### Task 9: Daily sales summary and reorder suggestions

**Files:** Create `purchasing/{reorder_rules,suggestions,suggestion_routes}.py`, `stock/daily_sales.py`, `api/migrations/versions/0034_reorder.py`, `api/tests/test_reorder_rules.py`, `api/tests/test_suggestions.py`. Modify `ops/jobs.py`, `ops/worker.py`, `checkout/settings_*` (`reorder_sales_days` 7–90 default 28; `reorder_cover_days` 1–60 default 7).

**Interfaces — Produces:**
- `product_daily_sales (store_id, product_id, business_day, quantity_sold, quantity_returned)`. `job_daily_sales` at 04:30 fills every missing closed business day, up to 90 back, one day per transaction, replacing that day's rows. A BRIN index on `stock_movements (occurred_at)` keeps it to one day's data.
- `reorder_rules.suggest(available, min_level, reorder_level, sold, sales_days, lead_time_days, cover_days, pack_size) -> int` packs, pure: 0 when `available > reorder_level`; otherwise `need = min_level + ceil(sold × (lead + cover) / sales_days) − available`, rounded up to whole packs, at least 1. `available` is the balance plus what is on order. `sales_days` counts only the days that have been summarised, and never fewer than 1.
- `purchase_suggestions`, rebuilt by `job_suggestions` at 05:00 and by `POST /api/purchase-suggestions/refresh`, in set-based SQL: active products with a reorder level, grouped by preferred supplier; products without a supplier are listed apart.
- `POST /api/purchase-suggestions/{supplier_id}/order {lines, idempotency_key}` makes a draft order from the chosen lines and drops them from the list. The manager reviews and sends it; the system never sends an order by itself.

- [ ] **Step 1: Failing tests:** `test_suggest_worked_examples`, `test_on_order_stock_is_not_ordered_again`, `test_new_shop_with_three_days_of_sales`, `test_daily_sales_respects_the_cutoff_and_returns`, `test_job_backfills_missing_days_once`, `test_no_supplier_listed_apart`, `test_draft_from_suggestion`, `test_refresh_with_100k_products` (marked slow; target under 10 s, reported).
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `Suggest what to reorder from recent sales`

### Task 10: Expiry list, waste and batch markdowns

**Files:** Create `stock/expiry_routes.py`, `api/migrations/versions/0035_waste_expiry.py`, `api/tests/test_expiry.py`. Modify `stock/service.py`, `stock/routes.py`, `pricing/markdown_*`, `checkout/sale_service.py`, `checkout/settings_*` (`expiry_alert_days` 0–60, default 3).

**Interfaces — Produces:**
- `GET /api/stock/expiring?days&category_id&cursor` (`stock.view`): open batches with an expiry date up to the business day + days, earliest first, with product, lot, remaining, days left, and the value with `costs.view`. `GET /api/stock/expiring/count` for the menu badge.
- `adjust_stock` and its route gain `batch_id` and a required `idempotency_key`, kept in `stock_adjustment_keys (key PK, movement_id, body_hash)`. Same key and body → the stored movement; a different body → `409 idempotency_conflict`. `quantity_delta` may not take a named batch below 0: `409 batch_short {remaining}`.
- `markdowns.batch_id NULL`: a sticker made from a batch copies its expiry date to `use_by`, and selling it draws that batch first. The label count may not exceed what is left of the batch.

- [ ] **Step 1: Failing tests:** `test_expiring_list_order_and_window`, `test_window_uses_the_business_day`, `test_waste_from_a_named_batch`, `test_adjustment_replay_is_single`, `test_sticker_sale_draws_its_batch`, `test_sticker_count_capped_by_the_batch`, `test_value_hidden_without_costs_view`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `List what is about to expire, and mark it down or write it off by batch`

### Task 11: Stock counts

**Files:** Create `stock/{count_models,count_rules,counts,count_routes}.py`, `api/migrations/versions/0036_stock_counts.py`, `api/tests/test_count_rules.py`, `api/tests/test_stock_counts.py`. Modify `ops/jobs.py`, `ops/worker.py`.

**Interfaces — Produces:**
- `stock_counts (id, store_id, number, scope all|category|negative|scanned, category_id, status open|review|posting|posted|cancelled, created_by, created_at, posted_by, posted_at)`. Scope `negative` fixes its product list when it is created.
- `stock_count_entries (id, count_id, product_id, area shelf|stockroom, quantity >= 0, balance_at_entry, counted_by, counted_at, replaced_at NULL)`. The client chooses the entry id. `balance_at_entry` is read under the balance row's lock in the same transaction.
- `count_rules.correction(entries) -> int` (pure): the sum of all live quantities minus the reference balance. The reference is `balance_at_entry` of the latest shelf entry, or of the latest entry if there is no shelf entry. Customers take goods from the shelf, so later sales are kept, and so are sales between the two areas.
- `add_entry`, `recount(product_id)` (replaces its live entries), `to_review`, `reopen`, `cancel`.
- **Blind counting:** entry responses never contain the system quantity. The review shows counted, expected, difference and value (with `costs.view`), largest value first, and lists products in scope that were not counted. Those are left alone unless the manager chooses "Not found: set to zero", which adds zero entries for them.
- `post_count` (`stock_counts.post`): up to 200 differing products post at once in the request. More sets `posting`, and `job_post_counts` (every minute) posts 200 products per transaction, each marked done in `stock_count_results`, so a restart continues where it stopped.
  - Movement type `count_correction`, or `opening_balance` when the product has no movements yet and the correction is positive.
  - When the product has no average cost and a supplier cost is known, that becomes its average.
  - Audit `stock_count.post` with totals.
- Only one unposted count may hold a product: an entry for a product already in another open count is refused `409 in_other_count {number}`.

- [ ] **Step 1: Failing tests:** `test_correction_rule_cases` (shelf then stockroom with a sale between; stockroom then shelf with a sale between), `test_sales_after_the_count_entry_are_kept`, `test_first_count_gives_opening_stock_and_cost`, `test_uncounted_products_untouched_by_default`, `test_not_found_sets_zero`, `test_resending_a_line_does_not_double_it`, `test_clerk_cannot_see_expected_or_post`, `test_large_count_posts_in_chunks_and_resumes`, `test_tills_sell_while_a_large_count_posts`, `test_correction_down_draws_batches`.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `Count stock while the shop trades`

### Task 12: Web — suppliers and supply data

**Files:** Create `web/src/features/suppliers/{SupplierListPage,SupplierPage,SupplyImportPage}.tsx`, `web/src/features/products/SupplyPanel.tsx`, tests. Modify the category editing in products, the router, nav, locales, `web/src/app/Shell.tsx`.

**Interfaces:**
- The menu gets headed groups (Catalogue, Prices, Stock, Buying, Customers, Reports, Settings); on a phone it is a button that opens a drawer. Permissions still decide each entry.
- Supplier list and detail with its products (pack size, pack cost, case barcode, preferred). The product page gets a Supply panel: suppliers, minimum and reorder levels, "Track expiry: yes / no / as its category".
- The import page reuses `CsvUpload` and `CsvErrorTable` with the price-list key slot pattern.

- [ ] **Step 1: Failing tests:** the drawer opens and closes with the keyboard; costs absent without `costs.view`; the unit cost shown from pack cost and size; import errors with lines; an unknown apply outcome keeps the batch id.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck.
- [ ] **Step 5: Commit** `Web: suppliers, product supply data and the supply import`

### Task 13: Web — orders and suggestions

**Files:** Create `web/src/features/purchasing/{OrderListPage,OrderPage,OrderSheet,SuggestionsPage}.tsx`, `orderSheet.css`, tests.

**Interfaces:**
- Suggestions per supplier with the reason ("12 left, 24 on order, sells about 6 a day"), editable packs, "Create order".
- Order editor; Send asks how: **Print or save as PDF** (A4 sheet under `body.printing-order`, with no costs unless ticked) or **Copy as text** (clipboard, with a selectable text box when the browser refuses). Both then offer "Mark as sent".

- [ ] **Step 1: Failing tests:** the sheet has no costs by default; copied text equals the API's; `order_changed` reloads with a message; the reason text; print rules scoped.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck.
- [ ] **Step 5: Commit** `Web: purchase orders and reorder suggestions`

### Task 14: Web — goods-in on a phone or a computer

**Files:** Create `web/src/features/goods-in/{GoodsInListPage,ReceivePage,ReceiveLineForm,DifferencesPage,CorrectLineDialog,SupplierReturnPage}.tsx`, `web/src/components/StockScanBox.tsx`, `web/src/lib/pendingLines.ts`, tests.

**Interfaces:**
- `StockScanBox`: always focused, posts to `/api/stock/scan`, clears after each scan, plays no part in the till's scan queue.
- Receive flow: choose an order or "No order" → scan → quantity in packs or units, expiry (large date field, only when tracked), damaged → saved to the server line by line → differences → "Finish delivery".
- `pendingLines.ts` keeps lines that have not been confirmed in memory and in `sessionStorage` (ids, quantities and dates only: no costs, no personal data), shows "3 lines not saved yet", and resends with the same ids.
- Layout: one column with 44 px touch targets at 360 px; a table from 900 px.
- Costs are shown and editable only with `costs.view`, with "cost missing" and "changed by more than 10 %" hints.

- [ ] **Step 1: Failing tests:** a case scan fills the pack quantity; expiry asked only when tracked; an offline line is kept, shown and resent once with the same id; a clerk sees no cost; `already_expired` offers "record as damaged"; the correction dialog needs a reason.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck.
- [ ] **Step 5: Commit** `Web: receive deliveries on a phone or a computer`

### Task 15: Web — expiry, waste and stock value

**Files:** Create `web/src/features/stock/{ExpiryPage,WastePage}.tsx`, tests. Modify `StockPage.tsx`, `AdjustmentForm.tsx`, `MovementsDrawer.tsx`, `MarkdownPage.tsx`, `CheckoutSettingsPage.tsx` (expiry and reorder settings).

**Interfaces:**
- Expiry page (phone first): today, tomorrow, this week; per batch "Reduce" (opens the sticker page for that batch) and "Throw away" (quantity prefilled with what is left). A badge in the menu shows the number due. It can be printed.
- Waste page: scan → quantity → damaged or expired → batch if tracked → reason. Keys kept in a slot.
- The stock page shows the average cost and value with `costs.view`, and "Count these" on the negative-stock filter.

- [ ] **Step 1: Failing tests:** grouping by business day; throw away sends the batch and one key on a double click; the sticker page is prefilled from the batch; value columns hidden without permission.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck.
- [ ] **Step 5: Commit** `Web: expiry list, waste and stock value`

### Task 16: Web — stock counts

**Files:** Create `web/src/features/counts/{CountListPage,CountPage,CountReviewPage}.tsx`, tests.

**Interfaces:**
- Counting (phone first): choose the area once, then scan and enter a quantity; scanning the same product again asks "Add to 12 or replace?". Unsent entries use `pendingLines.ts`. The system quantity is never shown.
- Review for a manager: differences by value, recount, products not counted, "Not found: set to zero" behind a confirmation that states how many products, then "Post". A large count shows progress.
- A tip on the page: count when it is quiet, and do not move goods between the stockroom and the shelf while counting them.

- [ ] **Step 1: Failing tests:** no expected quantity in the counting DOM; add and replace; an unsent entry resent once; the zero confirmation shows the number; progress until posted.
- [ ] **Step 2–4:** FAIL → implement → PASS; typecheck.
- [ ] **Step 5: Commit** `Web: count stock`

### Task 17: Guide and Phase 4 acceptance run

**Files:** Create `docs/operations/stock-and-suppliers.md`, `web/e2e/phase4.spec.ts`. Modify `scripts/e2e.sh`, `web/playwright.config.ts`.

- The guide, in plain language: setting up suppliers and the import file; marking what tracks expiry; first-day opening count; ordering; receiving on a phone; what to do about a typing mistake; the daily expiry round; waste; counting while open; what the average cost is, with an example; connecting a Bluetooth scanner.
- `phase4.spec.ts`, one shop week, steps 3, 6 and 7 in a 360 × 740 viewport:
  1. A manager adds a supplier and imports supply data. Dairy tracks expiry.
  2. An opening count sets the stock.
  3. A clerk counts with a phone; a sale during the count is kept.
  4. The till sells below the reorder level. Refresh suggests an order; it is created, printed to PDF, copied and sent.
  5. The order text and sheet carry no costs.
  6. A clerk receives part of it by scanning a case, with two expiry dates; the connection drops once and the line is resent.
  7. A manager corrects a mistyped line. Stock, average cost and order agree.
  8. The till sells and the earliest batch goes first. The expiring batch is reduced with stickers; the rest is thrown away.
  9. Goods go back to the supplier.
  10. A sale paid with store credit is refunded to store credit; cash needs a supervisor.
  11. `verify-ledger` passes, the Z report balances, and the stock value equals the sum over products.

- [ ] **Step 1:** Write the spec and the guide.
- [ ] **Step 2:** `bash scripts/e2e.sh` → PHASE 1, 2, 3 and 4 ACCEPTANCE OK; scan p95 ≤ 150 ms; sale completion p95 ≤ 500 ms.
- [ ] **Step 3:** `cd api && uv run pytest -q && uv run ruff check src tests && uv run ruff format --check src tests`; `cd web && npm test && npm run typecheck`.
- [ ] **Step 4: Commit** `Phase 4 operations guide and acceptance run`
