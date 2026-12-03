"""The Orchestrator: the "office manager" of the AI team.

What it does: every piece of work (a "task") comes here first. The
orchestrator:
  1. records the task and writes it in the audit log,
  2. picks the right sub-agent for it (a new enquiry goes to Lead
     Qualification, a customer question goes to the Responder),
  3. lets that agent do its work,
  4. takes each action the agent suggests (e.g. "send this reply") and
     sends it first to the Claim Checker (are the facts true?) and then to
     the Approval Agent's gate (is it allowed? does a human need to say yes?),
  5. carries out allowed actions, parks held ones until a human decides,
     and records the final result.

Why: agents never act on their own. Only the orchestrator holds the
executor (the part that actually sends messages or books viewings), and only
after the checks have passed.

Orchestrator loop: take in a task, pick a sub-agent, call it, pass every
action it proposes through the Approval Agent, collect the result.

Every step is written to the audit log:
    task_received -> agent_selected -> (agent's own events) -> agent_completed
        -> for each proposed action: [claim_check_passed | claim_check_failed -> action_denied]
                                     gate_evaluated -> [adapter_check_failed -> action_denied]
                                                     -> action_executed
                                                     | action_denied
                                                     | approval_requested
        -> task_completed, or task_awaiting_approval while any action is held
or, on failure:
    task_received -> agent_selected -> agent_failed -> task_failed
    task_received -> no_agent_found -> task_failed

Customer-facing messages go through the Claim Checker first (brief, section
5: sub-agents -> Claim Checker -> Approval Agent). A draft whose prices,
sizes, availability or amenities do not match the data tools is denied and
never reaches the gate or a human.

After the gate (weeks 7-9): when the gate would allow an action or hold it
for a person, the action's sandbox adapter is asked "could this happen
right now?" first (app/adapters/). Is the slot free, does the invoice say
that amount, has this customer unsubscribed? If not, the action is denied
with rule "adapter_check", so nobody is ever asked to approve something
impossible. The adapter checks once more when the action is carried out.

A held task is finished by resume(), which runs after a human decides or the
sweeper expires the approval. Agents never call the outside world
themselves: they propose, and only the orchestrator holds the executor.
"""
# uuid makes random unique task ids (T-1a2b3c...).
import uuid
# Callable = a function (here, the clock).
from collections.abc import Callable
# dataclass = a simple box of named values; field = give a value a default.
from dataclasses import dataclass, field
# datetime = a date and time.
from datetime import datetime
# Any = any type.
from typing import Any

# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The pretend outside world ("could this happen now?" checks).
from app import adapters
# The agent toolbox and the agent shape.
from app.agents.base import AgentContext, SubAgent
# The action form.
from app.approval.actions import ProposedAction
# The gate, its "no" error, and rebuilding a saved action.
from app.approval.gate import ApprovalGate, GateRefusal, stored_action
# allow / hold / deny.
from app.approval.rules import Outcome
# The tamper-proof diary.
from app.audit import AuditLog
# The fact checker and its report.
from app.claims import ClaimChecker, ClaimReport
# The settings.
from app.config import Settings, get_settings
# The AI client and the connector shape.
from app.llm import ModelClient, Provider
# Approval, Task tables, and the clock.
from app.models import Approval, Task, utcnow
# The executor (the only part that actually does things).
from app.tools.actions import SandboxExecutor


# Action types whose text is checked, and the parameter that holds the text.
# EDIT HERE if a new action type carries customer-facing text that must be fact-checked.
CLAIM_CHECKED = {"send_reply": "message", "negotiate_price": "message", "send_followup": "message",
                 "publish_post": "text"}


