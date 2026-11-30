"""Ledger tool: what money is owed, paid and refundable. Read only.

What it does: answers "which rent and commission payments are due this
week?" and "how much of payment INV-2026-101 could still be refunded?".

Why read only: the Collections agent drafts reminders and refunds from these
facts, but no money moves here. Refunds happen in app/adapters/payments.py,
only after a human (accountant or admin) has approved them.

Example: INV-2026-101 is a PKR 300,000 deposit paid by the tenant of P-004.
Nothing has been refunded yet, so up to PKR 300,000 is refundable.
"""
# date = a calendar day; datetime = day + time; timedelta = a length of time (e.g. 7 days).
from datetime import date, datetime, timedelta

# "select" builds a database question.
from sqlalchemy import select
# A Session is our open connection to the database.
from sqlalchemy.orm import Session

# Settings holds the switches, e.g. how many days ahead to look for dues.
from app.config import Settings
# LedgerEntry = one line of the money book (an invoice, a deposit, a payment).
from app.models import LedgerEntry

# Kinds of money the agency asks people to pay, and kinds it can give back.
# Change these lists if the agency adds a new kind of payment.
REMINDER_KINDS = ("rent", "commission")
REFUNDABLE_KINDS = ("deposit", "token")


# Fetch one line of the money book by its id.
def get_entry(session: Session, entry_id: str) -> LedgerEntry | None:
    """One ledger line by its ID, e.g. 'INV-2026-114'."""
    # Look it up directly by id; gives None if it does not exist.
    return session.get(LedgerEntry, entry_id)


# Which payments need a reminder now?
def dues_for_reminder(session: Session, settings: Settings, now: datetime) -> list[LedgerEntry]:
    """Unpaid rent and commission due within collections_window_days, plus
    anything already overdue. Earliest due date first."""
    # The last date we care about: today + N days (N from the settings),
    # written as text like "2026-12-07".
    until = (now.date() + timedelta(days=settings.collections_window_days)).isoformat()
    # Ask the database for matching lines and turn the result into a list.
    return list(session.execute(
        select(LedgerEntry).where(
            # Only lines not yet paid...
            LedgerEntry.status == "due",
            # ...that are rent or commission...
            LedgerEntry.kind.in_(REMINDER_KINDS),
            LedgerEntry.due_date <= until,  # ISO dates sort like text, so <= works
        # ...soonest due date first (and by id when two dates are equal).
        ).order_by(LedgerEntry.due_date, LedgerEntry.id)
    ).scalars())


# Find the exact unpaid bill a reminder talks about. Used to stop a reminder
# that asks for the wrong amount or the wrong date.
def open_due(session: Session, party: str, amount_pkr: int, due_date: str) -> LedgerEntry | None:
    """The unpaid entry for this party with exactly this amount and due date.
    A payment reminder must match one of these, or it is stopped."""
    # Ask the database for a line where ALL of these match.
    return session.execute(
        select(LedgerEntry).where(
            # Same person, and still unpaid.
            LedgerEntry.party == party, LedgerEntry.status == "due",
            # Rent or commission.
            LedgerEntry.kind.in_(REMINDER_KINDS),
            # Exactly the same amount and due date.
            LedgerEntry.amount_pkr == amount_pkr, LedgerEntry.due_date == due_date,
        )
    # Take the first match, or None if there is none.
    ).scalars().first()


# How much money can still be given back on this line?
def refundable(entry: LedgerEntry) -> int:
    """How much of a paid deposit or token can still go back, in PKR."""
    # Only paid (or partly refunded) deposits and tokens can be refunded. Anything else: 0.
    if entry.kind not in REFUNDABLE_KINDS or entry.status not in ("paid", "refunded"):
        return 0
    # Amount paid minus what was already refunded. max(..., 0) stops it going below zero.
    return max(entry.amount_pkr - (entry.refunded_pkr or 0), 0)


# Is this bill late?
def is_overdue(entry: LedgerEntry, now: datetime) -> bool:
    """True if the due date has passed."""
    # It has a due date, and that date is before today.
    return bool(entry.due_date) and date.fromisoformat(entry.due_date) < now.date()
