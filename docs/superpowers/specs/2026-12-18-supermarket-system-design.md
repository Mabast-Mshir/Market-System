# Supermarket System — Design

**Date:** 2026-12-18
**Status:** Approved by owner, 2026-12-18. Open questions in §14 proceed on their defaults until answered.

---

## 1. Intent

A complete system to run a real supermarket: the tills, the stock, the prices, the suppliers, the money, and the reports. It starts on the shop's own network as a local web system and is built so that, later, the same system can go online — a customer web shop and real card payments — without being rewritten.

The owner wants it to hold up for a large store with a lot of data, and to be trustworthy with money. "Flawless" in this document means something specific and achievable: **the money and stock paths are correct by construction and proven by tests.** A sale either completes entirely or not at all. Stock never drifts silently. Every price change, refund, void, and adjustment is attributed to a named person. Bugs at the edges are still possible; losing or miscounting money in the core is not.

## 2. Goals, non-goals, anti-goals

### Goals

- Run checkout for a real shop: scan, weigh, discount, take payment, print a receipt, handle returns, reconcile cash at end of shift.
- Keep an exact record of stock: what came in, what went out, and why.
- Manage prices and promotions with full history.
- Manage suppliers, purchase orders, and deliveries, including batches and expiry dates.
- Report sales, margin, stock value, shrinkage, and waste.
- Hold up at large-store scale (see §8 for numbers) with years of history.
- Run locally now; move to a cloud server later with the same code; add online ordering and card payments later without redesign.
- Work in more than one language, including right-to-left scripts.

### Non-goals (for now)

- Integrating with an accounting package. Reports export to CSV; accounting integration is a later add-on.
- Self-checkout kiosks.
- Electronic shelf labels.
- HR, payroll, rota planning.
- Building our own card processing. Card payments always go through an external provider (§10).

### Anti-goals — what would make this a failure even if it "works"

- **A till that is slow under a queue.** If scanning lags, cashiers work around the system and the data becomes wrong.
- **A till that refuses to sell.** If the system thinks there are 0 units and blocks the sale while the item is in the customer's hand, the system is wrong, not the customer. (See §6.3.)
- **Silent corrections.** Any number that can be changed without a record of who and why — stock, price, cash — will eventually be used to hide loss.
- **Storing card numbers.** Ever. This would put the shop under full PCI-DSS obligations.
- **A rewrite to go online.** The local system and the online system are the same system.
- **Money held in floating-point numbers.**

## 3. Constraints

- **Real shop, real money.** Correctness and auditability outrank features.
- **Country not yet known.** Tax rules, receipt format, and any legally required fiscal device depend on it. The design keeps these configurable and isolates fiscal receipts behind one module (§7.9). See §14.
- **Hardware not yet chosen.** Barcode scanners, receipt printers, cash drawers, scales. The design assumes the common case for each (§7.4) and leaves the specific models open.
- **One server machine in the shop to begin with.** If it goes down, the tills stop until offline mode (phase 6). A manual fallback procedure covers the gap (§7.10).
- **Built and maintained by a small team.** Prefer boring, well-understood technology over clever technology.

## 4. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | Desktop app, Python + SQLite, one machine | Simplest. One till forever; a second till means a rewrite. SQLite does not suit many tills writing at once or large history. | Rejected — traps a growing shop. |
| B | Local web app, Python API + browser front end, served on the shop network | More moving parts. Every till, back-office PC, and manager laptop uses the same system through a browser. Adding a till is opening a browser. | **Chosen**, with the change below. |
| C | Browser-only page, data stored in the browser | No install, instant demo. Not a real system: data lives in one browser on one device. | Rejected — unfit for a real shop. |

**Change to B once scale and "online later" were added:** PostgreSQL instead of SQLite, an API-first design so tills, back office, and the future web shop are all clients of the same API, and Docker so the identical system runs on a shop machine today and a cloud server later.

## 5. Architecture

