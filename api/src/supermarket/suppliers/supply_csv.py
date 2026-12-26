"""Supplier products, stock levels and expiry tracking as one CSV: checked as a whole, applied
as one batch, and exported in the same shape.

A row names a product and, if it has supplier columns, a supplier. An absent column or an empty
cell changes nothing; a product's levels and expiry tracking may stand on any of its rows. The
rules are those of the single edits (suppliers/service.py), judged on what the whole file leaves
behind: two products may swap case barcodes, or a product its preferred supplier, in one file.
"""

import csv
import hashlib
import io
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row, and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.audit.models import AuditLog
from supermarket.auth.permissions import Permission
from supermarket.catalogue.barcodes import display_barcode
from supermarket.catalogue.csv_io import ErrorList, RowError, escape_cell, read_table
from supermarket.catalogue.models import Product
from supermarket.catalogue.service import product_snapshot
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.core.money import InvalidAmount, format_amount, parse_amount
from supermarket.pricing.models import TaxClass
from supermarket.pricing.price_lists import audited_filename, lock_batch
from supermarket.stores.models import Store
from supermarket.stores.service import get_store
from supermarket.suppliers import service
from supermarket.suppliers.models import ProductStockLevel, Supplier, SupplierProduct
from supermarket.suppliers.service import CaseUse, PreferredRefused

MAX_ROWS = 100_000
READ_CHUNK = 5000
WRITE_CHUNK = 2000  # products
EXPORT_CHUNK = 2000
COLUMNS = (
    "sku",
    "supplier_code",
    "supplier_sku",
    "pack_size",
    "pack_cost",
    "case_barcode",
    "preferred",
    "min_level",
    "reorder_level",
    "track_expiry",
)
SUPPLIER_COLUMNS = ("supplier_sku", "pack_size", "pack_cost", "case_barcode", "preferred")
LEVEL_COLUMNS = ("min_level", "reorder_level")
COLUMN_PERMISSIONS = {
    "pack_cost": Permission.COSTS_VIEW,
    "track_expiry": Permission.CATALOGUE_EDIT,
}
YES_NO = {"yes": True, "no": False}
TRACK = {"yes": True, "no": False, "inherit": None}
_TRACK_CELL = {value: cell for cell, value in TRACK.items()}


@dataclass(frozen=True)
class SupplyCheck:
    """What applying the file would change; the counts are 0 while it has errors."""

    rows: int
    errors: list[RowError]
    offers_added: int  # supplier products
    offers_changed: int  # with those that stop being preferred
    levels_changed: int  # products
    expiry_changed: int  # products


@dataclass(frozen=True)
class SupplyImportResult:
    batch_id: UUID
    rows: int
    offers_added: int
    offers_changed: int
    levels_changed: int
    expiry_changed: int
    # When it was first recorded, if this request was a repeat and recorded nothing new.
    replayed_at: datetime | None = None


@dataclass
class OfferRow:
    """A file row that names a supplier. `after` is the supplier row it leaves behind."""

    line: int
    product_id: UUID
    supplier_id: UUID
    current: Row[Any] | None
    after: dict[str, Any]
    preferred: bool | None = None
    pack_size_known: bool = True


@dataclass
class Plan:
    """Only what changes, by product."""

    offers: dict[UUID, list[tuple[dict[str, Any] | None, dict[str, Any]]]] = field(
        default_factory=dict
    )
    levels: dict[UUID, tuple[dict[str, Any], dict[str, Any]]] = field(default_factory=dict)
    expiry: dict[UUID, bool | None] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        offers = [before for changes in self.offers.values() for before, _ in changes]
        added = sum(1 for before in offers if before is None)
        return {
            "offers_added": added,
            "offers_changed": len(offers) - added,
            "levels_changed": len(self.levels),
            "expiry_changed": len(self.expiry),
        }


def _store(ctx: Ctx) -> Store:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required", code="store_required")
    return get_store(ctx.session, ctx.store_id)


