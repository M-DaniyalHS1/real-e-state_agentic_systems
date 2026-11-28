"""Payments adapter: the only place where money moves (in the sandbox).

What it does: issue_refund pays money back against an earlier payment,
e.g. "refund PKR 45,000 of deposit INV-2026-101 to the tenant of P-004".
It adds a refund line to the ledger and records how much of the original
payment has now gone back.

Checks (any failure stops the refund):
  * the reference is a real deposit or token payment in the ledger
  * the party matches the one who paid it, so a refund cannot be
    redirected to someone else
  * the amount is no more than what is still refundable, so the same
    deposit cannot be refunded twice

Before this file is reached the gate has already applied its money rules:
refunds from runs that read outside content are refused (rule 5), refunds
above PKR 1,000,000 are refused (rule 8), refunds above PKR 100,000 need
an admin (rule 11), and every refund needs an accountant or admin.
"""
from typing import Any

from sqlalchemy import func, select

from app.adapters import Env
from app.models import LedgerEntry
from app.tools import ledger


def check_refund(env: Env, p: dict[str, Any]) -> str | None:
    """Real payment, same party, enough left to refund."""
    entry = ledger.get_entry(env.session, p["reference"])
    if entry is None:
        return f"no ledger entry {p['reference']}"
    if entry.kind not in ledger.REFUNDABLE_KINDS:
        return f"{entry.id} is a {entry.kind} entry; only deposits and tokens can be refunded"
    if entry.party != p["party"]:
        return f"{entry.id} was paid by {entry.party}, not {p['party']}"
    left = ledger.refundable(entry)
    if p["amount_pkr"] > left:
        return f"only PKR {left:,} of {entry.id} is still refundable"
    return None


def refund(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Write the refund into the ledger."""
    entry = ledger.get_entry(env.session, p["reference"])
    entry.refunded_pkr = (entry.refunded_pkr or 0) + p["amount_pkr"]
    if entry.refunded_pkr >= entry.amount_pkr:
        entry.status = "refunded"
    count = env.session.execute(
        select(func.count()).select_from(LedgerEntry).where(LedgerEntry.kind == "refund")).scalar_one()
    line = LedgerEntry(id=f"RF-{count + 1:04d}", party=p["party"], contact=entry.contact, kind="refund",
                       property_id=entry.property_id, amount_pkr=p["amount_pkr"],
                       due_date=env.now.date().isoformat(), status="paid", reference=entry.id,
                       created_at=env.now)
    env.session.add(line)
    env.session.flush()
    return {"refund_id": line.id, "reference": entry.id, "amount_pkr": p["amount_pkr"],
            "still_refundable_pkr": ledger.refundable(entry)}


HANDLERS = {"issue_refund": (check_refund, refund)}