```
            Shop network (LAN) — later: the internet
 ┌───────────────────────────────────────────────────────┐
 │  Till browsers   Back-office browsers   (later) Web shop│
 └──────────┬──────────────┬─────────────────────┬────────┘
            │ HTTPS / JSON │                     │
       ┌────▼──────────────▼─────────────────────▼────┐
       │                 API service                   │
       │  FastAPI · auth · permissions · domain logic  │
       └────┬─────────────────────────┬────────────────┘
            │                         │
     ┌──────▼──────┐          ┌───────▼────────┐
     │ PostgreSQL  │          │ Background      │
     │ (system of  │          │ worker: reports,│
     │  record)    │          │ backups, jobs   │
     └─────────────┘          └────────────────┘
```

### 5.1 Components

- **API service** — Python 3.14, FastAPI. All business rules live here, in a domain layer that has no knowledge of HTTP **and no knowledge of which database it runs against**. The HTTP layer is thin: validate input, check permission, call the domain, return JSON. Keeping the domain layer portable is what lets the same pricing and promotion code run on each till in phase 6 (§5.4), so those rules are written once, in Python, and never duplicated in TypeScript.
- **Database** — PostgreSQL 18. The single system of record.
- **Background worker** — same codebase, separate process. Builds report summaries, runs backups, sends scheduled purchase-order suggestions, expires stale suspended baskets.
- **Front end** — one TypeScript + React single-page app with two areas: the **till** (keyboard- and scanner-driven, full-screen, built for speed) and the **back office** (products, stock, suppliers, reports, settings). The future customer web shop is a separate front end against the same API.
- **Reverse proxy** — serves the front end, terminates HTTPS, forwards to the API.
- **Docker Compose** — defines all of the above. The same compose file (with different settings) runs in the shop and in the cloud.

### 5.2 Why API-first

The till, the back office, and the future web shop all need the same rules: the same price, the same promotion, the same stock check. If the rules live in one place — the API's domain layer — they can't disagree. Going online then means adding a new client, not re-implementing the shop.

### 5.3 Technology calls

These are the designer's calls, chosen for being well-understood and long-lived:

| Concern | Choice |
|---|---|
| API | Python 3.14, FastAPI, Pydantic |
| Database access | SQLAlchemy 2 (core + ORM), Alembic migrations |
| Database | PostgreSQL 18 (chosen by the owner, 2026-12-18: supported until November 2030) |
| Front end | TypeScript, React, Vite, built with Node.js 26 (current long-term-support release) |
| Tests | pytest, Hypothesis (property tests), Playwright (end-to-end) |
| Password hashing | Argon2id |
| Packaging | Docker, Docker Compose |
| Reverse proxy | Caddy (automatic HTTPS; local CA on the LAN) |

### 5.4 Offline tills and multiple stores — decided now, built in phase 6

