"""Ledger tool: what money is owed, paid and refundable. Read only.

What it does: answers "which rent and commission payments are due this
week?" and "how much of payment INV-2026-101 could still be refunded?".

Why read only: the Collections agent drafts reminders and refunds from these
facts, but no money moves here. Refunds happen in app/adapters/payments.py,
only after a human (accountant or admin) has approved them.

Example: INV-2026-101 is a PKR 300,000 deposit paid by the tenant of P-004.
Nothing has been refunded yet, so up to PKR 300,000 is refundable.
"""
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import LedgerEntry

# Kinds of money the agency asks people to pay, and kinds it can give back.
REMINDER_KINDS = ("rent", "commission")
REFUNDABLE_KINDS = ("deposit", "token")


def get_entry(session: Session, entry_id: str) -> LedgerEntry | None:
    """One ledger line by its ID, e.g. 'INV-2026-114'."""
    return session.get(LedgerEntry, entry_id)


def dues_for_reminder(session: Session, settings: Settings, now: datetime) -> list[LedgerEntry]:
    """Unpaid rent and commission due within collections_window_days, plus
    anything already overdue. Earliest due date first."""
    until = (now.date() + timedelta(days=settings.collections_window_days)).isoformat()
    return list(session.execute(
        select(LedgerEntry).where(
            LedgerEntry.status == "due",
            LedgerEntry.kind.in_(REMINDER_KINDS),
            LedgerEntry.due_date <= until,  # ISO dates sort like text, so <= works
        ).order_by(LedgerEntry.due_date, LedgerEntry.id)
    ).scalars())


def open_due(session: Session, party: str, amount_pkr: int, due_date: str) -> LedgerEntry | None:
    """The unpaid entry for this party with exactly this amount and due date.
    A payment reminder must match one of these, or it is stopped."""
    return session.execute(
        select(LedgerEntry).where(
            LedgerEntry.party == party, LedgerEntry.status == "due",
            LedgerEntry.kind.in_(REMINDER_KINDS),
            LedgerEntry.amount_pkr == amount_pkr, LedgerEntry.due_date == due_date,
        )
    ).scalars().first()


def refundable(entry: LedgerEntry) -> int:
    """How much of a paid deposit or token can still go back, in PKR."""
    if entry.kind not in REFUNDABLE_KINDS or entry.status not in ("paid", "refunded"):
        return 0
    return max(entry.amount_pkr - (entry.refunded_pkr or 0), 0)


def is_overdue(entry: LedgerEntry, now: datetime) -> bool:
    """True if the due date has passed."""
    return bool(entry.due_date) and date.fromisoformat(entry.due_date) < now.date()
