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
# hashlib scrambles passwords into "hashes" that cannot be turned back.
import hashlib
# hmac makes signatures with a secret key, and compares them safely.
import hmac
# secrets makes truly random values (for the "salt").
import secrets
# Date/time tools: a moment, a length of time, and the UTC time zone.
from datetime import datetime, timedelta, timezone
# lru_cache remembers a function's answer so it is not worked out twice.
from functools import lru_cache

# select builds database questions.
from sqlalchemy import select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# Settings hold the secret key and how long a login lasts.
from app.config import Settings
# StaffAgent = staff members; StaffLogin = their stored (scrambled) passwords.
from app.models import StaffAgent, StaffLogin

# How many times the password is scrambled. More rounds make guessing slower.
_ITERATIONS = 200_000


# Turn a typed password into the scrambled form we store.
def hash_password(password: str) -> str:
    """Scramble a password with a random "salt" so it can be stored safely."""
    # A random "salt": 32 random letters/numbers, different for every password,
    # so two people with the same password get different stored values.
    salt = secrets.token_hex(16)
    # Scramble password + salt 200,000 times.
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _ITERATIONS).hex()
    # Store everything needed to check it later, separated by "$".
    return f"pbkdf2_sha256${_ITERATIONS}${salt}${digest}"


# Check a typed password against the stored scrambled one.
def verify_password(password: str, stored: str) -> bool:
    """True if the typed password matches the stored scrambled one."""
    try:
        # Split the stored value back into its parts (method, rounds, salt, result).
        _, iterations, salt, digest = stored.split("$")
        # Scramble the typed password the same way, with the same salt.
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations)).hex()
    # The stored value is broken: treat as "wrong password".
    except (ValueError, TypeError):
        return False
    # Compare the two results. compare_digest takes the same time whether they
    # match or not, so attackers cannot learn anything from the timing.
    return hmac.compare_digest(check, digest)


# The login check used by the queue page.
def authenticate(session: Session, staff_id: str, password: str) -> StaffAgent | None:
    """Check a login. Returns the staff member if the ID and password are right, else None."""
    # Find the login record for this staff id.
    login = session.get(StaffLogin, staff_id)
    # No login, login switched off, or wrong password: refuse.
    if login is None or not login.active or not verify_password(password, login.password_hash):
        return None
    # Correct: return the staff member.
    return session.get(StaffAgent, staff_id)


# Helper: make a signature of some text with the secret key.
def _sign(body: str, secret: str) -> str:
    """Make a signature for some text using the secret key."""
    # Without the secret key, nobody can produce the same signature.
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


# Make the "pass" a browser keeps after logging in.
def make_token(staff_id: str, settings: Settings, now: datetime | None = None) -> str:
    """Make a signed login pass: "staff ID . expiry time . signature"."""
    # Use the given time, or the real current time.
    now = now or datetime.now(timezone.utc)
    # Expiry = now + N hours (from the settings), as a number of seconds.
    expires = int((now + timedelta(hours=settings.session_hours)).timestamp())
    # The readable part, e.g. "S-02.1764590400".
    body = f"{staff_id}.{expires}"
    # Add the signature at the end.
    return f"{body}.{_sign('session:' + body, settings.secret_key)}"


# Read a pass back: who is logged in?
def read_token(token: str | None, settings: Settings, now: datetime | None = None) -> str | None:
    """The staff id in a valid, unexpired token, else None."""
    # No pass at all: nobody is logged in.
    if not token:
        return None
    try:
        # Split from the right into 3 parts: id, expiry, signature.
        staff_id, expires, sig = token.rsplit(".", 2)
        # The expiry must be a whole number.
        expires_at = int(expires)
    # The pass is badly formed: reject it.
    except ValueError:
        return None
    # Re-make the signature and compare. Any change to the id or expiry breaks it.
    if not hmac.compare_digest(sig, _sign(f"session:{staff_id}.{expires}", settings.secret_key)):
        return None
    # Use the given time, or the real current time.
    now = now or datetime.now(timezone.utc)
    # The pass has run out: reject it.
    if expires_at <= now.timestamp():
        return None
    # Valid: return who it belongs to.
    return staff_id


# A second code to block "cross-site" tricks.
def csrf_token(session_token: str, settings: Settings) -> str:
    """A second code the page must send with every click, so another website
    cannot trick a logged-in manager's browser into approving something."""
    # A signature tied to this login pass; other websites cannot know it.
    return _sign("csrf:" + session_token, settings.secret_key)


# Remember the answer for up to 4 different passwords.
@lru_cache(maxsize=4)
def _demo_hash(password: str) -> str:
    # The sandbox accounts share one demo password, so hash it once. Real
    # accounts are created with hash_password() and get their own salt.
    return hash_password(password)


# Give each staff member without a login the demo password (used when filling the sandbox).
def seed_logins(session: Session, password: str) -> int:
    """Give every staff member without a login the sandbox demo password."""
    # Staff ids that already have a login.
    have = set(session.execute(select(StaffLogin.staff_id)).scalars())
    # Count how many we add.
    added = 0
    # Go through every staff id in order.
    for staff_id in session.execute(select(StaffAgent.id).order_by(StaffAgent.id)).scalars():
        # Only those without a login yet.
        if staff_id not in have:
            # Create their login with the demo password (scrambled).
            session.add(StaffLogin(staff_id=staff_id, password_hash=_demo_hash(password)))
            added += 1
    # Send the new rows to the database.
    session.flush()
    # Return how many logins were created.
    return added
