from uuid import UUID

from sqlalchemy.orm import Session

from supermarket.auth import service as auth
from supermarket.auth.models import User
from supermarket.core.clock import Clock
from supermarket.core.context import Actor, Ctx
from supermarket.core.ids import uuid7
from supermarket.stores import service as stores
from supermarket.stores.models import Store


def system_ctx(db: Session, clock: Clock, store_id: UUID | None = None) -> Ctx:
    return Ctx(session=db, clock=clock, actor=Actor(None, "test", "cli"), store_id=store_id)


def make_store(db: Session, clock: Clock, **overrides) -> Store:
    params = {
        "code": "MAIN",
        "name": "Main Store",
        "timezone": "Asia/Baghdad",
        "currency_code": "USD",
        "currency_exponent": 2,
        "prices_include_tax": True,
    } | overrides
    return stores.create_store(system_ctx(db, clock), **params)


def make_user(
    db: Session,
    clock: Clock,
    store: Store,
    *,
    role_code: str = "manager",
    username: str | None = None,
    password: str = "correct horse battery",
) -> User:
    return auth.create_user(
        system_ctx(db, clock, store.id),
        username=username or f"user-{uuid7().hex[-8:]}",
        display_name="Test User",
        password=password,
        role_code=role_code,
    )
