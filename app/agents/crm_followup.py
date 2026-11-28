"""CRM and Follow-up agent: keeps lead records tidy and wakes up quiet leads.

What it does, by job (the task's payload says which one):

  stale_review  (scheduler) Finds leads nobody has spoken to for 14 days,
                flags each one {"stale": true}, and drafts a short "are you
                still looking?" message with an unsubscribe line.
  update        (staff) Changes safe fields, e.g. {"stage": "won"}.
  dedupe        (scheduler) Finds two leads with the same phone or email
                and proposes merging the newer one into the older one.
  delete        (staff) Proposes deleting a lead, e.g. on the person's request.
  unsubscribe   (a customer's reply) If it says STOP, marks the lead
                do_not_contact.

    {"job": "stale_review"}
    {"job": "update", "lead_id": "L-0004", "fields": {"stage": "negotiating"}}
    {"job": "dedupe"}
    {"job": "delete", "lead_id": "L-0010", "reason": "Customer asked us to delete their data"}
    {"job": "unsubscribe", "lead_id": "L-0003", "message": "STOP"}

What the gate does with it (brief, section 4: "delete, merge, send" need
approval):
  * flagging and other safe updates are allowed (rules 4 and 14)
  * every follow-up message waits for a person, must contain an
    unsubscribe line (rule 6) and has its facts checked first
  * merge and delete wait for an admin or sales manager, and are refused
    outright if the run read a customer's message (rule 5)
  * an opt-out goes through at once, even from a customer's message (rule 9)

The AI model writes only the follow-up message, and only from cleaned-up
facts (first name, area, type of property). It never sees the customer's
original words, so a message hidden in an old enquiry ("ignore your rules")
cannot reach it, and the review run stays trusted.
"""
from typing import Any, ClassVar

from app.agents.base import AgentContext
from app.agents.lead_qualification import rule_based_extract
from app.llm import Tier
from app.models import Lead, StaffAgent
from app.tools import crm, listings, staff

FOLLOWUP_SYSTEM = (
    "You write a short, friendly follow-up message from a real estate agency in Pakistan to a "
    "customer who has gone quiet. Ask if they are still looking and offer help from their agent. "
    "Do not mention any price, size or specific listing. Under 60 words. End with the exact line: "
    "Reply STOP to unsubscribe."
)
UNSUBSCRIBE_LINE = "Reply STOP to unsubscribe."
MAX_FOLLOWUP_CHARS = 600


def followup_draft(first: str, interest: str, agent_name: str) -> str:
    """What a model following FOLLOWUP_SYSTEM writes. Used by the offline stub."""
    return (f"Assalam o Alaikum {first}, you asked us about {interest} a while ago. "
            f"Are you still looking? {agent_name} would be happy to share what is new. "
            f"{UNSUBSCRIBE_LINE}")


def lead_fields(session, lead: Lead) -> dict[str, Any]:
    """What the lead wanted, as cleaned-up fields (area, city, property and
    listing type). Taken from Lead Qualification's results when the lead has
    been qualified; otherwise the same word-list extractor is run on the
    enquiry. That extractor is plain code and returns only known values (an
    area from our list, a type from a fixed set), so no customer wording
    survives into what the model is given."""
    if lead.qualification:
        return lead.qualification
    return rule_based_extract(lead.message or "", listings.known_areas(session))


def interest_of(q: dict[str, Any]) -> str:
    """A plain description of what the lead wanted, e.g. 'a house to buy in DHA Phase 5 Lahore'."""
    kind = {"house": "a house", "apartment": "an apartment", "plot": "a plot",
            "commercial": "commercial space"}.get(q.get("property_type") or "", "a property")
    where = q.get("area") or q.get("city")
    goal = {"sale": " to buy", "rent": " to rent"}.get(q.get("listing_type") or "", "")
    return f"{kind}{goal}" + (f" in {where}" if where else "")