These are built in phase 6, but they shape phases 1 and 2, so the shape is fixed here. *(Designer's calls, made during review.)*

**Offline tills use a local "till agent".** In phase 6, each till machine runs a small local service: the same Python domain code as the API, with a local copy of the catalogue, prices, active promotions, tax rates, and the hashed PINs of staff allowed on that till. The till's browser talks to its agent; the agent talks to the server and keeps selling when the server is unreachable.

- **Works offline:** scanning, pricing, all promotions, cash and recorded-card payments, voids, supervisor PIN overrides, suspend/resume on the same till, receipts.
- **Needs the server:** returns, loyalty point redemption, gift card and store-credit redemption (because they spend a balance that another till could also spend), price changes, and anything in the back office.
- **Duration:** designed to trade offline for at least one full business day. The agent refreshes its local copy whenever connected.
- **Sync:** offline sales upload with their idempotency keys (§6.2), so a sale is never recorded twice. Stock may go negative as a result, which §6.3 already allows.

**Consequences for phases 1–2, so nothing is reworked:**
- The domain layer stays database-independent (§5.1).
- Receipt numbers are a **per-till sequence from the start** (§7.4). In phase 2 the server allocates the next number for that till; in phase 6 the till agent owns the same sequence. The numbering and the schema don't change.
- All record IDs are globally unique from the start (§6.7), so records created on a till offline can never collide with records created elsewhere.

**Multiple stores share one central database.** A single store runs on its own server in the shop. When the business grows to several stores (phase 6), the system moves to one central database, normally hosted in the cloud, and each store's tills run till agents. Scans are always answered locally by the till agent, so the 150 ms scan target doesn't depend on the internet link. One central database avoids two-way syncing between store servers, which is the hardest and most error-prone part of multi-store retail systems. Retention at multi-store scale is covered in §8.1.

**Remote access before going online.** If managers need to reach the back office from outside the shop before phase 7, it is through a VPN (e.g. WireGuard or Tailscale) into the shop network. The server is never exposed directly to the internet before phase 7's security work is in place.

## 6. Core guarantees

These rules are non-negotiable and every one is covered by tests. They are what "flawless" means in this system.

### 6.1 Money

- All amounts are stored and computed as **integers in the currency's minor unit** (e.g. cents). Never floats.
- The currency's number of decimal places is configured per store (0 for currencies with no minor unit in practice, 2 for most, 3 for some).
- Every rounding happens at one defined point, with one defined rule (half-up unless the country requires otherwise), in one function.
- A sale stores the price, discount, and tax **as they were at the moment of sale.** Later price changes never alter past sales.

### 6.2 A sale is all-or-nothing

Completing a sale is **one database transaction** that does all of the following, or none of it:

- records the sale, its lines, and its payments
- allocates the receipt number
- writes the stock movements
- credits loyalty points
- writes the audit entry

If anything fails, nothing is written and the till shows the error. The basket is still on screen, intact.

**Idempotency:** the till generates a unique key for each sale attempt. If the network drops after the server commits but before the till hears back, the till retries with the same key, and the server returns the already-completed sale rather than recording it twice.

### 6.3 Stock is a ledger

- Stock is recorded as an **append-only list of movements**: received, sold, returned by customer, returned to supplier, damaged, expired, stolen/unknown, counted correction, transferred.
- Current stock per product per store is held in a balance table updated **in the same transaction** as each movement, so it is always exactly the sum of the movements. A scheduled check verifies this and alerts on any mismatch.
- A movement is never edited or deleted. A mistake is corrected by a new movement that says so.
- **A sale is never blocked for lack of recorded stock.** If the customer is holding the item, it exists. The balance is allowed to go negative, and the product is flagged for a stock count. Negative stock is a data problem to fix, not a reason to stop a sale.

### 6.4 Nothing changes silently

- An **audit log** records every sensitive action: price change, promotion change, void, refund, stock adjustment, drawer opened without a sale, cash paid in or out, user or permission change, settings change. Each entry has who, when, which till or screen, what changed (before and after), and a reason where one is required.
- The audit log is **append-only at the database level**: the application's database user is granted insert and select, never update or delete.

### 6.5 Permissions are enforced on the server

The front end hides buttons a user can't use, for convenience. The API refuses the action regardless. No permission check exists only in the browser.

### 6.6 Time

All timestamps are stored in UTC. Each store has a time zone and a **business-day cut-off** (e.g. 04:00), so a sale at 01:00 counts towards the previous trading day.

### 6.7 Identifiers

Every record has a **UUIDv7** identifier: globally unique, so offline tills and multiple stores never collide, and time-ordered, so database indexes stay efficient. Human-facing numbers (receipt numbers, purchase order numbers) are separate, readable sequences. *(Designer's call, made during review.)*

## 7. Functional design

### 7.1 Users, roles, and permissions

**Roles (defaults; the admin can edit permissions per role):**

| Role | Can |
|---|---|
| Cashier | Open/close own shift, sell, take payment, void a line before payment, suspend/resume baskets |
| Supervisor | Everything a cashier can, plus: void a whole sale, refunds within a limit, price override within a limit, no-sale drawer open, approve at a till via PIN |
| Stock clerk | Receive deliveries, record waste and damage, perform stock counts |
| Manager | All of the above, plus: prices, promotions, suppliers, purchase orders, larger refunds, reports, stock adjustments |
| Admin | Users, roles, stores, tills, settings, tax configuration |

- **Back-office login:** username and password.
- **Till login:** short numeric PIN, valid only on a till that the admin has registered as a till.
- **Manager override at the till:** when a cashier attempts something above their permission (e.g. a refund over the limit), the till asks for a supervisor's PIN. The audit log records both people.
- Failed logins are rate-limited and locked after repeated failures.
- Sessions expire; tills auto-lock after a configurable idle period.

### 7.2 Products and catalogue

- **Product:** internal code (SKU), name (multilingual), category, brand, unit type (*each* or *by weight*), tax class, status (active / discontinued), supplier(s), cost price, minimum and reorder levels.
- **Barcodes:** a product can have many (different pack sizes, supplier variants). A barcode belongs to exactly one product.
- **Weight-embedded barcodes:** scale-printed labels in the in-store range (EAN-13 starting 20–29) embed a product code and either a price or a weight. The layout is configurable per store, since scale vendors differ.
- **Pack relationships:** a case of 24 can be linked to the single unit, so receiving one case adds 24 units.
- **Categories** form a tree (e.g. Dairy › Milk › Fresh milk) for reporting and promotions.
- **Bulk import and export** by CSV, with a dry-run that reports errors before anything is written.

### 7.3 Prices

- A **price** belongs to a product and a store, with a start date and optional end date. The current price is the one in effect now.
- Price changes are scheduled ahead (e.g. "new price from Monday") and recorded in the audit log.
- Prices can be configured as **tax-inclusive** (typical in Europe and much of the world) or **tax-exclusive** (typical in the US). This is a per-store setting decided by country.
- **Shelf-edge label** data: a report of products whose price changes on a given date, for reprinting labels.

### 7.4 Checkout (the till)

**Hardware assumptions:**
- Barcode scanners act as keyboards (USB HID). No driver needed.
- Receipt printers are 80 mm thermal printers. Cash drawers connect to the printer and open when it prints.
- Scales: phase 2 allows manual weight entry plus weight-embedded barcodes from a labelling scale. Direct scale connection is a later addition, depending on the hardware chosen.

**The till screen is built for speed:**
- Full-screen, keyboard-first, large touch targets as well.
- Every scan returns the product and price in **under 150 ms** on the shop network.
- An unknown barcode shows a clear prompt (look up by name, or call a supervisor) rather than an error.

**Basket actions:**
- Scan, or search by name or code.
- Change quantity; enter weight for by-weight items.
- Void a line (before payment).
- Price override (supervisor, within limit; audited).
- Suspend a basket and resume it later, on the same or another till. Suspended baskets expire at the end of the business day.
- Attach a loyalty customer.

**Payment:**
- Cash, with change calculated.
- Card, **recorded, not processed**, in phases 2–6: the shop's existing card terminal takes the payment; the cashier records the method, amount, and the terminal's approval code. (Phase 7 integrates a provider; §10.)
- Other tenders, configurable:
  - **Recorded only** (phase 2): third-party vouchers and mobile payments, recorded like card payments, by method, amount, and reference.
  - **Issued and tracked by this system** (phase 3): the shop's own **gift cards** and **store credit**. These are balances the shop owes customers, so they live in a stored-value ledger (§7.11) with protection against spending the same balance twice. Selling a gift card is not a sale of goods and is not taxed as one. *(Designer's call, made during review.)*
- **Split tender:** any mix, e.g. part cash, part card.

**After payment:**
- Receipt printed; optionally emailed to a loyalty customer.
- Receipt numbers are **sequential per till**, allocated inside the sale transaction, with no gaps.

**Returns:**
- **With a receipt:** scan the receipt, pick the lines and quantities returned. The refund is at the price actually paid, including any promotion discount, never the current price. A line can't be returned twice.
- **Without a receipt:** supervisor approval, refund at current price, audited. Phase 2 refunds in cash. From phase 3, refund as store credit becomes available (configurable).
- Returned goods go back to stock as sellable or to waste, chosen at the till.

### 7.5 Shifts and cash

- A cashier **opens a shift** on a till with a counted opening float.
- **Cash paid in / paid out** (e.g. paying a supplier from the drawer) is recorded with a reason.
- **Cash pickups** — removing excess cash to the safe mid-shift — are recorded.
- At **close**, the cashier counts the drawer by denomination. The system shows expected vs counted and records the difference. The cashier does not see the expected figure before counting (configurable), so the count is honest.
- **End of day (Z report):** per till and for the store — sales by tender, refunds, voids, discounts, tax collected, cash variance.

### 7.6 Promotions

**Types:**
- Percentage or fixed amount off a product or category
- Multi-buy: *X for a price* (3 for 5.00), *buy X get Y free*, *buy X get Y at a discount*
- Mix-and-match across a group of products (any 3 from this group for 10.00)
- Basket threshold (spend 50, get 5 off)
- Member-only price
- Markdown: a reduced price for specific near-expiry batches, applied by a reduced-price label barcode

**How they combine — deterministic and explainable:**
- Every promotion has a start, an end, the stores it applies to, and a **priority**.
- Promotions are applied in priority order. Each unit in the basket can be consumed by **at most one** multi-buy or mix-and-match promotion. A unit consumed by a higher-priority promotion is unavailable to lower ones.
- Promotions marked **stackable** (e.g. a member-wide 5% off) apply after the others, on the already-discounted price.
- Basket-threshold promotions are evaluated last, on the basket total after item discounts.
- The receipt shows each promotion applied and the saving, so the customer and the cashier can see why the price is what it is.
- Given the same basket and the same moment, the result is always identical.

### 7.7 Suppliers, ordering, and goods-in

- **Suppliers:** contact details, lead time, the products they supply, and their cost price for each.
- **Reorder suggestions:** the worker proposes purchase orders for products below their reorder level, grouped by supplier, using recent sales rate and lead time. A manager reviews and sends.
- **Purchase orders:** draft → sent → partly received → received / cancelled.
- **Goods-in:** the clerk receives against a purchase order (or without one, with permission), scanning or entering quantities, and records **batch/lot number and expiry date** for perishables. Differences from the order (short, over, damaged) are recorded.
- **Cost:** receiving updates the product's cost. Stock is valued at **weighted average cost** (the builder may make the method configurable later; see §13).
- **Returns to supplier:** recorded as a stock movement against the supplier.

### 7.8 Stock control

- **Batches and expiry:** perishable stock is tracked by batch. Sales draw from the **earliest-expiry batch first** (FEFO). Where a sale can't be attributed to a batch (e.g. a barcode that doesn't identify the batch), the system assumes FEFO.
- **Expiry alerts:** a daily list of batches expiring in the next N days, to mark down or remove.
- **Waste and damage:** recorded with a reason, by clerk, audited.
- **Stock counts:** full or partial (by category or location). The counted quantity is entered; the system records a correction movement for the difference. Counts can happen while the shop is trading; the correction accounts for sales made during the count.
- **Shrinkage:** the total of unexplained corrections, reported by product and category.

