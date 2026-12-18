from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.money import InvalidAmount
from supermarket.pricing.models import TaxClass, TaxRate
from supermarket.pricing.rules import RateRow, parse_percent_bp, rate_at

PAST_TOLERANCE = timedelta(seconds=1)


def _parse_rate(rate_percent: str) -> int:
    try:
        return parse_percent_bp(rate_percent)
    except InvalidAmount as exc:
        raise ValidationFailed(
            "Rate must be a percentage from 0 to 100 with at most 2 decimals", code="invalid_rate"
        ) from exc


def _add_rate(ctx: Ctx, tax_class: TaxClass, rate_bp: int, effective_from: datetime) -> TaxRate:
    rate = TaxRate(
        tax_class_id=tax_class.id,
        rate_bp=rate_bp,
        effective_from=effective_from,
        created_by=ctx.actor.user_id,
        created_at=ctx.clock.now(),
    )
    ctx.session.add(rate)
    ctx.session.flush()
    audit.record(
        ctx,
        action="tax_rate.scheduled",
        entity_type="tax_class",
        entity_id=tax_class.id,
        after={"code": tax_class.code, "rate_bp": rate_bp, "effective_from": effective_from},
    )
    return rate


def create_tax_class(ctx: Ctx, *, code: str, name: str, rate_percent: str) -> TaxClass:
    rate_bp = _parse_rate(rate_percent)
    if ctx.session.scalar(select(TaxClass.id).where(TaxClass.code == code)) is not None:
        raise Conflict(f"Tax class {code} already exists", code="tax_class_exists")
    tax_class = TaxClass(code=code, name=name)
    ctx.session.add(tax_class)
    ctx.session.flush()
    audit.record(
        ctx,
        action="tax_class.created",
        entity_type="tax_class",
        entity_id=tax_class.id,
        after={"code": code, "name": name},
    )
    _add_rate(ctx, tax_class, rate_bp, ctx.clock.now())
    return tax_class


def get_tax_class(session: Session, code: str) -> TaxClass:
    tax_class = session.scalar(select(TaxClass).where(TaxClass.code == code))
    if tax_class is None:
        raise NotFound(f"Tax class {code} not found")
    return tax_class


def schedule_rate(
    ctx: Ctx, code: str, *, rate_percent: str, effective_from: datetime | None
) -> TaxRate:
    rate_bp = _parse_rate(rate_percent)
    now = ctx.clock.now()
    start = now if effective_from is None else effective_from
    if start < now - PAST_TOLERANCE:
        raise ValidationFailed("Effective date is in the past", code="effective_in_past")
    return _add_rate(ctx, get_tax_class(ctx.session, code), rate_bp, start)


def _rows(session: Session, tax_class_id: UUID) -> list[TaxRate]:
    return list(session.scalars(select(TaxRate).where(TaxRate.tax_class_id == tax_class_id)))


def current_rate_bp(session: Session, tax_class_id: UUID, at: datetime) -> int | None:
    rows = [
        RateRow(r.id, r.rate_bp, r.effective_from, r.created_at)
        for r in _rows(session, tax_class_id)
    ]
    return rate_at(rows, at)


def list_tax_classes(session: Session, at: datetime) -> list[dict]:
    out = []
    for tc in session.scalars(select(TaxClass).order_by(TaxClass.code)):
        rows = _rows(session, tc.id)
        current = rate_at(
            [RateRow(r.id, r.rate_bp, r.effective_from, r.created_at) for r in rows], at
        )
        scheduled = sorted(
            (r for r in rows if r.effective_from > at),
            key=lambda r: (r.effective_from, r.created_at, r.id),
        )
        out.append(
            {
                "code": tc.code,
                "name": tc.name,
                "current_rate_bp": current,
                "scheduled": [
                    {"rate_bp": r.rate_bp, "effective_from": r.effective_from} for r in scheduled
                ],
            }
        )
    return out
