from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.models import Role, RolePermission, User
from supermarket.auth.passwords import hash_password, validate_password_policy
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, ValidationFailed
from supermarket.stores import service as stores
from supermarket.stores.models import Store


def permissions_for_role(session: Session, role_code: str) -> frozenset[str]:
    rows = session.execute(
        select(RolePermission.permission).where(RolePermission.role_code == role_code)
    )
    return frozenset(rows.scalars())


def _username_taken() -> Conflict:
    return Conflict("Username is already taken", code="username_taken")


def create_user(
    ctx: Ctx, *, username: str, display_name: str, password: str, role_code: str
) -> User:
    if ctx.store_id is None:
        raise ValidationFailed("A store is required to create a user", code="store_required")
    session = ctx.session
    username = username.strip().lower()
    if not username:
        raise ValidationFailed("Username is required", code="invalid_username")
    validate_password_policy(password, username=username)
    if session.get(Role, role_code) is None:
        raise ValidationFailed(
            f"Unknown role: {role_code}", code="unknown_role", details={"role_code": role_code}
        )
    if session.execute(select(User.id).where(User.username == username)).first() is not None:
        raise _username_taken()
    user = User(
        store_id=ctx.store_id,
        username=username,
        display_name=display_name,
        password_hash=hash_password(password),
        role_code=role_code,
        password_changed_at=ctx.clock.now(),
    )
    try:
        with session.begin_nested():
            session.add(user)
            session.flush()
    except IntegrityError as exc:  # lost a race with a concurrent insert
        raise _username_taken() from exc
    audit.record(
        ctx,
        action="user.created",
        entity_type="user",
        entity_id=user.id,
        after={
            "username": username,
            "display_name": display_name,
            "role_code": role_code,
            "is_active": True,
        },
    )
    return user


def bootstrap(
    ctx: Ctx, *, store: dict, admin_username: str, admin_display_name: str, admin_password: str
) -> tuple[Store, User]:
    if ctx.session.execute(select(func.count()).select_from(Store)).scalar_one() > 0:
        raise Conflict("The system is already initialised", code="already_initialised")
    # Validate everything that can fail on input before writing anything.
    username = admin_username.strip().lower()
    if not username:
        raise ValidationFailed("Username is required", code="invalid_username")
    validate_password_policy(admin_password, username=username)
    stores.validate_timezone(store["timezone"])
    new_store = stores.create_store(ctx, **store)
    scoped = Ctx(
        session=ctx.session,
        clock=ctx.clock,
        actor=ctx.actor,
        store_id=new_store.id,
        permissions=ctx.permissions,
    )
    admin = create_user(
        scoped,
        username=admin_username,
        display_name=admin_display_name,
        password=admin_password,
        role_code="admin",
    )
    return new_store, admin