### 7.9 Tax and receipts

- **Tax classes** (e.g. standard, reduced, zero) with rates that have effective dates, so a rate change is scheduled, not edited.
- Tax is calculated per line and summed; the rounding rule is configurable to meet the country's requirement.
- **Receipts** carry the shop's legal details, tax breakdown by rate, and whatever else the country requires.
- **Fiscal compliance is isolated in one module.** Some countries require a certified fiscal printer, a signed receipt, or real-time reporting to the tax authority. Whatever the country requires plugs in here; nothing else in the system changes. Until the country is known, this module produces a plain receipt.

### 7.10 When the server is down (before phase 6)

Until offline till mode exists, a server outage stops all tills. The system ships with:
- A **printed manual-sale procedure** for staff.
- A back-office **"enter sales after the fact"** screen, so manual sales are recorded once the server is back. These are flagged as manual in reports and the audit log.
- Guidance to put the server on a **UPS** and to keep a spare machine and a recent backup ready.

### 7.11 Customers and loyalty

- Optional customer account: name, phone or email, card number.
- **Points ledger**, append-only like stock: earned per purchase, redeemed as a tender, expired, adjusted (audited).
- **Stored-value ledger** for the shop's own gift cards and store credit, on the same append-only pattern: issued, redeemed, expired, adjusted (audited). Redemption checks and reduces the balance inside the sale transaction, so the same balance can never be spent twice. The outstanding total is reported as money owed to customers, not as sales.
- Member prices (§7.6).
- Purchase history for the customer and for targeted offers.
- Personal data: stored minimally, exportable and deletable on request. A deleted customer's past sales stay, anonymised.

