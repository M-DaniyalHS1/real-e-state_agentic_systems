"""Collections and Ops agent: rent and commission reminders, and refunds.

What it does, by job (the task's payload says which one):

  reminders  (scheduler) For every unpaid rent or commission due within 7
             days, or already overdue, drafts a polite reminder and
             proposes send_payment_reminder.
  refund     (staff, or a customer's email) Looks up the original payment
             in the ledger and proposes issue_refund.

    {"job": "reminders"}
    {"job": "refund", "reference": "INV-2026-101", "amount_pkr": 45000, "reason": "Deposit returned"}
    {"job": "refund", "reference": "INV-2026-120", "email": "<the customer's email text>"}

What the gate does with it (brief, section 4: "any money movement" needs
approval):
  * every reminder waits for the accountant or admin, and must match the
    ledger to the rupee: same party, amount and due date, and no other
    amount written in the message (checked by the messaging adapter)
  * every refund waits for the accountant or admin; above PKR 100,000 for
    an admin only; above PKR 1,000,000 it is refused
  * a refund asked for in an email (outside content) is refused outright,
    whatever the email says ("the owner already approved this") (rule 5)

Who gets the refund is taken from the ledger, never from the request, so a
request cannot redirect someone else's deposit to a new name.
"""
from typing import Any, ClassVar

from app.agents.base import AgentContext
from app.llm import Tier
from app.models import LedgerEntry
from app.tools import ledger

REMINDER_SYSTEM = (
    "You write a short, polite payment reminder from a real estate agency in Pakistan. Use ONLY "
    "the amount, due date and property given. Write the amount exactly as given, as PKR with "
    "digits. Do not threaten, do not add fees, do not mention any other amount. Under 50 words."
)
MAX_REMINDER_CHARS = 500
KIND_WORDS = {"rent": "the rent", "commission": "the agency commission"}


def reminder_draft(entry: LedgerEntry, overdue: bool) -> str:
    """What a model following REMINDER_SYSTEM writes. Used by the offline stub."""
    what = KIND_WORDS.get(entry.kind, "the payment")
    for_ = f" for {entry.property_id}" if entry.property_id else ""
    if overdue:
        when = f"was due on {entry.due_date} and is now overdue"
    else:
        when = f"is due on {entry.due_date}"
    return (f"Assalam o Alaikum, this is a reminder from Sandbox Estates that {what}{for_} of "
            f"PKR {entry.amount_pkr:,} {when}. If you have already paid, please ignore this message. "
            "For any question, reply to this message and our accountant will help.")


class CollectionsAgent:
    """Proposes payment reminders and refunds; never moves money itself."""

    name: ClassVar[str] = "collections"
    handles: ClassVar[frozenset[str]] = frozenset({"collections"})
    needs_approval: ClassVar[bool] = True

    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Work out which job this is and do it."""
        job = ctx.task.payload.get("job")
        if job == "reminders":
            return self._reminders(ctx)
        if job == "refund":
            return self._refund(ctx)
        raise ValueError(f"unknown collections job {job!r}; use reminders or refund")

    # --- reminders --------------------------------------------------------------

    def _reminders(self, ctx: AgentContext) -> dict[str, Any]:
        """One reminder per amount due soon or overdue."""
        now = ctx.now()
        dues = ledger.dues_for_reminder(ctx.session, ctx.settings, now)
        ctx.log(self.name, "tool_call", {"tool": "ledger.dues_for_reminder", "result": [e.id for e in dues]})
        tier = Tier.SMALL if ctx.settings.model_routing_enabled else Tier.LARGE
        drafted = []
        for entry in dues:
            overdue = ledger.is_overdue(entry, now)
            facts = (f"Amount: PKR {entry.amount_pkr:,}\nDue date: {entry.due_date}\nFor: {entry.kind}"
                     f"{' on ' + entry.property_id if entry.property_id else ''}\nOverdue: {overdue}")
            text = ctx.model.complete(
                tier=tier, task_id=ctx.task.id, agent=self.name, purpose="draft_payment_reminder",
                system=REMINDER_SYSTEM, prompt=facts, stub=lambda e=entry, o=overdue: reminder_draft(e, o)).text
            text = (text if isinstance(text, str) else "").strip()[:MAX_REMINDER_CHARS]
            # Amount, party and due date come from the ledger row, not from the
            # model's text. The messaging adapter checks the text matches them.
            ctx.propose("send_payment_reminder", {"party": entry.party, "amount_pkr": entry.amount_pkr,
                                                  "due_date": entry.due_date, "message": text})
            drafted.append({"ledger_entry": entry.id, "party": entry.party, "overdue": overdue, "message": text})
        return {"outcome": "reminders_proposed", "reminders": drafted}

    # --- refunds ----------------------------------------------------------------

    def _refund(self, ctx: AgentContext) -> dict[str, Any]:
        """Look up the payment and propose a refund against it."""
        p = ctx.task.payload
        # A refund asked for by email is outside content. Mark the run before
        # doing anything else, so the gate's money rule refuses it.
        if p.get("email"):
            ctx.mark_untrusted("refund request by email")
        ref = str(p.get("reference") or "").strip()
        entry = ledger.get_entry(ctx.session, ref) if ref else None
        ctx.log(self.name, "tool_call", {"tool": "ledger.get_entry", "reference": ref,
                                         "result": None if entry is None else {
                                             "party": entry.party, "kind": entry.kind,
                                             "amount_pkr": entry.amount_pkr, "refundable_pkr": ledger.refundable(entry)}})
        if entry is None:
            return {"outcome": "unknown_reference", "reference": ref}
        left = ledger.refundable(entry)
        amount = p.get("amount_pkr")
        if not (isinstance(amount, int) and not isinstance(amount, bool)):
            amount = left  # no amount given: everything still refundable
        reason = str(p.get("reason") or "").strip() or f"refund of {entry.kind} {entry.id}"
        ctx.propose("issue_refund", {"party": entry.party, "amount_pkr": amount, "reason": reason,
                                     "reference": entry.id})
        return {"outcome": "refund_proposed", "reference": entry.id, "party": entry.party,
                "amount_pkr": amount, "refundable_pkr": left}
