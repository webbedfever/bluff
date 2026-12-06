"""Password hashing and random tokens."""

import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()

# Used when an email isn't registered, so a login takes the same time either way.
_DUMMY_HASH = _hasher.hash("bluff-dummy-password")


def hash_password(password):
    return _hasher.hash(password)


def verify_password(password_hash, password):
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def burn_password_check(password):
    verify_password(_DUMMY_HASH, password)


def password_needs_rehash(password_hash):
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def new_token():
    """A random, URL-safe token (256 bits)."""
    return secrets.token_urlsafe(32)


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

# Password rules for new passwords (sign-up and changing it). Logging in with an older
# password that predates these rules still works.
PASSWORD_RULES = (
    ("length", "at least 8 characters", lambda p: len(p) >= 8),
    ("upper", "an uppercase letter", lambda p: any(c.isupper() for c in p)),
    ("lower", "a lowercase letter", lambda p: any(c.islower() for c in p)),
    ("number", "a number", lambda p: any(c.isdigit() for c in p)),
    ("symbol", "a symbol (like ! ? # $ or @)", lambda p: any(not c.isalnum() and not c.isspace() for c in p)),
)


def password_missing(password):
    """The rules a new password doesn't meet, as (key, description) pairs."""
    password = password or ""
    return [(key, text) for key, text, ok in PASSWORD_RULES if not ok(password)]


def password_problem(password):
    """A sentence naming every missing rule, or None."""
    missing = [text for _key, text in password_missing(password)]
    if not missing:
        return None
    listed = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
    return f"Your password needs {listed}."
