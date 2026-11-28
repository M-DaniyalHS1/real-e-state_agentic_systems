"""Orchestrator loop: take in a task, pick a sub-agent, call it, collect the result.

Every step is written to the audit log:
    task_received -> agent_selected -> (agent's own events) -> agent_completed -> task_completed
or, on failure:
    task_received -> agent_selected -> agent_failed -> task_failed
    task_received -> no_agent_found -> task_failed

There is no approval gate yet (weeks 3-4). Agents marked needs_approval=True
are refused here until the gate exists, so nothing sensitive can run ungated.
"""
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.agents.base import AgentContext, SubAgent
from app.audit import AuditLog
from app.config import Settings, get_settings
from app.llm import ModelClient, Provider
from app.models import Task, utcnow


@dataclass
class TaskResult:
    task_id: str
    status: str
    agent: str | None
    result: dict[str, Any] | None
    error: str | None = None


class Orchestrator:
    actor = "orchestrator"

    def __init__(
        self,
        session: Session,
        agents: list[SubAgent],
        settings: Settings | None = None,
        provider: Provider | None = None,
    ):
        self.session = session
        self.settings = settings or get_settings()
        self.audit = AuditLog(session)
        self.model = ModelClient(self.audit, self.settings, provider)
        self.agents = agents

    def pick_agent(self, task_type: str) -> SubAgent | None:
        """Week 1 routing is a lookup by task type. Splitting a task across
        several agents and small-model routing come with more agents."""
        for agent in self.agents:
            if task_type in agent.handles:
                return agent
        return None

    def handle(self, task_type: str, payload: dict[str, Any]) -> TaskResult:
        task = Task(id=f"T-{uuid.uuid4().hex[:12]}", type=task_type, payload=payload, status="received")
        self.session.add(task)
        self.audit.append(self.actor, "task_received", {"type": task_type, "payload": payload}, task.id)
        self.session.commit()

        agent = self.pick_agent(task_type)
        if agent is None:
            return self._fail(task, None, "no_agent_found", f"no sub-agent handles task type {task_type!r}")
        if agent.needs_approval:
            return self._fail(task, agent.name, "agent_blocked",
                              f"{agent.name} needs approval and the approval gate is not built yet")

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

        self.audit.append(self.actor, "agent_completed", {"agent": agent.name, "result": result}, task.id)
        task.status, task.result, task.completed_at = "completed", result, utcnow()
        self.audit.append(self.actor, "task_completed", {"agent": agent.name}, task.id)
        self.session.commit()
        return TaskResult(task.id, "completed", agent.name, result)

    def _fail(self, task: Task, agent: str | None, event: str, error: str) -> TaskResult:
        self.audit.append(self.actor, event, {"agent": agent, "error": error}, task.id)
        task.status, task.agent, task.error, task.completed_at = "failed", agent, error, utcnow()
        self.audit.append(self.actor, "task_failed", {"agent": agent}, task.id)
        self.session.commit()
        return TaskResult(task.id, "failed", agent, None, error)


def default_agents() -> list[SubAgent]:
    from app.agents import LeadQualificationAgent

    return [LeadQualificationAgent()]
