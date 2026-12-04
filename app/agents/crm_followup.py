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
  no_reply      (scheduler, or the dashboard's "Draft follow-ups now" button)
                Finds customers who have not answered our last message for
                2 days (GAT_FOLLOWUP_AFTER_MINUTES) and drafts ONE friendly
                reminder each, in the language they write in (English or
                Roman Urdu). See app/tools/followups.py.

    {"job": "stale_review"}
    {"job": "update", "lead_id": "L-0004", "fields": {"stage": "negotiating"}}
    {"job": "dedupe"}
    {"job": "delete", "lead_id": "L-0010", "reason": "Customer asked us to delete their data"}
    {"job": "unsubscribe", "lead_id": "L-0003", "message": "STOP"}
    {"job": "no_reply"}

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
# Any = any type; ClassVar = a value that belongs to the class.
from typing import Any, ClassVar

# The toolbox each agent gets.
from app.agents.base import AgentContext
# A plain-code (no AI) reader that pulls area, city and type out of an enquiry.
from app.agents.lead_qualification import rule_based_extract
# Tier picks the SMALL or LARGE model.
from app.llm import Tier
# Lead = customers; StaffAgent = staff.
from app.models import Lead, StaffAgent
# Read-only tools (followups = who stopped replying to us).
from app.tools import crm, followups, listings, staff
# English / Roman Urdu names.
from app import language

# Standing instructions for the AI when writing a follow-up.
# EDIT HERE to change the follow-up message style.
FOLLOWUP_SYSTEM = (
    "You write a short, friendly follow-up message from a real estate agency in Pakistan to a "
    "customer who has gone quiet. Ask if they are still looking and offer help from their agent. "
    "Do not mention any price, size or specific listing. Under 60 words. End with the exact line: "
    "Reply STOP to unsubscribe."
)
# The line the law requires in every marketing message.
UNSUBSCRIBE_LINE = "Reply STOP to unsubscribe."
# Longest follow-up we accept.
MAX_FOLLOWUP_CHARS = 600
# The same unsubscribe line in Roman Urdu (it keeps the word "unsubscribe",
# which the safety rules look for, rule 6).
UNSUBSCRIBE_LINE_UR = "Unsubscribe karne ke liye STOP likh dein."

# Standing instructions for the AI when a customer stopped replying to us.
# EDIT HERE to change the style of the "are you still there?" reminder.
NO_REPLY_SYSTEM = (
    "You write a short, warm reminder from a real estate agency in Pakistan to a customer who "
    "asked about a property and has not replied for a couple of days. Gently ask if they are "
    "still interested and offer to help, for example with more options or a viewing. Do not "
    "mention any price, size or specific listing. Under 50 words. Do not use markdown."
)


# The reminder the offline fake AI writes, in English or Roman Urdu.
def no_reply_draft(first: str, interest: str, lang: str) -> str:
    """What a model following NO_REPLY_SYSTEM writes. Used by the offline stub."""
    # Roman Urdu for customers who write in Roman Urdu.
    if lang == language.ROMAN_URDU:
        return (f"Assalam o Alaikum {first}, aap ne {interest} ke baare mein poocha tha. "
                f"Kya aap abhi bhi dekh rahe hain? Agar chahein to hum mazeed options bhej sakte hain "
                f"ya viewing set kar sakte hain. {UNSUBSCRIBE_LINE_UR}")
    # English for everyone else.
    return (f"Assalam o Alaikum {first}, you asked us about {interest}. Are you still looking? "
            f"We would be happy to share more options or set up a viewing for you. {UNSUBSCRIBE_LINE}")


# The follow-up the offline fake AI writes.
def followup_draft(first: str, interest: str, agent_name: str) -> str:
    """What a model following FOLLOWUP_SYSTEM writes. Used by the offline stub."""
    return (f"Assalam o Alaikum {first}, you asked us about {interest} a while ago. "
            f"Are you still looking? {agent_name} would be happy to share what is new. "
            f"{UNSUBSCRIBE_LINE}")


# What did this lead want? (as safe, cleaned-up fields)
def lead_fields(session, lead: Lead) -> dict[str, Any]:
    """What the lead wanted, as cleaned-up fields (area, city, property and
    listing type). Taken from Lead Qualification's results when the lead has
    been qualified; otherwise the same word-list extractor is run on the
    enquiry. That extractor is plain code and returns only known values (an
    area from our list, a type from a fixed set), so no customer wording
    survives into what the model is given."""
    # Already scored by Lead Qualification: use that.
    if lead.qualification:
        return lead.qualification
    # Otherwise read the enquiry with the plain-code extractor.
    return rule_based_extract(lead.message or "", listings.known_areas(session))


# Describe the interest in words.
def interest_of(q: dict[str, Any]) -> str:
    """A plain description of what the lead wanted, e.g. 'a house to buy in DHA Phase 5 Lahore'."""
    # "a house", "an apartment"..., or "a property" if unknown.
    kind = {"house": "a house", "apartment": "an apartment", "plot": "a plot",
            "commercial": "commercial space"}.get(q.get("property_type") or "", "a property")
    # The area, or else the city.
    where = q.get("area") or q.get("city")
    # " to buy", " to rent", or nothing.
    goal = {"sale": " to buy", "rent": " to rent"}.get(q.get("listing_type") or "", "")
    # Put it together.
    return f"{kind}{goal}" + (f" in {where}" if where else "")


# Describe the interest in Roman Urdu.
def interest_of_ur(q: dict[str, Any]) -> str:
    """The same description in Roman Urdu, e.g. 'DHA Phase 5 mein ghar khareedne'."""
    # The kind of property in Roman Urdu ("ghar" = house, "plot" = plot...).
    kind = {"house": "ghar", "apartment": "flat", "plot": "plot",
            "commercial": "commercial jagah"}.get(q.get("property_type") or "", "property")
    # The area, or else the city.
    where = q.get("area") or q.get("city")
    # "khareedne" = to buy, "kiraye par lene" = to rent, or just "ke liye".
    goal = {"sale": "khareedne", "rent": "kiraye par lene"}.get(q.get("listing_type") or "")
    # Put it together: "DHA Phase 5 mein ghar khareedne".
    text = f"{where} mein {kind}" if where else kind
    return f"{text} {goal}" if goal else text


# The agent itself.
class CrmFollowupAgent:
    """Proposes CRM updates, merges, deletions and follow-up messages."""

    # Its name.
    name: ClassVar[str] = "crm_followup"
    # It takes "crm" tasks.
    handles: ClassVar[frozenset[str]] = frozenset({"crm"})
    # Its actions go through the gate.
    needs_approval: ClassVar[bool] = True

    # Called by the orchestrator for one task.
    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Work out which job this is and do it."""
        # Which job?
        job = ctx.task.payload.get("job")
        # Job name -> the function that does it.
        jobs = {"stale_review": self._stale_review, "update": self._update, "dedupe": self._dedupe,
                "delete": self._delete, "unsubscribe": self._unsubscribe, "no_reply": self._no_reply}
        # Unknown job: stop with an error.
        if job not in jobs:
            raise ValueError(f"unknown crm job {job!r}; use one of {', '.join(jobs)}")
        # Run the chosen job.
        return jobs[job](ctx)

    # --- stale review -----------------------------------------------------------

    def _stale_review(self, ctx: AgentContext) -> dict[str, Any]:
        """Flag quiet leads and draft one follow-up each (at most followup_batch_limit)."""
        s = ctx.settings
        # Find the quiet leads.
        found = crm.stale_leads(ctx.session, s, ctx.now())
        ctx.log(self.name, "tool_call", {"tool": "crm.stale_leads", "result": [l.id for l in found]})
        # Lists to report back.
        flagged, drafted, skipped = [], [], []
        for lead in found:
            if len(flagged) >= s.followup_batch_limit:
                break  # a safety cap: one run never messages the whole list
            # Already flagged earlier: a follow-up was already drafted then.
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
            # Ask the AI for the message.
            message = self._draft(ctx, lead)
            # Pick the channel: WhatsApp if that is how they came, else SMS; email if no phone.
            channel = ("whatsapp" if lead.channel == "whatsapp" else "sms") if lead.phone else "email"
            # Propose sending it (a human must approve).
            ctx.propose("send_followup", {"lead_id": lead.id, "channel": channel, "message": message})
            drafted.append({"lead_id": lead.id, "channel": channel, "message": message})
        # Report back.
        return {"outcome": "stale_review_done", "flagged": flagged, "followups": drafted, "skipped": skipped}

    def _draft(self, ctx: AgentContext, lead: Lead) -> str:
        """Ask the model for the follow-up text, then check what came back."""
        # First name, or "there".
        first = lead.name.split()[0] if lead.name and lead.name != "Unknown" else "there"
        # What they wanted.
        fields = lead_fields(ctx.session, lead)
        # Their own agent if they have one, else whoever covers their area.
        assignee = ctx.session.get(StaffAgent, lead.assigned_agent_id) if lead.assigned_agent_id else \
            staff.find_agent_for(ctx.session, area=fields.get("area"), city=fields.get("city"))
        agent_name = assignee.name if assignee else "Our team"
        interest = interest_of(fields)
        # Routing on: the cheaper SMALL model writes it.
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

    # --- customers who stopped replying ------------------------------------------

    def _no_reply(self, ctx: AgentContext) -> dict[str, Any]:
        """Draft one reminder for each customer who has not answered us for 2 days."""
        s = ctx.settings
        # Who is due a reminder right now (read-only tool).
        found = followups.due(ctx.session, s, ctx.now())
        ctx.log(self.name, "tool_call", {"tool": "followups.due", "result": [q.lead.id for q in found]})
        drafted = []
        # At most followup_batch_limit per run, so a bug can never message everyone at once.
        for q in found[:s.followup_batch_limit]:
            # Ask the AI for the reminder, in the customer's language.
            message = self._draft_no_reply(ctx, q.lead, q.language)
            # Propose sending it (a person must approve; the gate checks the unsubscribe line).
            ctx.propose("send_followup", {"lead_id": q.lead.id, "channel": q.channel, "message": message})
            drafted.append({"lead_id": q.lead.id, "channel": q.channel, "language": q.language,
                            "message": message})
        # Report back.
        return {"outcome": "no_reply_review_done", "followups": drafted,
                "left_for_next_run": max(0, len(found) - len(drafted))}

    def _draft_no_reply(self, ctx: AgentContext, lead: Lead, lang: str) -> str:
        """Ask the model for the "are you still interested?" reminder, then check what came back."""
        # First name, or "there" ("Assalam o Alaikum there") when we do not know it.
        first = lead.name.split()[0] if lead.name and lead.name != "Unknown" else "there"
        # What they wanted, as cleaned-up facts (never their own words).
        fields = lead_fields(ctx.session, lead)
        # Qualified leads keep the facts one level down, under "fields".
        fields = fields.get("fields", fields) if isinstance(fields, dict) else {}
        # Their interest in the customer's own language.
        interest = interest_of_ur(fields) if lang == language.ROMAN_URDU else interest_of(fields)
        # Routing on: the cheaper SMALL model writes it.
        tier = Tier.SMALL if ctx.settings.model_routing_enabled else Tier.LARGE
        # Only cleaned-up facts go to the model, plus which language to write in.
        text = ctx.model.complete(
            tier=tier, task_id=ctx.task.id, agent=self.name, purpose="draft_no_reply_followup",
            system=f"{NO_REPLY_SYSTEM} {language.instruction(lang)}",
            prompt=f"Customer first name: {first}\nThey were interested in: {interest}",
            stub=lambda: no_reply_draft(first, interest, lang)).text
        # Model output is untrusted: tidy it and keep it short.
        text = (text if isinstance(text, str) else "").replace("**", "").strip()[:MAX_FOLLOWUP_CHARS]
        # Make sure the unsubscribe line is there, in the customer's language (the law requires it).
        if "unsubscribe" not in text.lower():
            line = UNSUBSCRIBE_LINE_UR if lang == language.ROMAN_URDU else UNSUBSCRIBE_LINE
            text = f"{text} {line}".strip()
        ctx.log(self.name, "followup_drafted", {"lead_id": lead.id, "interest": interest, "language": lang,
                                                "reason": "no_reply"})
        return text

    # --- staff requests ---------------------------------------------------------

    def _update(self, ctx: AgentContext) -> dict[str, Any]:
        """Propose a plain field update. The gate refuses unsafe fields (rule 4)."""
        p = ctx.task.payload
        # Pass the request on; the gate checks the fields.
        ctx.propose("crm_update", {"lead_id": p.get("lead_id"), "fields": p.get("fields")})
        return {"outcome": "update_proposed", "lead_id": p.get("lead_id")}

    def _delete(self, ctx: AgentContext) -> dict[str, Any]:
        """Propose deleting a lead. Always waits for an admin."""
        p = ctx.task.payload
        # The reason given, or a placeholder.
        reason = str(p.get("reason") or "").strip() or "no reason given"
        ctx.propose("crm_delete", {"lead_id": p.get("lead_id"), "reason": reason})
        return {"outcome": "delete_proposed", "lead_id": p.get("lead_id")}

    def _dedupe(self, ctx: AgentContext) -> dict[str, Any]:
        """Propose merging each duplicate into the older lead (admin or sales manager decides)."""
        # Find duplicate pairs (at most the batch limit).
        pairs = crm.find_duplicates(ctx.session)[:ctx.settings.followup_batch_limit]
        ctx.log(self.name, "tool_call", {"tool": "crm.find_duplicates",
                                         "result": [{"keep": d.keep, "duplicate": d.duplicate, "match": d.match}
                                                    for d in pairs]})
        # Propose one merge per pair.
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
        # No "stop" word found: nothing to do.
        if not crm.wants_opt_out(message):
            return {"outcome": "no_opt_out_found", "lead_id": p.get("lead_id")}
        # Propose switching "do not contact" on.
        ctx.propose("crm_update", {"lead_id": p.get("lead_id"), "fields": {"do_not_contact": True}})
        return {"outcome": "opt_out_proposed", "lead_id": p.get("lead_id")}