### 7.12 Reports

- **Sales:** by day, hour, till, cashier, category, product; comparison with the same period last week/year.
- **Margin:** by product and category, from cost at time of sale.
- **Stock:** current quantity and value, slow-moving and dead stock, negative-stock list, expiry list.
- **Shrinkage and waste:** by product, category, and reason.
- **Cash:** Z reports, cash variance by cashier and shift.
- **Promotions:** sales uplift and cost of each promotion.
- **Audit:** searchable log of sensitive actions.
- All reports export to CSV.

## 8. Scale

### 8.1 Design target

The system is designed and tested against a large single store, with headroom:

| Measure | Target |
|---|---|
| Tills writing at the same time | 50 |
| Active products | 100,000 |
| Sales per day per store | 50,000 |
| Lines per sale (average) | 15 |
| History kept online | 10 years |
| Stores (phase 6) | 50 |

Ten years at that rate is roughly 180 million sales and 2.7 billion sale lines per store.

**At multi-store scale** (phase 6, one central database): the last **3 years** of detailed sale lines stay in the live database. Older detail moves to compressed archive storage, still restorable and still queryable through an export, and the daily summary tables keep all 10 years, so every report in §7.12, including year-on-year comparisons, keeps working. *(Designer's call, made during review.)*

### 8.2 How it holds up

- **Partitioning:** sales, sale lines, payments, stock movements, and the audit log are partitioned by month. Old partitions can move to cheaper storage without code changes.
- **Indexes** designed for the known hot paths: barcode lookup, open shift by till, sales by business day and store.
- **Hot path is tiny:** a scan is one indexed lookup for product, price, and active promotions. Completing a sale writes a handful of rows in one transaction.
- **Reports never scan raw sale lines.** The worker maintains **daily summary tables** (per store, day, product, till, cashier), updated incrementally as sales complete and rebuilt nightly as a check. Reports read the summaries.
- **Later:** a read replica for reporting, so heavy reports never slow the tills.
- **Load tests** in CI simulate 50 tills scanning and completing sales concurrently, and fail if the 95th percentile scan time exceeds 150 ms or sale completion exceeds 500 ms.

## 9. Security and data protection

- HTTPS everywhere, including on the shop network (local certificate authority via Caddy), so nothing changes when the system goes online.
- Passwords hashed with Argon2id; PINs hashed too and only usable on a registered till.
- All input validated at the API boundary.
- Secrets (database password, payment-provider keys) come from environment configuration, never from the code or the database.
- Backups are encrypted.
- Least privilege: the application's database user cannot alter the schema or the audit log.

### 9.1 Backups and recovery

- **Continuous:** PostgreSQL write-ahead-log archiving, so the database can be restored to any minute.
- **Nightly:** a full encrypted backup.
- **Offsite:** backups copied off the server machine automatically — to S3-compatible cloud storage or a network drive, configurable.
- **Proven, not assumed:** the worker restores the latest backup into a scratch database weekly, runs integrity checks (row counts, the stock-ledger check from §6.3), and alerts on failure. A backup that has never been restored is not a backup.

## 10. Going online (phase 7) — what the design already allows

- **Web shop:** a separate customer-facing front end using the same API. Same products, same prices, same promotions, same stock.
- **Card payments:** through an external provider's hosted payment page or embedded component (e.g. Stripe, or a local provider for the country). The customer's card details go **directly to the provider**, never through or into this system. The system stores only the provider's payment reference and outcome. This keeps the shop at the lightest PCI-DSS level.
- **Payment confirmation** arrives by the provider's webhook; the order is only confirmed when the provider confirms, and webhook handling is idempotent.
- **Card payments at the till** can later move from "recorded" to "processed" by integrating the provider's card terminal, replacing the manual approval-code entry. The rest of checkout doesn't change.
- **Online orders** reserve stock, and pick/pack/deliver or click-and-collect becomes a set of order states and stock movements — the same ledger.
- **Hosting:** the same Docker Compose stack, on a cloud server, with managed PostgreSQL and the same backup scheme.

## 11. Languages and accessibility

- Every user-facing string is translatable from day one. Product names are stored per language.
- Right-to-left scripts are supported in both till and back office.
- Numbers, dates, and currency are formatted per locale.
- Receipts print in the store's configured language.
- The till meets basic accessibility: readable at a distance, high contrast, usable by keyboard alone.

## 12. Phases

Each phase ends with something usable and a test suite that proves its guarantees. Later phases never require reworking earlier ones.

| # | Phase | Delivers | Done when |
|---|---|---|---|
| 1 | **Foundation** | Project skeleton, Docker stack, database and migrations, users, roles, permissions, login, audit log, products, barcodes, categories, prices, tax classes, stock ledger and balances, CSV import, backups | A manager can log in, import a product list, set prices, and see stock; backup and restore are proven |
| 2 | **Checkout** | Till screen, scanning, weight barcodes, baskets, suspend/resume, payments (cash, recorded card, split), receipts, returns, shifts, cash reconciliation, Z report, manual-sale fallback | **The shop can trade on it.** A full day of trading can be run and reconciled |
| 3 | **Pricing** | Scheduled prices, promotions engine, member prices, markdowns, shelf-label report, loyalty, gift cards and store credit | Promotions apply correctly and explainably on the receipt |
| 4 | **Supply** | Suppliers, purchase orders, reorder suggestions, goods-in, batches, expiry, waste, stock counts, returns to supplier | Stock can be run end-to-end from order to sale to count |
| 5 | **Insight** | Summary tables, all reports in §7.12, CSV exports, load tests at the §8.1 targets | **Complete single-store system** |
| 6 | **Scale-out** | Central database, multi-store, stock transfers, read replica, till agents with offline mode (§5.4) | A till keeps selling with the server unreachable and syncs safely afterwards |
| 7 | **Online** | Web shop, payment provider integration, online orders, card terminal integration | A customer can order and pay online against live stock |

## 13. Left to the builder

- Internal code structure, module boundaries, naming.
- Database schema detail beyond what §6 and §7 require.
- Exact API routes and payload shapes (but the API must be documented, via FastAPI's OpenAPI output).
- Till screen layout details, within §7.4.
- Which charting library the reports use.
- Whether stock valuation method becomes configurable (weighted average is the default and only method required).
- How the worker schedules jobs.
- CI provider.

## 14. Open questions for the owner

These change what gets built; each has a default that the build proceeds with until answered.

1. **Country.** Decides tax rules, tax-inclusive or exclusive prices, receipt contents, and whether a certified fiscal device or tax-authority reporting is legally required. *Default: tax-inclusive prices, plain receipt, no fiscal device.*
2. **Languages** the staff and receipts need. *Default: English, with the translation system and right-to-left support in place.*
3. **Currency.** *Default: configurable; built and tested with 0, 2, and 3 decimal places.*
4. **Hardware:** scanner, receipt printer, cash drawer, and scale models, if already owned. *Default: the common types in §7.4.*
5. **Size of the first store:** number of tills and products. Doesn't change the design; changes the server machine recommended.
6. **Is the shop trading today on another system?** If so, what has to come across at go-live: opening stock and batches, loyalty members and their points, open purchase orders, past sales (needed for "same period last year" reports)? Each needs an import that enters the stock and points ledgers as proper opening movements, and go-live may need a period of running both systems side by side. *Default: no previous system; products by CSV import; opening stock entered as a counted stock take on day one.*
7. **Is there a go-live date?** With a fixed date, phase 2 (the shop can trade) becomes the critical path and anything in phase 1 that checkout doesn't need moves later. *Default: no fixed date; phases built in order.*