def _chunks[T](items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


# ---- cells -----------------------------------------------------------------------------------


def _whole_number(cell: str, code: str) -> int:
    try:
        return parse_amount(cell, 0)
    except InvalidAmount as exc:
        raise ValidationFailed("Not a whole number of zero or more", code=code) from exc


def _pack_size(cell: str) -> int:
    size = _whole_number(cell, "pack_size_invalid")
    service.check_pack_size(size)
    return size


def _pack_cost(cell: str, exponent: int) -> int:
    try:
        cost = parse_amount(cell, exponent)
    except InvalidAmount as exc:
        raise ValidationFailed("Invalid pack cost", code="pack_cost_invalid") from exc
    service.check_pack_cost(cost)
    return cost


def _choice(cell: str, choices: dict[str, bool | None]) -> bool | None:
    if cell.lower() not in choices:
        raise ValidationFailed(f"Must be one of {', '.join(choices)}", code="invalid_value")
    return choices[cell.lower()]


# ---- the plan --------------------------------------------------------------------------------


class _Planner:
    """Reads the file against the database. Statements depend on chunks, never on rows."""

    def __init__(self, ctx: Ctx, data: bytes, *, lock: bool) -> None:
        self.ctx = ctx
        self.session = ctx.session
        self.lock = lock  # hold the suppliers' rows: the plan is about to be written
        self.store = _store(ctx)
        self.errors = ErrorList()
        self.plan = Plan()
        forbidden = {
            column: f"This column needs {permission}"
            for column, permission in COLUMN_PERMISSIONS.items()
            if permission not in ctx.permissions
        }
        self.rows, self.count = read_table(
            data,
            self.errors,
            columns=COLUMNS,
            required=("sku",),
            max_rows=MAX_ROWS,
            forbidden=forbidden,
        )
        # product id -> column -> (value, line); a refused cell leaves its product in `unclear`
        self.given: dict[UUID, dict[str, tuple[Any, int]]] = {}
        self.unclear: set[UUID] = set()
        self.offers: dict[UUID, list[OfferRow]] = {}

    def run(self) -> tuple[SupplyCheck, Plan]:
        self._load_products()
        self._load_suppliers()
        self._load_offers()
        for line, values in self.rows:
            self._read_row(line, values)
        for product_id in self.offers:
            self._judge_preferred(product_id)
        self._judge_case_barcodes()
        self._judge_levels()
        if self.errors.total:
            self.plan = Plan()
        errors = sorted(self.errors.items, key=lambda e: e.line)
        return SupplyCheck(self.count, errors, **self.plan.counts()), self.plan

    # -- what the database holds

    def _load_products(self) -> None:
        self.products: dict[str, Row[Any]] = {}
        wanted = sorted({values["sku"].lower() for _, values in self.rows if values["sku"]})
        for chunk in _chunks(wanted, READ_CHUNK):
            for product in self.session.execute(
                select(Product.id, Product.sku, Product.track_expiry).where(
                    func.lower(Product.sku).in_(chunk)
                )
            ):
                self.products[product.sku.lower()] = product

    def _load_suppliers(self) -> None:
        self.suppliers: dict[str, Row[Any]] = {}
        cells = {values.get("supplier_code", "") for _, values in self.rows}
        wanted = sorted({c.upper() for c in cells if service.is_supplier_code(c)})
        for chunk in _chunks(wanted, READ_CHUNK):
            stmt = (
                select(Supplier.id, Supplier.code, Supplier.active)
                .where(Supplier.code.in_(chunk))
                .order_by(Supplier.id)
            )
            if self.lock:
                stmt = stmt.with_for_update(read=True)
            for supplier in self.session.execute(stmt):
                self.suppliers[supplier.code] = supplier
        self.active = {s.id: s.active for s in self.suppliers.values()}

    def _load_offers(self) -> None:
        self.stored: dict[UUID, dict[UUID, Row[Any]]] = {}
        wanted = sorted(
            {
                self.products[values["sku"].lower()].id
                for _, values in self.rows
                if values.get("supplier_code") and values["sku"].lower() in self.products
            }
        )
        t = SupplierProduct.__table__
        for chunk in _chunks(wanted, READ_CHUNK):
            for row in self.session.execute(select(t).where(t.c.product_id.in_(chunk))):
                self.stored.setdefault(row.product_id, {})[row.supplier_id] = row

    # -- the rows

    def _cell[T](
        self, line: int, values: dict[str, str], column: str, read: Callable[[str], T]
    ) -> tuple[bool, T | None]:
        """(whether the cell gives a value, the value). A refused cell gives none."""
        cell = values.get(column)
        if not cell:
            return False, None
        try:
            return True, read(cell)
        except ValidationFailed as exc:
            self.errors.add(line, column, exc.code, exc.message)
            return False, None

    def _read_row(self, line: int, values: dict[str, str]) -> None:
        sku = values["sku"]
        product = self.products.get(sku.lower())
        if not sku:
            self.errors.add(line, "sku", "required", "sku is required")
        elif product is None:
            self.errors.add(line, "sku", "unknown_sku", f"Unknown SKU {sku[:40]!r}")
        product_id = product.id if product is not None else None
        self._read_offer(line, values, product_id)
        for column in LEVEL_COLUMNS:
            self._read_shared(
                line, values, column, product_id, lambda c: _whole_number(c, "quantity_invalid")
            )
        self._read_shared(
            line, values, "track_expiry", product_id, lambda cell: _choice(cell, TRACK)
        )

    def _read_shared(
        self,
        line: int,
        values: dict[str, str],
        column: str,
        product_id: UUID | None,
        read: Callable[[str], Any],
    ) -> None:
        """A cell about the product itself, which may be repeated on its other rows."""
        has, value = self._cell(line, values, column, read)
        if product_id is None:
            return
        if not has:
            if values.get(column):
                self.unclear.add(product_id)
            return
        first, first_line = self.given.setdefault(product_id, {}).setdefault(column, (value, line))
        if first != value:
            message = f"Not the value on line {first_line}"
            self.errors.add(line, column, "conflicting_values", message)

    def _read_offer(self, line: int, values: dict[str, str], product_id: UUID | None) -> None:
        code = values.get("supplier_code", "")
        if not code:
            if any(values.get(column) for column in SUPPLIER_COLUMNS):
                message = "The supplier columns need a supplier_code"
                self.errors.add(line, "supplier_code", "required", message)
            return
        supplier = self.suppliers.get(code.upper()) if service.is_supplier_code(code) else None
        if supplier is None:
            message = f"Unknown supplier {code[:40]!r}"
            self.errors.add(line, "supplier_code", "unknown_supplier", message)
        exponent = self.store.currency_exponent
        cells = {
            "supplier_sku": self._cell(line, values, "supplier_sku", service.clean_supplier_sku),
            "pack_size": self._cell(line, values, "pack_size", _pack_size),
            "pack_cost_minor": self._cell(
                line, values, "pack_cost", lambda cell: _pack_cost(cell, exponent)
            ),
            "case_barcode": self._cell(line, values, "case_barcode", service.normalised_case),
        }
        _, preferred = self._cell(line, values, "preferred", lambda c: _choice(c, YES_NO))
        if product_id is None or supplier is None:
            return
        earlier = self.offers.setdefault(product_id, [])
        for row in earlier:
            if row.supplier_id == supplier.id:
                message = f"Same product and supplier as line {row.line}"
                self.errors.add(line, "supplier_code", "duplicate_supplier_row", message)
                return
        current = self.stored.get(product_id, {}).get(supplier.id)
        after = (
            service.offer_snapshot(current)
            if current is not None
            else {
                "supplier_id": supplier.id,
                "supplier_sku": None,
                "pack_size": None,
                "pack_cost_minor": None,
                "case_barcode": None,
                "is_preferred": False,
            }
        )
        after |= {name: value for name, (has, value) in cells.items() if has}
        row = OfferRow(line, product_id, supplier.id, current, after, preferred)
        earlier.append(row)
        size = after["pack_size"]
        row.pack_size_known = size is not None
        if size is None:
            if not values.get("pack_size"):  # else it was refused above
                message = "A supplier's new product needs a pack size"
                self.errors.add(line, "pack_size", "required", message)
        elif (
            service.changes_known_cost(current, size)
            and Permission.COSTS_VIEW not in self.ctx.permissions
        ):
            message = "Changing the pack size of a known cost needs costs.view"
            self.errors.add(line, "pack_size", "forbidden_pack_size", message)

    # -- the rules, on what the whole file leaves behind

    def _judge_preferred(self, product_id: UUID) -> None:
        """Settles which supplier is preferred, and notes every supplier row that changes."""
        rows = self.offers[product_id]
        stored = self.stored.get(product_id, {})
        try:
            chosen = service.final_preferred(
                {supplier_id: row.is_preferred for supplier_id, row in stored.items()},
                [(row.supplier_id, row.preferred) for row in rows],
                self.active.__getitem__,
            )
        except PreferredRefused as exc:
            line = next(row.line for row in rows if row.supplier_id == exc.supplier_id)
            message = {
                "two_preferred": "Another supplier of the product is preferred in this file",
                "supplier_inactive": "An inactive supplier cannot be preferred",
            }[exc.reason]
            self.errors.add(line, "preferred", exc.reason, message)
            return
        after = {row.supplier_id: row.after for row in rows}
        for supplier_id, other in stored.items():
            if other.is_preferred and supplier_id not in after:
                after[supplier_id] = service.offer_snapshot(other)
        changes = []
        for supplier_id, values in after.items():
            values["is_preferred"] = supplier_id == chosen
            current = stored.get(supplier_id)
            before = service.offer_snapshot(current) if current is not None else None
            if before != values:
                changes.append((before, values))
        if changes:
            self.plan.offers[product_id] = changes

    def _judge_case_barcodes(self) -> None:
        rows: list[OfferRow] = []
        uses: list[CaseUse] = []
        for offers in self.offers.values():
            for row in offers:
                code, size = row.after["case_barcode"], row.after["pack_size"]
                now = row.current
                if code is None or not row.pack_size_known:
                    continue
                if now is not None and (now.case_barcode, now.pack_size) == (code, size):
                    continue  # stays as it is: a holder like any other
                current = now.case_barcode if now is not None else None
                rows.append(row)
                uses.append(CaseUse(row.supplier_id, row.product_id, code, size, current))
        problems = service.case_barcode_problems(self.session, uses)
        for row, problem in zip(rows, problems, strict=True):
            if problem is None:
                continue
            if problem.get("reason") == "pack_size":
                message = "The product's other suppliers record this case with another pack size"
                self.errors.add(row.line, "case_barcode", "case_pack_size", message)
            else:
                message = f"The code is already in use ({problem['kind']})"
                self.errors.add(row.line, "case_barcode", "code_in_use", message)

    def _judge_levels(self) -> None:
        by_id = {product.id: product for product in self.products.values()}
        wanted = sorted(p for p, given in self.given.items() if given.keys() & set(LEVEL_COLUMNS))
        stored: dict[UUID, Row[Any]] = {}
        t = ProductStockLevel.__table__
        for chunk in _chunks(wanted, READ_CHUNK):
            for row in self.session.execute(
                select(t).where(t.c.store_id == self.store.id, t.c.product_id.in_(chunk))
            ):
                stored[row.product_id] = row
        for product_id, given in self.given.items():
            if "track_expiry" in given:
                track = given["track_expiry"][0]
                if track is not by_id[product_id].track_expiry:
                    self.plan.expiry[product_id] = track
            lines = [given[column][1] for column in LEVEL_COLUMNS if column in given]
            if not lines or product_id in self.unclear:
                continue
            before = service.level_values(stored.get(product_id))
            after = before | {c: given[c][0] for c in LEVEL_COLUMNS if c in given}
            missing = [column for column in LEVEL_COLUMNS if after[column] is None]
            if missing:
                message = "Give both levels the first time"
                self.errors.add(max(lines), missing[0], "required", message)
                continue
            try:
                service.check_levels(after["min_level"], after["reorder_level"])
            except ValidationFailed as exc:
                column = "reorder_level" if "reorder_level" in given else "min_level"
                self.errors.add(given[column][1], column, exc.code, exc.message)
                continue
            if after != before:
                self.plan.levels[product_id] = (before, after)


# ---- check and apply -------------------------------------------------------------------------


def check_supply(ctx: Ctx, data: bytes) -> SupplyCheck:
    """Validate every row against the database; writes nothing."""
    return _Planner(ctx, data, lock=False).run()[0]


def _replay(ctx: Ctx, batch_id: UUID, sha256: str, expected_rows: int) -> SupplyImportResult | None:
    """The stored result if this batch was already applied; None if it has not been."""
    entry = ctx.session.execute(
        select(AuditLog.after, AuditLog.store_id, AuditLog.occurred_at).where(
            AuditLog.action == "supply.imported",
            AuditLog.entity_type == "supply_import",
            AuditLog.entity_id == str(batch_id),
        )
    ).first()
    if entry is None:
        return None
    done = entry.after
    asked = (ctx.store_id, sha256, expected_rows)
    if (entry.store_id, done["sha256"], done["rows"]) != asked:
        raise Conflict("This batch id was used for another file", code="idempotency_conflict")
    counts = {name: done[name] for name in Plan().counts()}
    return SupplyImportResult(
        batch_id=batch_id, rows=done["rows"], **counts, replayed_at=entry.occurred_at
    )


def apply_supply(
    ctx: Ctx, data: bytes, *, batch_id: UUID, expected_rows: int, filename: str = ""
) -> SupplyImportResult:
    """Write every row as one batch, or nothing at all. The client names the batch, so a
    request repeated after an unknown outcome returns the first result.

    Locks: the batch, the whole supply lock (no edit runs beside the import), the suppliers
    named by id, and last the products whose expiry tracking changes, by id (`_write`)."""
    lock_batch(ctx.session, "supply-import", batch_id)
    sha256 = hashlib.sha256(data).hexdigest()
    if replay := _replay(ctx, batch_id, sha256, expected_rows):
        return replay
    service.lock_all_supply(ctx.session)
    check, plan = _Planner(ctx, data, lock=True).run()
    if check.errors:
        raise ValidationFailed(
            "The file has errors; nothing was imported",
            code="supply_import_invalid",
            details={"rows": check.rows, "errors": [asdict(e) for e in check.errors]},
        )
    if check.rows != expected_rows:
        raise Conflict(
            "The file is not the one that was checked; check it again",
            code="supply_import_changed",
            details={"rows": check.rows},
        )
    with ctx.session.begin_nested():
        _write(ctx, plan, batch_id)
        audit.record(
            ctx,
            action="supply.imported",
            entity_type="supply_import",
            entity_id=batch_id,
            after={
                "batch_id": batch_id,
                "rows": check.rows,
                "sha256": sha256,
                "filename": audited_filename(filename),
            }
            | plan.counts(),
        )
    return SupplyImportResult(batch_id=batch_id, rows=check.rows, **plan.counts())


def _write(ctx: Ctx, plan: Plan, batch_id: UUID) -> None:
    """Supplier rows and levels first: they take only the foreign keys' locks on products, so
    tills go on selling. The products whose expiry tracking changes are locked last, so that
    tills wait for them as briefly as possible (R22)."""
    products = sorted(plan.offers.keys() | plan.levels.keys())
    for chunk in _chunks(products, WRITE_CHUNK):
        _write_offers_and_levels(ctx, plan, chunk, batch_id)
    if plan.expiry:
        _write_expiry(ctx, plan.expiry, batch_id)
    ctx.session.expire_all()  # Core writes bypassed the ORM; drop anything cached


def _entry(
    ctx: Ctx, batch_id: UUID, action: str, product_id: UUID, before: dict | None, after: dict
) -> dict[str, Any]:
    return audit.entry_values(
        ctx,
        action=action,
        entity_type="product",
        entity_id=product_id,
        before=before,
        after=after | {"batch_id": batch_id},
    )


def _write_offers_and_levels(ctx: Ctx, plan: Plan, chunk: Sequence[UUID], batch_id: UUID) -> None:
    session = ctx.session
    now = ctx.clock.now()
    trail: list[dict[str, Any]] = []
    offers: list[dict[str, Any]] = []
    losing: list[UUID] = []
    levels: list[dict[str, Any]] = []
    for product_id in chunk:
        for before, after in plan.offers.get(product_id, ()):
            offers.append({"product_id": product_id, "updated_at": now} | after)
            if before is not None and before["is_preferred"] and not after["is_preferred"]:
                losing.append(product_id)
            action = "supplier_product.updated" if before else "supplier_product.added"
            trail.append(_entry(ctx, batch_id, action, product_id, before, after))
        if product_id in plan.levels:
            before, after = plan.levels[product_id]
            levels.append({"store_id": ctx.store_id, "product_id": product_id} | after)
            action = "product.levels_updated"
            trail.append(_entry(ctx, batch_id, action, product_id, before, after))
    if losing:  # first: only one supplier of a product may be preferred at a time
        s = SupplierProduct.__table__
        session.execute(
            update(s).where(s.c.product_id.in_(losing), s.c.is_preferred).values(is_preferred=False)
        )
    _upsert(session, SupplierProduct.__table__, offers)
    _upsert(session, ProductStockLevel.__table__, levels)
    audit.record_many(ctx, trail)


def _write_expiry(ctx: Ctx, expiry: dict[UUID, bool | None], batch_id: UUID) -> None:
    """In product id order, as sales lock them. The first pass may already hold the foreign
    keys' lock on some of these products; the catalogue import, which locks many products
    exclusively, is kept out by the supply lock (R24)."""
    session = ctx.session
    now = ctx.clock.now()
    rows = session.execute(select(TaxClass.id, TaxClass.code))
    tax_codes = {row.id: row.code for row in rows}
    p = Product.__table__.c
    for chunk in _chunks(sorted(expiry), WRITE_CHUNK):
        # read again under the lock: the catalogue may have changed the product since the check
        locked = session.execute(
            select(Product.__table__)
            .where(p.id.in_(chunk))
            .order_by(p.id)
            .with_for_update(key_share=True)
        ).all()
        trail: list[dict[str, Any]] = []
        changed: dict[bool | None, list[UUID]] = {}
        for product in locked:
            track = expiry[product.id]
            if product.track_expiry is track:
                continue
            changed.setdefault(track, []).append(product.id)
            before = product_snapshot(
                sku=product.sku,
                name=product.name,
                brand=product.brand,
                plu=product.plu,
                category_id=product.category_id,
                unit_type=product.unit_type,
                tax_class_code=tax_codes[product.tax_class_id],
                status=product.status,
                track_expiry=product.track_expiry,
            )
            after = before | {"track_expiry": track}
            trail.append(_entry(ctx, batch_id, "product.updated", product.id, before, after))
        for track, ids in changed.items():
            session.execute(
                update(Product.__table__)
                .where(p.id.in_(ids))
                .values(track_expiry=track, updated_at=now)
            )
        audit.record_many(ctx, trail)


def _upsert(session: Session, table: Any, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    stmt = insert(table)
    keys = [column.name for column in table.primary_key]
    values = {name: stmt.excluded[name] for name in rows[0] if name not in keys}
    session.execute(stmt.on_conflict_do_update(index_elements=keys, set_=values), rows)


# ---- export ----------------------------------------------------------------------------------


def export_columns(ctx: Ctx) -> list[str]:
    """Without the columns the user could not import back."""
    return [
        column
        for column in COLUMNS
        if column not in COLUMN_PERMISSIONS or COLUMN_PERMISSIONS[column] in ctx.permissions
    ]


def export_supply(
    session: Session, *, store_id: UUID, currency_exponent: int, columns: Sequence[str]
) -> Iterator[str]:
    """The file in parts, read from one statement (so from one moment) as it is sent: a row per
    product and supplier, and one for a product that only has stock levels."""
    s, level = SupplierProduct, ProductStockLevel
    stmt = (
        select(
            Product.sku,
            Product.track_expiry,
            Supplier.code,
            Supplier.active,
            s.supplier_sku,
            s.pack_size,
            s.pack_cost_minor,
            s.case_barcode,
            s.is_preferred,
            level.min_level,
            level.reorder_level,
        )
        .select_from(Product)
        .outerjoin(s, s.product_id == Product.id)
        .outerjoin(Supplier, Supplier.id == s.supplier_id)
        .outerjoin(level, and_(level.product_id == Product.id, level.store_id == store_id))
        .where(or_(s.product_id.is_not(None), level.product_id.is_not(None)))
        .order_by(func.lower(Product.sku), Product.id, Supplier.code)
        .execution_options(yield_per=EXPORT_CHUNK)
    )

    def text(value: object) -> str:
        return "" if value is None else str(value)

    def cells(row: Row[Any]) -> dict[str, str]:
        if row.code is None:
            preferred = ""
        elif row.is_preferred:
            # a stored choice of an inactive supplier: "yes" would be refused, "no" would drop it
            preferred = "yes" if row.active else ""
        else:
            preferred = "no"
        cost = row.pack_cost_minor
        return {
            "sku": row.sku,
            "supplier_code": text(row.code),
            "supplier_sku": text(row.supplier_sku),
            "pack_size": text(row.pack_size),
            "pack_cost": "" if cost is None else format_amount(cost, currency_exponent),
            "case_barcode": display_barcode(row.case_barcode) if row.case_barcode else "",
            "preferred": preferred,
            "min_level": text(row.min_level),
            "reorder_level": text(row.reorder_level),
            "track_expiry": _TRACK_CELL[row.track_expiry],
        }

    def lines(rows: Sequence[Sequence[str]]) -> str:
        out = io.StringIO()
        csv.writer(out, lineterminator="\r\n").writerows(rows)
        return out.getvalue()

    yield "\ufeff" + lines([columns])  # the BOM tells Excel the file is UTF-8
    for part in session.execute(stmt).partitions():
        found = [cells(row) for row in part]
        yield lines([[escape_cell(row[column]) for column in columns] for row in found])
