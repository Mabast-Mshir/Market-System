import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from functools import cache
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.models import Role, RolePermission, User, UserSession
from supermarket.auth.passwords import hash_password, validate_password_policy, verify_password
from supermarket.auth.permissions import ADMIN_PERMISSIONS, ADMIN_ROLE, Permission
from supermarket.core.clock import Clock
from supermarket.core.context import Actor, Ctx
from supermarket.core.errors import (
    Conflict,
    NotAuthenticated,
    NotFound,
    PermissionDenied,
    ValidationFailed,
)
from supermarket.core.settings import Settings
from supermarket.stores import service as stores
from supermarket.stores.models import Store


def permissions_for_role(session: Session, role_code: str) -> frozenset[str]:
    rows = session.execute(
        select(RolePermission.permission).where(RolePermission.role_code == role_code)
    )
    return frozenset(rows.scalars())


def _lock_roles(session: Session, codes: set[str]) -> None:
    """Lock role rows (stable order) so permission edits and role assignments serialise."""
    if codes:
        session.execute(
            select(Role)
            .where(Role.code.in_(sorted(codes)))
            .order_by(Role.code)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()


def _actor_role(ctx: Ctx) -> str | None:
    return ctx.session.execute(
        select(User.role_code).where(User.id == ctx.actor.user_id)
    ).scalar_one_or_none()


def _is_signed_in_actor(ctx: Ctx) -> bool:
    """CLI bootstrap and worker contexts are not signed-in users and are exempt.

    A till session is a signed-in user too: it must not be a way round the R30 checks.
    """
    return ctx.actor.source in ("backoffice", "till") and ctx.actor.user_id is not None


def _refuse(role_code: str) -> PermissionDenied:
    return PermissionDenied(
        "This role or account has permissions you do not have",
        code="role_not_assignable",
        details={"role_code": role_code},
    )


def _ensure_assignable(ctx: Ctx, *role_codes: str) -> None:
    """A signed-in actor may only hand out, or act on accounts holding, roles no more
    powerful than their own. All roles involved (the actor's, the target's current role and
    any new role) are locked in ONE sorted call, then every one is checked.

    Without this, anyone granted users.manage could make themselves (or anyone) admin.
    """
    if not _is_signed_in_actor(ctx):
        return
    session = ctx.session
    actor_role = _actor_role(ctx)
    _lock_roles(session, set(role_codes) | ({actor_role} if actor_role else set()))
    own = permissions_for_role(session, actor_role) if actor_role else frozenset()
    for code in role_codes:
        if not permissions_for_role(session, code) <= own:
            raise _refuse(code)


def _ensure_role_editable(ctx: Ctx, role_code: str, wanted: set[str]) -> None:
    """R33: a signed-in actor may edit a role only if the role's current permissions and the
    new set are both within the actor's own (so no self-escalation, no stripping a higher role)."""
    if not _is_signed_in_actor(ctx):
        _lock_roles(ctx.session, {role_code})
        return
    session = ctx.session
    actor_role = _actor_role(ctx)
    _lock_roles(session, {role_code} | ({actor_role} if actor_role else set()))
    own = permissions_for_role(session, actor_role) if actor_role else frozenset()
    if not permissions_for_role(session, role_code) <= own or not wanted <= own:
        raise _refuse(role_code)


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
    _ensure_assignable(ctx, role_code)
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


@dataclass(frozen=True)
class LoginResult:
    ok: bool
    token: str | None = None
    user: User | None = None


LAST_SEEN_GRANULARITY = timedelta(seconds=60)


@cache
def _dummy_hash() -> str:
    return hash_password("dummy-password-for-timing")


def _hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def verify_or_dummy(hashed: str | None, secret: str) -> bool:
    """Verify against `hashed`, or run the same work against a dummy hash when there is none."""
    if hashed is None:
        verify_password(_dummy_hash(), secret)
        return False
    return verify_password(hashed, secret)


def register_attempt(
    session: Session,
    clock: Clock,
    *,
    max_failures: int,
    lockout_minutes: int,
    user: User,
    secret_ok: bool,
    reset_on_success: bool = True,
) -> bool:
    """Apply the lockout rules to one credential check on `user`; True if it may proceed.

    Shared by password login, PIN login and PIN approvals so they all feed one counter.
    The caller must commit the counters (never raise before they are flushed and committed).
    """
    now = clock.now()
    if user.locked_until is not None and user.locked_until > now:
        return False
    if user.locked_until is not None:  # lockout elapsed: start counting afresh
        user.locked_until = None
        user.failed_login_count = 0
    if not secret_ok:
        user.failed_login_count += 1
        if user.failed_login_count >= max_failures:
            user.locked_until = now + timedelta(minutes=lockout_minutes)
            audit.record(
                Ctx(
                    session=session,
                    clock=clock,
                    actor=Actor(user.id, user.username, "backoffice"),
                    store_id=user.store_id,
                ),
                action="auth.account_locked",
                entity_type="user",
                entity_id=user.id,
                after={"locked_until": user.locked_until},
            )
        session.flush()
        return False
    if not user.is_active:
        return False
    if reset_on_success:
        user.failed_login_count = 0
        user.locked_until = None
    return True


def new_session(
    session: Session, clock: Clock, settings: Settings, user: User, *, till_id: UUID | None = None
) -> str:
    now = clock.now()
    token = secrets.token_urlsafe(32)
    session.add(
        UserSession(
            token_hash=_hash_token(token),
            user_id=user.id,
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(hours=settings.session_absolute_hours),
            till_id=till_id,
        )
    )
    session.flush()
    return token


def login(
    session: Session, clock: Clock, settings: Settings, *, username: str, password: str
) -> LoginResult:
    """Check credentials. Never raises for bad ones; the caller must commit the counters."""
    user = session.execute(
        select(User).where(User.username == username.strip().lower()).with_for_update()
    ).scalar_one_or_none()
    if user is None:
        verify_password(_dummy_hash(), password)  # same work as a real check
        return LoginResult(ok=False)
    password_ok = verify_password(user.password_hash, password)
    if not register_attempt(
        session,
        clock,
        max_failures=settings.login_max_failures,
        lockout_minutes=settings.login_lockout_minutes,
        user=user,
        secret_ok=password_ok,
    ):
        return LoginResult(ok=False)
    return LoginResult(ok=True, token=new_session(session, clock, settings, user), user=user)


def _find_session(session: Session, token: str) -> UserSession | None:
    return session.execute(
        select(UserSession).where(UserSession.token_hash == _hash_token(token))
    ).scalar_one_or_none()


def idle_limit(session: Session, settings: Settings, found: UserSession, user: User) -> timedelta:
    """Till sessions lock after the store's till idle setting; others use session_idle_minutes."""
    if found.till_id is not None:
        from supermarket.checkout.settings_service import get_checkout_settings

        return timedelta(
            minutes=get_checkout_settings(session, user.store_id).till_idle_lock_minutes
        )
    return timedelta(minutes=settings.session_idle_minutes)


def authenticate_session(
    session: Session, clock: Clock, settings: Settings, token: str
) -> tuple[User, UserSession]:
    """Validate a session (revocation, both expiries, active user) without sliding it."""
    now = clock.now()
    found = _find_session(session, token)
    if found is None or found.revoked_at is not None or now >= found.expires_at:
        raise NotAuthenticated("Authentication required")
    user = session.get(User, found.user_id)
    if user is None or not user.is_active:
        raise NotAuthenticated("Authentication required")
    if now - found.last_seen_at > idle_limit(session, settings, found, user):
        raise NotAuthenticated("Authentication required")
    return user, found


def touch_session(session: Session, clock: Clock, found: UserSession) -> None:
    now = clock.now()
    if now - found.last_seen_at >= LAST_SEEN_GRANULARITY:
        found.last_seen_at = now
        session.flush()


def authenticate(
    session: Session, clock: Clock, settings: Settings, token: str, *, touch: bool = True
) -> User:
    """Return the session's user or raise NotAuthenticated.

    `touch=False` (background polls, R37d) authenticates and enforces both expiries but
    does not slide last_seen_at, so an idle screen that polls still times out.
    """
    user, found = authenticate_session(session, clock, settings, token)
    if touch:
        touch_session(session, clock, found)
    return user


def revoke_session(session: Session, clock: Clock, token: str) -> None:
    found = _find_session(session, token)
    if found is not None and found.revoked_at is None:
        found.revoked_at = clock.now()
        session.flush()


def revoke_user_sessions(session: Session, clock: Clock, user_id: UUID) -> int:
    result = session.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=clock.now())
    )
    return result.rowcount