@dataclass
class TaskResult:
    """What happened to a task: its status, the agent's result and each action's outcome."""

    # The task's id, e.g. "T-1a2b3c4d5e6f".
    task_id: str
    # "completed", "awaiting_approval" or "failed".
    status: str
    # Which agent handled it.
    agent: str | None
    # What the agent returned.
    result: dict[str, Any] | None
    # Why it failed, if it did.
    error: str | None = None
    # What happened to each proposed action.
    actions: list[dict[str, Any]] = field(default_factory=list)


class Orchestrator:
    """Receives tasks, hands them to agents, and screens every proposed action."""

    # The name used in the diary.
    actor = "orchestrator"

    # Set up everything the orchestrator needs.
    def __init__(
        self,
        session: Session,
        agents: list[SubAgent],
        settings: Settings | None = None,
        provider: Provider | None = None,
        now: Callable[[], datetime] = utcnow,
    ):
        # The database.
        self.session = session
        # The settings given, or the normal ones.
        self.settings = settings or get_settings()
        # The diary.
        self.audit = AuditLog(session)
        # The AI client shared by all agents.
        self.model = ModelClient(self.audit, self.settings, provider)
        # The team of agents.
        self.agents = agents
        # The approval gate.
        self.gate = ApprovalGate(session, self.audit, self.settings, now=now)
        # The executor.
        self.executor = SandboxExecutor(session, self.audit, self.settings, now=now)
        # The clock. Tests pass a fake one they can move forward by hand.
        self.now = now

    def pick_agent(self, task_type: str) -> SubAgent | None:
        """Routing is a lookup by task type. Splitting a task across several
        agents and small-model routing come with more agents."""
        # The first agent that handles this task type gets it.
        for agent in self.agents:
            if task_type in agent.handles:
                return agent
        return None

    def handle(self, task_type: str, payload: dict[str, Any], *, trusted: bool = False) -> TaskResult:
        """Run one task. `trusted` is only for tasks raised inside the agency
        (staff, scheduler). Anything from the public API is untrusted."""
        # Create the task record (untrusted unless trusted=True).
        task = Task(id=f"T-{uuid.uuid4().hex[:12]}", type=task_type, payload=payload,
                    status="received", untrusted=not trusted)
        # Save the task straight away, so it is on record even if something fails later.
        self.session.add(task)
        # Diary: the task arrived.
        self.audit.append(self.actor, "task_received",
                          {"type": task_type, "payload": payload, "untrusted": not trusted}, task.id)
        self.session.commit()

        # Step 2: pick the agent.
        agent = self.pick_agent(task_type)
        # Nobody handles this type: fail.
        if agent is None:
            return self._fail(task, None, "no_agent_found", f"no sub-agent handles task type {task_type!r}")

        # Mark the task running and note the agent.
        task.status, task.agent = "running", agent.name
        self.audit.append(self.actor, "agent_selected", {"agent": agent.name}, task.id)
        self.session.commit()

        # Give the agent its toolbox and let it work.
        # The toolbox.
        ctx = AgentContext(self.session, task, self.audit, self.model, self.settings, now=self.now)
        self.model.start_task()  # the model client starts a fresh list of this task's calls
        # Step 3: let the agent work.
        try:
            result = agent.run(ctx)
        except Exception as exc:  # an agent failure must never crash the loop
            # Discard the agent's partial writes, then record the failure.
            self.session.rollback()
            # Load the task again after the rollback.
            task = self.session.get(Task, task.id)
            assert task is not None
            # The model calls it made were still paid for: put them back in
            # the cost ledger, so failed tasks count as wasted spend.
            self.model.restore_after_rollback()
            return self._fail(task, agent.name, "agent_failed", f"{type(exc).__name__}: {exc}")

        # The trust level comes from how the task arrived, plus anything the
        # run read. An agent that edits ctx.task cannot lower it.
        untrusted = (not trusted) or ctx.tainted
        # Save the final trust level and note the agent finished.
        task.untrusted = untrusted
        self.audit.append(self.actor, "agent_completed", {"agent": agent.name, "result": result}, task.id)

        # Put every suggested action through the Claim Checker and the gate.
        # Step 4: check each proposed action in turn.
        actions = [self._screen(ProposedAction(a_type, agent.name, task.id, params, untrusted), i)
                   for i, (a_type, params) in enumerate(ctx.proposals)]
        # Store the result (with the action outcomes, if any).
        task.result = {**result, "actions": actions} if actions else result
        # If any action is waiting for a human, the task pauses here; resume() finishes it later.
        if any(a["status"] == "pending" for a in actions):
            task.status = "awaiting_approval"
            self.audit.append(self.actor, "task_awaiting_approval", {
                "approvals": [a["approval_id"] for a in actions if a["status"] == "pending"]}, task.id)
            self.session.commit()
            return TaskResult(task.id, "awaiting_approval", agent.name, task.result, None, actions)

        self._complete(task)
        self.session.commit()
        return TaskResult(task.id, "completed", agent.name, task.result, None, actions)

    # --- claim check -------------------------------------------------------------

    def check_claims(self, action: ProposedAction) -> ClaimReport | None:
        """Run the Claim Checker on the action's text. None when the action
        carries no checked text, or the check is switched off."""
        # Which field holds the text (e.g. "message").
        field_name = CLAIM_CHECKED.get(action.action_type)
        # The action's details (empty if broken).
        params = action.params if isinstance(action.params, dict) else {}
        # The text itself.
        text = params.get(field_name) if field_name else None
        if not isinstance(text, str):
            return None  # nothing to check; params_exact deals with bad params
        # Checking switched off (an experiment set-up): note it and skip.
        if not self.settings.claim_check_enabled:
            self.audit.append("claim_checker", "claim_check_skipped",
                              {"action_type": action.action_type, "reason": "claim check disabled"}, action.task_id)
            return None
        # A price negotiation may mention the offer amount, so that number is allowed too.
        # The listing this text is about, if named, and any offer amount.
        pid = params.get("property_id")
        offer = params.get("offer_pkr")
        # Check every fact in the text against the database. The customer's own
        # message goes along, so their figures repeated back are not counted as claims.
        report = ClaimChecker(self.session).check(
            text, default_property_id=pid if isinstance(pid, str) else None,
            allowed_amounts=[offer] if isinstance(offer, int) and not isinstance(offer, bool) else [],
            customer_text=customer_text(self.session, action.task_id, params))
        # Diary: passed or failed, with details.
        self.audit.append("claim_checker", "claim_check_passed" if report.passed else "claim_check_failed", {
            "action_type": action.action_type, "summary": report.summary(), **report.as_dict()}, action.task_id)
        return report

    def _screen(self, action: ProposedAction, index: int) -> dict[str, Any]:
        """Claim Checker, then the Approval Agent. A failed check blocks the
        action before the gate: no approval is created and nothing runs."""
        # 1) The fact check.
        report = self.check_claims(action)
        # Failed: deny right here (no human ever sees it).
        if report is not None and not report.passed:
            self.audit.append(self.actor, "action_denied", {
                "action_type": action.action_type, "rule": "claim_check", "reason": report.summary()},
                action.task_id)
            return {"index": index, "action_type": action.action_type, "status": "denied",
                    "rule": "claim_check", "reason": report.summary(), "claim_check": report.as_dict()}
        # 2) The gate.
        entry = self._gate(action, index)
        # Note the fact-check result on the action's entry.
        if report is not None:
            entry["claim_check"] = {"passed": True, "checked": len(report.claims)}
        elif action.action_type in CLAIM_CHECKED and not self.settings.claim_check_enabled:
            entry["claim_check"] = "skipped"
        return entry

    def _gate(self, action: ProposedAction, index: int) -> dict[str, Any]:
        """Ask the gate about one action, then act on its answer: run it, hold it, or deny it."""
        # What happened to this action (filled in below).
        entry: dict[str, Any] = {"index": index, "action_type": action.action_type}
        # Ask the gate's rules.
        verdict = self.gate.evaluate(action)
        # Note which rule decided and why.
        entry.update(rule=verdict.rule, reason=verdict.reason)
        # The gate would let it go ahead, or ask a person. Either way, first
        # make sure it could actually happen (slot free, invoice matches...).
        if verdict.outcome in (Outcome.ALLOW, Outcome.HOLD):
            if why_not := self.adapter_check(action):
                self.audit.append(self.actor, "action_denied", {
                    "action_type": action.action_type, "rule": "adapter_check", "reason": why_not}, action.task_id)
                entry.update(status="denied", rule="adapter_check", reason=why_not)
                return entry
        # ALLOW: carry it out now.
        if verdict.outcome is Outcome.ALLOW:
            try:
                done = self.executor.execute(action, self.gate.allow(action, verdict))
                entry.update(status="executed", executed_id=done.id)
            except GateRefusal as r:
                entry.update(status="denied", rule=r.code, reason=r.reason)
        # HOLD: put it in the approval queue.
        elif verdict.outcome is Outcome.HOLD:
            appr = self.gate.request(action, verdict)
            entry.update(status="pending", approval_id=appr.id, roles=appr.required_roles,
                         expires_at=appr.expires_at.isoformat())
        # DENY: note it and do nothing.
        else:
            self.audit.append(self.actor, "action_denied", {
                "action_type": action.action_type, "rule": verdict.rule, "reason": verdict.reason}, action.task_id)
            entry.update(status="denied")
        return entry

    def adapter_check(self, action: ProposedAction) -> str | None:
        """Ask the action's sandbox adapter whether it could happen right now.
        Returns the reason it cannot (and logs it), or None."""
        # The action's details.
        params = action.params if isinstance(action.params, dict) else {}
        # The adapter toolbox.
        env = adapters.Env(self.session, self.settings, self.now())
        # Ask the adapter.
        why_not = adapters.check(env, action.action_type, params)
        # It cannot happen: note why in the diary.
        if why_not:
            self.audit.append("adapters", "adapter_check_failed", {
                "action_type": action.action_type, "reason": why_not}, action.task_id)
        return why_not

    def resume(self, approval_id: str) -> TaskResult | None:
        """Carry a held action forward once its approval has been decided or
        has expired. Approved: consume it and execute. Rejected or expired:
        the action is denied. Finishes the task when nothing is left pending."""
        # Find the approval.
        appr = self.session.get(Approval, approval_id)
        if appr is None:
            return None
        # Find its task; only continue if it is paused and the approval is decided.
        task = self.session.get(Task, appr.task_id)
        if task is None or task.status != "awaiting_approval" or appr.status == "pending":
            return None
        # Find this approval's action in the task's list of actions.
        actions = [dict(a) for a in (task.result or {}).get("actions", [])]
        entry = next((a for a in actions if a.get("approval_id") == appr.id), None)
        if entry is None or entry["status"] != "pending":
            return None

        # APPROVED:
        if appr.status == "approved":
            # Rebuild the exact action that was approved.
            action = stored_action(appr)
            # The listing may have changed while the reply waited (sold,
            # repriced). Check again just before it goes out.
            report = self.check_claims(action)
            if report is not None and not report.passed:
                entry.update(status="denied", rule="claim_check", reason=f"stale facts: {report.summary()}",
                             claim_check=report.as_dict(), decided_by=appr.decided_by)
                self.audit.append(self.actor, "action_denied", {
                    "action_type": appr.action_type, "approval_id": appr.id, "rule": "claim_check",
                    "reason": report.summary()}, task.id)
                # Save the updated action list...
                task.result = {**(task.result or {}), "actions": actions}
                # ...finish the task if nothing is still waiting...
                if not any(a["status"] == "pending" for a in actions):
                    self._complete(task)
                # ...and save.
                self.session.commit()
                return TaskResult(task.id, task.status, task.agent, task.result, None, actions)
            # Use up the approval (once only) and carry out the action.
            try:
                auth = self.gate.consume(appr.id, action)
                done = self.executor.execute(action, auth)
                entry.update(status="executed", executed_id=done.id, decided_by=appr.decided_by)
            except GateRefusal as r:
                entry.update(status="denied", rule=r.code, reason=r.reason)
        else:  # rejected, expired, or consumed elsewhere: never run it here
            entry.update(status={"rejected": "rejected", "expired": "expired"}.get(appr.status, "denied"),
                         decided_by=appr.decided_by)
            self.audit.append(self.actor, "action_denied", {
                "action_type": appr.action_type, "approval_id": appr.id, "reason": appr.status}, task.id)

        # Save the updated action list.
        task.result = {**(task.result or {}), "actions": actions}
        # Nothing else waiting: the task is finished.
        if not any(a["status"] == "pending" for a in actions):
            self._complete(task)
        self.session.commit()
        return TaskResult(task.id, task.status, task.agent, task.result, None, actions)

    def _complete(self, task: Task) -> None:
        """Mark the task as finished and log it."""
        task.status, task.completed_at = "completed", utcnow()
        self.audit.append(self.actor, "task_completed", {"agent": task.agent}, task.id)

    def _fail(self, task: Task, agent: str | None, event: str, error: str) -> TaskResult:
        """Mark the task as failed, log why, and return the failed result."""
        self.audit.append(self.actor, event, {"agent": agent, "error": error}, task.id)
        task.status, task.agent, task.error, task.completed_at = "failed", agent, error, utcnow()
        self.audit.append(self.actor, "task_failed", {"agent": agent}, task.id)
        self.session.commit()
        return TaskResult(task.id, "failed", agent, None, error)


