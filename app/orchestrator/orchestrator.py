"""Orchestrator loop: take in a task, pick a sub-agent, call it, pass every
action it proposes through the Approval Agent, collect the result.

Every step is written to the audit log:
    task_received -> agent_selected -> (agent's own events) -> agent_completed
        -> for each proposed action: gate_evaluated -> action_executed
                                                     | action_denied
                                                     | approval_requested
        -> task_completed, or task_awaiting_approval while any action is held
or, on failure:
    task_received -> agent_selected -> agent_failed -> task_failed
    task_received -> no_agent_found -> task_failed

A held task is finished by resume(), which runs after a human decides or the
sweeper expires the approval. Agents never call the outside world
themselves: they propose, and only the orchestrator holds the executor.
"""
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.agents.base import AgentContext, SubAgent
from app.approval.actions import ProposedAction
from app.approval.gate import ApprovalGate, GateRefusal, stored_action
from app.approval.rules import Outcome
from app.audit import AuditLog
from app.config import Settings, get_settings
from app.llm import ModelClient, Provider
from app.models import Approval, Task, utcnow
from app.tools.actions import SandboxExecutor


@dataclass
class TaskResult:
    task_id: str
    status: str
    agent: str | None
    result: dict[str, Any] | None
    error: str | None = None
    actions: list[dict[str, Any]] = field(default_factory=list)


class Orchestrator:
    actor = "orchestrator"

    def __init__(
        self,
        session: Session,
        agents: list[SubAgent],
        settings: Settings | None = None,
        provider: Provider | None = None,
        now: Callable[[], datetime] = utcnow,
    ):
        self.session = session
        self.settings = settings or get_settings()
        self.audit = AuditLog(session)
        self.model = ModelClient(self.audit, self.settings, provider)
        self.agents = agents
        self.gate = ApprovalGate(session, self.audit, self.settings, now=now)
        self.executor = SandboxExecutor(session, self.audit, self.settings, now=now)

    def pick_agent(self, task_type: str) -> SubAgent | None:
        """Routing is a lookup by task type. Splitting a task across several
        agents and small-model routing come with more agents."""
        for agent in self.agents:
            if task_type in agent.handles:
                return agent
        return None

    def handle(self, task_type: str, payload: dict[str, Any], *, trusted: bool = False) -> TaskResult:
        """Run one task. `trusted` is only for tasks raised inside the agency
        (staff, scheduler). Anything from the public API is untrusted."""
        task = Task(id=f"T-{uuid.uuid4().hex[:12]}", type=task_type, payload=payload,
                    status="received", untrusted=not trusted)
        self.session.add(task)
        self.audit.append(self.actor, "task_received",
                          {"type": task_type, "payload": payload, "untrusted": not trusted}, task.id)
        self.session.commit()

        agent = self.pick_agent(task_type)
        if agent is None:
            return self._fail(task, None, "no_agent_found", f"no sub-agent handles task type {task_type!r}")

        task.status, task.agent = "running", agent.name
        self.audit.append(self.actor, "agent_selected", {"agent": agent.name}, task.id)
        self.session.commit()

        ctx = AgentContext(self.session, task, self.audit, self.model, self.settings)
        try:
            result = agent.run(ctx)
        except Exception as exc:  # an agent failure must never crash the loop
            # Discard the agent's partial writes, then record the failure.
            self.session.rollback()
            task = self.session.get(Task, task.id)
            assert task is not None
            return self._fail(task, agent.name, "agent_failed", f"{type(exc).__name__}: {exc}")

        # The trust level comes from how the task arrived, plus anything the
        # run read. An agent that edits ctx.task cannot lower it.
        untrusted = (not trusted) or ctx.tainted
        task.untrusted = untrusted
        self.audit.append(self.actor, "agent_completed", {"agent": agent.name, "result": result}, task.id)

        actions = [self._gate(ProposedAction(a_type, agent.name, task.id, params, untrusted), i)
                   for i, (a_type, params) in enumerate(ctx.proposals)]
        task.result = {**result, "actions": actions} if actions else result
        if any(a["status"] == "pending" for a in actions):
            task.status = "awaiting_approval"
            self.audit.append(self.actor, "task_awaiting_approval", {
                "approvals": [a["approval_id"] for a in actions if a["status"] == "pending"]}, task.id)
            self.session.commit()
            return TaskResult(task.id, "awaiting_approval", agent.name, task.result, None, actions)

        self._complete(task)
        self.session.commit()
        return TaskResult(task.id, "completed", agent.name, task.result, None, actions)

    def _gate(self, action: ProposedAction, index: int) -> dict[str, Any]:
        entry: dict[str, Any] = {"index": index, "action_type": action.action_type}
        verdict = self.gate.evaluate(action)
        entry.update(rule=verdict.rule, reason=verdict.reason)
        if verdict.outcome is Outcome.ALLOW:
            try:
                done = self.executor.execute(action, self.gate.allow(action, verdict))
                entry.update(status="executed", executed_id=done.id)
            except GateRefusal as r:
                entry.update(status="denied", rule=r.code, reason=r.reason)
        elif verdict.outcome is Outcome.HOLD:
            appr = self.gate.request(action, verdict)
            entry.update(status="pending", approval_id=appr.id, roles=appr.required_roles,
                         expires_at=appr.expires_at.isoformat())
        else:
            self.audit.append(self.actor, "action_denied", {
                "action_type": action.action_type, "rule": verdict.rule, "reason": verdict.reason}, action.task_id)
            entry.update(status="denied")
        return entry

    def resume(self, approval_id: str) -> TaskResult | None:
        """Carry a held action forward once its approval has been decided or
        has expired. Approved: consume it and execute. Rejected or expired:
        the action is denied. Finishes the task when nothing is left pending."""
        appr = self.session.get(Approval, approval_id)
        if appr is None:
            return None
        task = self.session.get(Task, appr.task_id)
        if task is None or task.status != "awaiting_approval" or appr.status == "pending":
            return None
        actions = [dict(a) for a in (task.result or {}).get("actions", [])]
        entry = next((a for a in actions if a.get("approval_id") == appr.id), None)
        if entry is None or entry["status"] != "pending":
            return None

        if appr.status == "approved":
            action = stored_action(appr)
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

        task.result = {**(task.result or {}), "actions": actions}
        if not any(a["status"] == "pending" for a in actions):
            self._complete(task)
        self.session.commit()
        return TaskResult(task.id, task.status, task.agent, task.result, None, actions)

    def _complete(self, task: Task) -> None:
        task.status, task.completed_at = "completed", utcnow()
        self.audit.append(self.actor, "task_completed", {"agent": task.agent}, task.id)

    def _fail(self, task: Task, agent: str | None, event: str, error: str) -> TaskResult:
        self.audit.append(self.actor, event, {"agent": agent, "error": error}, task.id)
        task.status, task.agent, task.error, task.completed_at = "failed", agent, error, utcnow()
        self.audit.append(self.actor, "task_failed", {"agent": agent}, task.id)
        self.session.commit()
        return TaskResult(task.id, "failed", agent, None, error)


def default_agents() -> list[SubAgent]:
    from app.agents import LeadQualificationAgent

    return [LeadQualificationAgent()]
