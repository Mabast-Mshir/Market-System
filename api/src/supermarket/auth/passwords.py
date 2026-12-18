from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from supermarket.core.errors import ValidationFailed

_hasher = PasswordHasher()  # Argon2id with library defaults

MIN_LENGTH = 10
MAX_LENGTH = 256


def hash_password(plain: str) -> str:
    return _hasher.hash(plain)


def verify_password(hashed: str, plain: str) -> bool:
    try:
        return _hasher.verify(hashed, plain)
    except VerificationError, InvalidHashError:
        return False


def needs_rehash(hashed: str) -> bool:
    return _hasher.check_needs_rehash(hashed)


def validate_password_policy(plain: str, *, username: str) -> None:
    if len(plain) < MIN_LENGTH:
        raise ValidationFailed(
            f"Password must be at least {MIN_LENGTH} characters", code="weak_password"
        )
    if len(plain) > MAX_LENGTH:
        raise ValidationFailed(
            f"Password must be at most {MAX_LENGTH} characters", code="weak_password"
        )
    if plain.casefold() == username.casefold():
        raise ValidationFailed("Password must not equal the username", code="weak_password")