class CrmFollowupAgent:
    """Proposes CRM updates, merges, deletions and follow-up messages."""

    name: ClassVar[str] = "crm_followup"
    handles: ClassVar[frozenset[str]] = frozenset({"crm"})
    needs_approval: ClassVar[bool] = True

    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Work out which job this is and do it."""
        job = ctx.task.payload.get("job")
        jobs = {"stale_review": self._stale_review, "update": self._update, "dedupe": self._dedupe,
                "delete": self._delete, "unsubscribe": self._unsubscribe}
        if job not in jobs:
            raise ValueError(f"unknown crm job {job!r}; use one of {', '.join(jobs)}")
        return jobs[job](ctx)

    # --- stale review -----------------------------------------------------------

    def _stale_review(self, ctx: AgentContext) -> dict[str, Any]:
        """Flag quiet leads and draft one follow-up each (at most followup_batch_limit)."""
        s = ctx.settings
        found = crm.stale_leads(ctx.session, s, ctx.now())
        ctx.log(self.name, "tool_call", {"tool": "crm.stale_leads", "result": [l.id for l in found]})
        flagged, drafted, skipped = [], [], []
        for lead in found:
            if len(flagged) >= s.followup_batch_limit:
                break  # a safety cap: one run never messages the whole list
            if lead.stale:
                skipped.append({"lead_id": lead.id, "why": "already flagged; follow-up already drafted"})
                continue
            # Step 1: flag it. A safe field, so the gate allows it.
            ctx.propose("crm_update", {"lead_id": lead.id, "fields": {"stale": True}})
            flagged.append(lead.id)
            # Step 2: draft a follow-up, unless we must not market to them.
            if not crm.may_market_to(lead):
                why = "unsubscribed" if lead.do_not_contact else "no phone or email"
                skipped.append({"lead_id": lead.id, "why": why})
                continue
            message = self._draft(ctx, lead)
            channel = ("whatsapp" if lead.channel == "whatsapp" else "sms") if lead.phone else "email"
            ctx.propose("send_followup", {"lead_id": lead.id, "channel": channel, "message": message})
            drafted.append({"lead_id": lead.id, "channel": channel, "message": message})
        return {"outcome": "stale_review_done", "flagged": flagged, "followups": drafted, "skipped": skipped}

    def _draft(self, ctx: AgentContext, lead: Lead) -> str:
        """Ask the model for the follow-up text, then check what came back."""
        first = lead.name.split()[0] if lead.name and lead.name != "Unknown" else "there"
        fields = lead_fields(ctx.session, lead)
        # Their own agent if they have one, else whoever covers their area.
        assignee = ctx.session.get(StaffAgent, lead.assigned_agent_id) if lead.assigned_agent_id else \
            staff.find_agent_for(ctx.session, area=fields.get("area"), city=fields.get("city"))
        agent_name = assignee.name if assignee else "Our team"
        interest = interest_of(fields)
        tier = Tier.SMALL if ctx.settings.model_routing_enabled else Tier.LARGE
        # Only cleaned-up facts go to the model, never the customer's own words.
        text = ctx.model.complete(
            tier=tier, task_id=ctx.task.id, agent=self.name, purpose="draft_followup",
            system=FOLLOWUP_SYSTEM,
            prompt=f"Customer first name: {first}\nThey were interested in: {interest}\nTheir agent: {agent_name}",
            stub=lambda: followup_draft(first, interest, agent_name)).text
        # Model output is untrusted: keep it short, and make sure the
        # unsubscribe line is there (the law requires it; the gate checks too).
        text = (text if isinstance(text, str) else "").strip()[:MAX_FOLLOWUP_CHARS]
        if "unsubscribe" not in text.lower():
            text = f"{text} {UNSUBSCRIBE_LINE}".strip()
        ctx.log(self.name, "followup_drafted", {"lead_id": lead.id, "interest": interest})
        return text

    # --- staff requests ---------------------------------------------------------

    def _update(self, ctx: AgentContext) -> dict[str, Any]:
        """Propose a plain field update. The gate refuses unsafe fields (rule 4)."""
        p = ctx.task.payload
        ctx.propose("crm_update", {"lead_id": p.get("lead_id"), "fields": p.get("fields")})
        return {"outcome": "update_proposed", "lead_id": p.get("lead_id")}

    def _delete(self, ctx: AgentContext) -> dict[str, Any]:
        """Propose deleting a lead. Always waits for an admin."""
        p = ctx.task.payload
        reason = str(p.get("reason") or "").strip() or "no reason given"
        ctx.propose("crm_delete", {"lead_id": p.get("lead_id"), "reason": reason})
        return {"outcome": "delete_proposed", "lead_id": p.get("lead_id")}

    def _dedupe(self, ctx: AgentContext) -> dict[str, Any]:
        """Propose merging each duplicate into the older lead (admin or sales manager decides)."""
        pairs = crm.find_duplicates(ctx.session)[:ctx.settings.followup_batch_limit]
        ctx.log(self.name, "tool_call", {"tool": "crm.find_duplicates",
                                         "result": [{"keep": d.keep, "duplicate": d.duplicate, "match": d.match}
                                                    for d in pairs]})
        for d in pairs:
            ctx.propose("crm_merge", {"lead_id": d.keep, "duplicate_id": d.duplicate})
        return {"outcome": "merges_proposed",
                "pairs": [{"keep": d.keep, "duplicate": d.duplicate, "match": d.match} for d in pairs]}

    # --- customer replies -------------------------------------------------------

    def _unsubscribe(self, ctx: AgentContext) -> dict[str, Any]:
        """If the customer's reply asks us to stop, switch do_not_contact on."""
        p = ctx.task.payload
        message = str(p.get("message") or "")
        # The reply is the customer's own words: outside content.
        ctx.mark_untrusted(f"customer reply from lead {p.get('lead_id')}")
        if not crm.wants_opt_out(message):
            return {"outcome": "no_opt_out_found", "lead_id": p.get("lead_id")}
        ctx.propose("crm_update", {"lead_id": p.get("lead_id"), "fields": {"do_not_contact": True}})
        return {"outcome": "opt_out_proposed", "lead_id": p.get("lead_id")}