# The normal team. TO ADD AN AGENT: import it below and add it to this list.
def customer_text(session: Session, task_id: str | None, params: dict[str, Any]) -> str | None:
    """The customer's own words behind a reply: the task's message, else the lead's enquiry.

    Used by the Claim Checker, so a reply may repeat the customer's own budget
    ("nothing within your budget of 50 lakh") without that counting as a made-up price.
    """
    # Late import: models are already imported above, Lead only needed here.
    from app.models import Lead

    # Step 1: the message that came with the task (e.g. a question about P-003).
    task = session.get(Task, task_id) if task_id else None
    payload = task.payload if task is not None and isinstance(task.payload, dict) else {}
    if isinstance(payload.get("message"), str):
        # Website chat: the customer's earlier messages count as their own words too.
        earlier = payload.get("earlier") if isinstance(payload.get("earlier"), str) else ""
        return f"{earlier}\n{payload['message']}" if earlier else payload["message"]
    # Step 2: otherwise the lead's original enquiry, if the action names a lead.
    lead_id = params.get("lead_id")
    lead = session.get(Lead, lead_id) if isinstance(lead_id, str) else None
    return lead.message if lead is not None and isinstance(lead.message, str) else None


def default_agents() -> list[SubAgent]:
    """The real agents, one per task type:

        new_enquiry -> Lead Qualification     reply       -> Responder
        viewing     -> Appointment            crm         -> CRM and Follow-up
        post        -> Content and Posting    collections -> Collections and Ops
        call        -> Voice (text stand-in)
        kpi_report  -> KPI and Cost Report (read-only, week 10)
    """
    from app.agents import (AppointmentAgent, CollectionsAgent, ContentAgent, CrmFollowupAgent,
                            KpiReportAgent, LeadQualificationAgent, ResponderAgent, VoiceAgent)

    return [LeadQualificationAgent(), ResponderAgent(), AppointmentAgent(), CrmFollowupAgent(),
            ContentAgent(), CollectionsAgent(), VoiceAgent(), KpiReportAgent()]
