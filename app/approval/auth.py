"""Logging in to the approval queue page.

What it does: checks a staff member's password, and after a successful
login gives their browser a signed "pass" (a session token) that stays
valid for a few hours (8 by default).

Passwords are never stored as they are typed. We store a scrambled version
(a PBKDF2 hash), so even someone who reads the database cannot see them.
The pass is signed with the secret key, so it cannot be forged or changed
to another staff member's ID.

Logins for the approval queue: PBKDF2 password hashes and signed,
expiring session tokens. Standard library only."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import StaffAgent, StaffLogin

# How many times the password is scrambled. More rounds make guessing slower.
_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    """Scramble a password with a random "salt" so it can be stored safely."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _ITERATIONS).hex()
    return f"pbkdf2_sha256${_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    """True if the typed password matches the stored scrambled one."""
    try:
        _, iterations, salt, digest = stored.split("$")
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations)).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(check, digest)


def authenticate(session: Session, staff_id: str, password: str) -> StaffAgent | None:
    """Check a login. Returns the staff member if the ID and password are right, else None."""
    login = session.get(StaffLogin, staff_id)
    if login is None or not login.active or not verify_password(password, login.password_hash):
        return None
    return session.get(StaffAgent, staff_id)


def _sign(body: str, secret: str) -> str:
    """Make a signature for some text using the secret key."""
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def make_token(staff_id: str, settings: Settings, now: datetime | None = None) -> str:
    """Make a signed login pass: "staff ID . expiry time . signature"."""
    now = now or datetime.now(timezone.utc)
    expires = int((now + timedelta(hours=settings.session_hours)).timestamp())
    body = f"{staff_id}.{expires}"
    return f"{body}.{_sign('session:' + body, settings.secret_key)}"


def read_token(token: str | None, settings: Settings, now: datetime | None = None) -> str | None:
    """The staff id in a valid, unexpired token, else None."""
    if not token:
        return None
    try:
        staff_id, expires, sig = token.rsplit(".", 2)
        expires_at = int(expires)
    except ValueError:
        return None
    if not hmac.compare_digest(sig, _sign(f"session:{staff_id}.{expires}", settings.secret_key)):
        return None
    now = now or datetime.now(timezone.utc)
    if expires_at <= now.timestamp():
        return None
    return staff_id


def csrf_token(session_token: str, settings: Settings) -> str:
    """A second code the page must send with every click, so another website
    cannot trick a logged-in manager's browser into approving something."""
    return _sign("csrf:" + session_token, settings.secret_key)


@lru_cache(maxsize=4)
def _demo_hash(password: str) -> str:
    # The sandbox accounts share one demo password, so hash it once. Real
    # accounts are created with hash_password() and get their own salt.
    return hash_password(password)


def seed_logins(session: Session, password: str) -> int:
    """Give every staff member without a login the sandbox demo password."""
    have = set(session.execute(select(StaffLogin.staff_id)).scalars())
    added = 0
    for staff_id in session.execute(select(StaffAgent.id).order_by(StaffAgent.id)).scalars():
        if staff_id not in have:
            session.add(StaffLogin(staff_id=staff_id, password_hash=_demo_hash(password)))
            added += 1
    session.flush()
    return added
