import hashlib
import re
import secrets
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.models import UserSession
from supermarket.checkout.tills_models import Till, TillCounter
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed

_CODE = re.compile(r"^[A-Z0-9]{1,8}$")
RESERVED_CODE = "M"  # manual sale receipts are M-nnnnnn; a till coded M would collide


def _fields(t: Till) -> dict:
    return {"code": t.code, "name": t.name, "is_active": t.is_active}


def _require_store(ctx: Ctx) -> UUID:
    if ctx.store_id is None:
        raise NotFound("Till not found")
    return ctx.store_id


def get_till(ctx: Ctx, till_id: UUID) -> Till:
    till = ctx.session.get(Till, till_id)
    if till is None or till.store_id != ctx.store_id:
        raise NotFound("Till not found")
    return till


def list_tills(ctx: Ctx) -> list[Till]:
    stmt = select(Till).where(Till.store_id == _require_store(ctx)).order_by(Till.code)
    return list(ctx.session.execute(stmt).scalars())


def create_till(ctx: Ctx, *, code: str, name: str) -> Till:
    store_id = _require_store(ctx)
    if not _CODE.match(code):
        raise ValidationFailed("Invalid till code", code="till_code_invalid")
    if code == RESERVED_CODE:  # manual sales are numbered M-000001
        raise ValidationFailed("Till code M is reserved", code="till_code_reserved")
    exists = ctx.session.execute(
        select(Till.id).where(Till.store_id == store_id, Till.code == code)
    ).first()
    if exists:
        raise Conflict("Till code is already taken", code="till_code_taken")
    till = Till(store_id=store_id, code=code, name=name)
    ctx.session.add(till)
    ctx.session.flush()
    ctx.session.add(TillCounter(till_id=till.id))
    ctx.session.flush()
    audit.record(
        ctx, action="till.create", entity_type="till", entity_id=till.id, after=_fields(till)
    )
    return till


def update_till(
    ctx: Ctx, till_id: UUID, *, name: str | None = None, is_active: bool | None = None
) -> Till:
    till = get_till(ctx, till_id)
    before = _fields(till)
    if name is not None:
        till.name = name
    was_active = till.is_active
    if is_active is not None:
        till.is_active = is_active
    ctx.session.flush()
    if was_active and not till.is_active:
        # A deactivated till must not keep signed-in cashiers: close its open sessions.
        ctx.session.execute(
            update(UserSession)
            .where(UserSession.till_id == till.id, UserSession.revoked_at.is_(None))
            .values(revoked_at=ctx.clock.now())
        )
    audit.record(
        ctx,
        action="till.update",
        entity_type="till",
        entity_id=till.id,
        before=before,
        after=_fields(till),
    )
    return till


def hash_token(raw_token: str) -> bytes:
    return hashlib.sha256(raw_token.encode()).digest()


def register_device(ctx: Ctx, till_id: UUID) -> str:
    till = get_till(ctx, till_id)
    raw = secrets.token_urlsafe(32)
    replaced = till.device_token_hash is not None
    till.device_token_hash = hash_token(raw)
    till.device_registered_at = ctx.clock.now()
    ctx.session.flush()
    audit.record(
        ctx,
        action="till.register_device",
        entity_type="till",
        entity_id=till.id,
        after={"code": till.code, "replaced_device": replaced},
    )
    return raw


def till_for_device(session: Session, raw_token: str | None) -> Till | None:
    if not raw_token:
        return None
    return session.execute(
        select(Till).where(Till.device_token_hash == hash_token(raw_token), Till.is_active)
    ).scalar_one_or_none()
