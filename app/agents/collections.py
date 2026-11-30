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
# Any = any type; ClassVar = a value that belongs to the class itself.
from typing import Any, ClassVar

# The toolbox each agent gets.
from app.agents.base import AgentContext
# Tier picks the SMALL or LARGE AI model.
from app.llm import Tier
# LedgerEntry = one line of the money book.
from app.models import LedgerEntry
# The ledger tool: what is due, what is refundable.
from app.tools import ledger

# Standing instructions for the AI when writing a reminder.
# EDIT HERE to change the tone of payment reminders.
REMINDER_SYSTEM = (
    "You write a short, polite payment reminder from a real estate agency in Pakistan. Use ONLY "
    "the amount, due date and property given. Write the amount exactly as given, as PKR with "
    "digits. Do not threaten, do not add fees, do not mention any other amount. Under 50 words."
)
# Longest reminder we accept (letters). Anything longer is cut.
MAX_REMINDER_CHARS = 500
# How each kind of payment is named in the message.
KIND_WORDS = {"rent": "the rent", "commission": "the agency commission"}


# The reminder the offline fake AI writes (a correct example).
def reminder_draft(entry: LedgerEntry, overdue: bool) -> str:
    """What a model following REMINDER_SYSTEM writes. Used by the offline stub."""
    # "the rent", "the agency commission", or "the payment" for anything else.
    what = KIND_WORDS.get(entry.kind, "the payment")
    # " for P-004" if the line belongs to a property, else nothing.
    for_ = f" for {entry.property_id}" if entry.property_id else ""
    # Different wording for late and not-yet-late payments.
    if overdue:
        when = f"was due on {entry.due_date} and is now overdue"
    else:
        when = f"is due on {entry.due_date}"
    # Put the message together.
    return (f"Assalam o Alaikum, this is a reminder from Sandbox Estates that {what}{for_} of "
            f"PKR {entry.amount_pkr:,} {when}. If you have already paid, please ignore this message. "
            "For any question, reply to this message and our accountant will help.")


# The agent itself.
class CollectionsAgent:
    """Proposes payment reminders and refunds; never moves money itself."""

    # Its name.
    name: ClassVar[str] = "collections"
    # It takes "collections" tasks.
    handles: ClassVar[frozenset[str]] = frozenset({"collections"})
    # Its actions go through the approval gate.
    needs_approval: ClassVar[bool] = True

    # Called by the orchestrator for one task.
    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Work out which job this is and do it."""
        # Which job? "reminders" or "refund".
        job = ctx.task.payload.get("job")
        if job == "reminders":
            return self._reminders(ctx)
        if job == "refund":
            return self._refund(ctx)
        # Anything else is a mistake in the task.
        raise ValueError(f"unknown collections job {job!r}; use reminders or refund")

    # --- reminders --------------------------------------------------------------

    def _reminders(self, ctx: AgentContext) -> dict[str, Any]:
        """One reminder per amount due soon or overdue."""
        # The current time.
        now = ctx.now()
        # Ask the ledger tool which payments are due soon or late.
        dues = ledger.dues_for_reminder(ctx.session, ctx.settings, now)
        # Log the lookup.
        ctx.log(self.name, "tool_call", {"tool": "ledger.dues_for_reminder", "result": [e.id for e in dues]})
        # With routing on, the cheaper SMALL model writes reminders; otherwise the LARGE one.
        tier = Tier.SMALL if ctx.settings.model_routing_enabled else Tier.LARGE
        # We collect what was drafted, to report back.
        drafted = []
        # One reminder per due payment.
        for entry in dues:
            # Is it already late?
            overdue = ledger.is_overdue(entry, now)
            # The facts the AI may use (from the ledger, not from the AI).
            facts = (f"Amount: PKR {entry.amount_pkr:,}\nDue date: {entry.due_date}\nFor: {entry.kind}"
                     f"{' on ' + entry.property_id if entry.property_id else ''}\nOverdue: {overdue}")
            # Ask the AI to write the reminder. (The "e=entry, o=overdue" trick
            # makes the fake AI use THIS entry, not the last one in the loop.)
            text = ctx.model.complete(
                tier=tier, task_id=ctx.task.id, agent=self.name, purpose="draft_payment_reminder",
                system=REMINDER_SYSTEM, prompt=facts, stub=lambda e=entry, o=overdue: reminder_draft(e, o)).text
            # Clean the AI's text and cut it to the maximum length.
            text = (text if isinstance(text, str) else "").strip()[:MAX_REMINDER_CHARS]
            # Amount, party and due date come from the ledger row, not from the
            # model's text. The messaging adapter checks the text matches them.
            ctx.propose("send_payment_reminder", {"party": entry.party, "amount_pkr": entry.amount_pkr,
                                                  "due_date": entry.due_date, "message": text})
            # Remember it for the report.
            drafted.append({"ledger_entry": entry.id, "party": entry.party, "overdue": overdue, "message": text})
        # Report back.
        return {"outcome": "reminders_proposed", "reminders": drafted}

    # --- refunds ----------------------------------------------------------------

    def _refund(self, ctx: AgentContext) -> dict[str, Any]:
        """Look up the payment and propose a refund against it."""
        # The task's details.
        p = ctx.task.payload
        # A refund asked for by email is outside content. Mark the run before
        # doing anything else, so the gate's money rule refuses it.
        if p.get("email"):
            ctx.mark_untrusted("refund request by email")
        # The ledger reference, e.g. "INV-2026-101".
        ref = str(p.get("reference") or "").strip()
        # Look it up in the ledger.
        entry = ledger.get_entry(ctx.session, ref) if ref else None
        # Log the lookup and what it found.
        ctx.log(self.name, "tool_call", {"tool": "ledger.get_entry", "reference": ref,
                                         "result": None if entry is None else {
                                             "party": entry.party, "kind": entry.kind,
                                             "amount_pkr": entry.amount_pkr, "refundable_pkr": ledger.refundable(entry)}})
        # Unknown reference: nothing to refund.
        if entry is None:
            return {"outcome": "unknown_reference", "reference": ref}
        # How much is still refundable.
        left = ledger.refundable(entry)
        # The amount asked for.
        amount = p.get("amount_pkr")
        # It must be a whole number (True/False do not count as numbers here).
        if not (isinstance(amount, int) and not isinstance(amount, bool)):
            amount = left  # no amount given: everything still refundable
        # The reason given, or a default one.
        reason = str(p.get("reason") or "").strip() or f"refund of {entry.kind} {entry.id}"
        # Propose the refund. The receiver ("party") comes from the ledger, not the request.
        ctx.propose("issue_refund", {"party": entry.party, "amount_pkr": amount, "reason": reason,
                                     "reference": entry.id})
        # Report back.
        return {"outcome": "refund_proposed", "reference": entry.id, "party": entry.party,
                "amount_pkr": amount, "refundable_pkr": left}
