"""What every AI sub-agent looks like, and the toolbox it is given.

What it does: defines two things.
  * AgentContext: the "toolbox" handed to an agent for one task. It holds
    the database, the task itself, the audit log, the model client and the
    settings.
  * SubAgent: the shape every agent must have: a name, the task types it
    handles, and a run() method.

The key idea: agents can only *suggest* actions with propose(). They cannot
send a WhatsApp message or book a viewing themselves. The orchestrator takes
the suggestions and passes each one through the Approval Agent's gate.

Interface every sub-agent implements."""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Protocol

from sqlalchemy.orm import Session

from app.audit import AuditLog
from app.config import Settings
from app.llm import ModelClient
from app.models import Task, utcnow


@dataclass
class AgentContext:
    """Everything an agent needs for one task, plus the list of actions it wants done."""

    session: Session
    task: Task
    audit: AuditLog
    model: ModelClient
    settings: Settings
    # Actions the agent wants carried out. Agents never act on the outside
    # world themselves: the orchestrator passes each proposal through the
    # Approval Agent once run() returns.
    proposals: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    # Set when the run reads content from outside the agency. It can only be
    # raised, and the orchestrator also keeps its own copy of the task's flag.
    tainted: bool = False
    # The clock (naive UTC). Agents call ctx.now() instead of reading the
    # system time, so tests can pretend it is any day they like.
    now: Callable[[], datetime] = utcnow

    def propose(self, action_type: str, params: dict[str, Any]) -> int:
        """Queue an action for the gate. Returns its index in task.result["actions"].
        The agent cannot name itself, the task or the trust level: the
        orchestrator fills those in."""
        self.proposals.append((action_type, params))
        return len(self.proposals) - 1

    def mark_untrusted(self, source: str) -> None:
        """Call whenever the run reads external content (emails, web pages,
        third-party listings). Every proposal of this run then faces the
        stricter untrusted rules."""
        if not self.tainted:
            self.tainted = True
            self.log("orchestrator", "run_tainted", {"source": source})

    def log(self, actor: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Write one line about this task to the audit log."""
        self.audit.append(actor=actor, event_type=event_type, payload=payload, task_id=self.task.id)


class SubAgent(Protocol):
    """The shape every agent follows: a name, the task types it takes, and run()."""

    name: ClassVar[str]
    handles: ClassVar[frozenset[str]]  # task types this agent can take
    needs_approval: ClassVar[bool]  # False for read/score-only agents

    # Do the work for one task and return a summary of the result.
    def run(self, ctx: AgentContext) -> dict[str, Any]: ...