def _user_snapshot(user: User) -> dict:
    return {
        "display_name": user.display_name,
        "role_code": user.role_code,
        "is_active": user.is_active,
        "locked_until": user.locked_until,
        "failed_login_count": user.failed_login_count,
    }


def _get_user(ctx: Ctx, user_id: UUID) -> User:
    user = ctx.session.execute(
        select(User)
        .where(User.id == user_id, User.store_id == ctx.store_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if user is None:
        raise NotFound("User not found", code="user_not_found")
    return user


def is_locked(user: User, now) -> bool:
    return user.locked_until is not None and user.locked_until > now


def list_users(ctx: Ctx) -> list[User]:
    return list(
        ctx.session.execute(
            select(User).where(User.store_id == ctx.store_id).order_by(User.username)
        ).scalars()
    )


def _lock_active_admins(session: Session) -> list[UUID]:
    """Lock every active admin in a stable order, so concurrent changes serialise.

    Always taken before the target user's row lock, so two updates cannot deadlock.
    """
    return list(
        session.execute(
            select(User.id)
            .where(User.role_code == "admin", User.is_active.is_(True))
            .order_by(User.id)
            .with_for_update()
        ).scalars()
    )


def update_user(
    ctx: Ctx,
    user_id: UUID,
    *,
    display_name: str | None = None,
    role_code: str | None = None,
    is_active: bool | None = None,
    unlock: bool = False,
) -> User:
    session = ctx.session
    active_admins = _lock_active_admins(session)
    user = _get_user(ctx, user_id)
    before = _user_snapshot(user)
    if role_code is not None and session.get(Role, role_code) is None:
        raise ValidationFailed(
            f"Unknown role: {role_code}", code="unknown_role", details={"role_code": role_code}
        )
    # R32: neither the target's current role nor the new role may outrank the actor.
    changing_role = role_code is not None and role_code != user.role_code
    _ensure_assignable(ctx, user.role_code, *([role_code] if changing_role and role_code else []))
    if is_active is False and user.is_active and user.id == ctx.actor.user_id:
        raise ValidationFailed("You cannot deactivate yourself", code="cannot_deactivate_self")
    leaving_admin = user.role_code == "admin" and user.is_active
    demoting = role_code is not None and role_code != "admin"
    deactivating = is_active is False
    if (
        leaving_admin
        and (demoting or deactivating)
        and not any(a != user.id for a in active_admins)
    ):
        raise ValidationFailed(
            "The last active administrator cannot be demoted or deactivated", code="last_admin"
        )
    if display_name is not None:
        user.display_name = display_name
    if role_code is not None:
        user.role_code = role_code
    was_active = user.is_active
    if is_active is not None:
        user.is_active = is_active
    if unlock:
        user.locked_until = None
        user.failed_login_count = 0
    session.flush()
    if was_active and not user.is_active:
        revoke_user_sessions(session, ctx.clock, user.id)
    audit.record(
        ctx,
        action="user.updated",
        entity_type="user",
        entity_id=user.id,
        before=before,
        after=_user_snapshot(user),
    )
    return user


def reset_password(ctx: Ctx, user_id: UUID, *, new_password: str) -> None:
    user = _get_user(ctx, user_id)
    _ensure_assignable(ctx, user.role_code)  # R32
    validate_password_policy(new_password, username=user.username)
    user.password_hash = hash_password(new_password)
    user.password_changed_at = ctx.clock.now()
    ctx.session.flush()
    revoked = revoke_user_sessions(ctx.session, ctx.clock, user.id)
    audit.record(
        ctx,
        action="user.password_reset",
        entity_type="user",
        entity_id=user.id,
        after={"sessions_revoked": revoked},
    )


_PIN = re.compile(r"^[0-9]{4,8}$")  # explicit range: \d would accept other scripts' digits


def valid_pin(pin: str) -> bool:
    return _PIN.fullmatch(pin) is not None


def set_pin(ctx: Ctx, user_id: UUID, pin: str) -> None:
    """Set a user's till PIN (4-8 ASCII digits). The PIN is never logged or audited."""
    if not valid_pin(pin):
        raise ValidationFailed("The PIN must be 4 to 8 digits", code="pin_invalid")
    user = _get_user(ctx, user_id)
    _ensure_assignable(ctx, user.role_code)  # R30
    user.pin_hash = hash_password(pin)
    ctx.session.flush()
    # A new PIN is a new credential: whoever held the old one is signed out everywhere.
    revoked = revoke_user_sessions(ctx.session, ctx.clock, user.id)
    audit.record(
        ctx,
        action="user.set_pin",
        entity_type="user",
        entity_id=user.id,
        after={"has_pin": True, "sessions_revoked": revoked},
    )


def list_roles(session: Session) -> list[tuple[Role, list[str]]]:
    roles = session.execute(select(Role).order_by(Role.code)).scalars().all()
    return [(role, sorted(permissions_for_role(session, role.code))) for role in roles]


def set_role_permissions(ctx: Ctx, role_code: str, permissions: list[str]) -> list[str]:
    session = ctx.session
    valid = {str(p) for p in Permission}
    unknown = sorted(set(permissions) - valid)
    if unknown:
        raise ValidationFailed(
            "Unknown permission", code="unknown_permission", details={"permissions": unknown}
        )
    if session.get(Role, role_code) is None:
        raise NotFound("Role not found", code="role_not_found")
    wanted = set(permissions)
    _ensure_role_editable(ctx, role_code, wanted)
    if role_code == ADMIN_ROLE and wanted != ADMIN_PERMISSIONS:
        # R37b: otherwise a trimmed admin could never get the permission back (R33 subset rule).
        raise PermissionDenied(
            "The administrator role always has every permission",
            code="admin_role_protected",
            details={"permissions": sorted(ADMIN_PERMISSIONS - wanted)},
        )
    before = sorted(permissions_for_role(session, role_code))
    if set(before) == wanted:
        return before  # nothing changes: no write, no audit entry
    session.execute(
        delete(RolePermission).where(
            RolePermission.role_code == role_code, RolePermission.permission.not_in(wanted)
        )
    )
    for permission in sorted(wanted - set(before)):
        session.add(RolePermission(role_code=role_code, permission=permission))
    session.flush()
    after = sorted(wanted)
    audit.record(
        ctx,
        action="role.permissions_changed",
        entity_type="role",
        entity_id=role_code,
        before={"permissions": before},
        after={"permissions": after},
    )
    return after
