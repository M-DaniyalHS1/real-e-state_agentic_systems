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
# Callable = a function we can call (here, the clock).
from collections.abc import Callable
# dataclass = a simple box of named values; field = give one value a default.
from dataclasses import dataclass, field
# datetime = a date and time.
from datetime import datetime
# Typing helpers: Any = any type; ClassVar = belongs to the class; Protocol = "a shape to follow".
from typing import Any, ClassVar, Protocol

# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The tamper-proof diary of everything that happens.
from app.audit import AuditLog
# All the system's switches.
from app.config import Settings
# The one door through which agents talk to an AI model.
from app.llm import ModelClient
# Task = one job (e.g. "reply to this enquiry"); utcnow = the current time.
from app.models import Task, utcnow


# The toolbox for one task.
@dataclass
class AgentContext:
    """Everything an agent needs for one task, plus the list of actions it wants done."""

    # The database connection.
    session: Session
    # The job being worked on.
    task: Task
    # The audit log, for writing down what happened.
    audit: AuditLog
    # The AI model client.
    model: ModelClient
    # The settings.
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

    # An agent calls this to ask for an action, e.g. propose("send_reply", {...}).
    def propose(self, action_type: str, params: dict[str, Any]) -> int:
        """Queue an action for the gate. Returns its index in task.result["actions"].
        The agent cannot name itself, the task or the trust level: the
        orchestrator fills those in."""
        # Add it to the wish list. Nothing happens in the outside world yet.
        self.proposals.append((action_type, params))
        # Return its position in the list (0 for the first, 1 for the second...).
        return len(self.proposals) - 1

    # An agent calls this when it has read something from an outsider.
    def mark_untrusted(self, source: str) -> None:
        """Call whenever the run reads external content (emails, web pages,
        third-party listings). Every proposal of this run then faces the
        stricter untrusted rules."""
        # Only do it the first time (the flag can be raised, never lowered).
        if not self.tainted:
            # Raise the flag.
            self.tainted = True
            # Write in the audit log where the outside content came from.
            self.log("orchestrator", "run_tainted", {"source": source})

    # Shortcut for writing one line about this task in the audit log.
    def log(self, actor: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Write one line about this task to the audit log."""
        # actor = who did it; event_type = what happened; payload = the details.
        self.audit.append(actor=actor, event_type=event_type, payload=payload, task_id=self.task.id)


# The "shape" every agent must have. Python checks agents fit this shape.
class SubAgent(Protocol):
    """The shape every agent follows: a name, the task types it takes, and run()."""

    # The agent's name, e.g. "responder".
    name: ClassVar[str]
    handles: ClassVar[frozenset[str]]  # task types this agent can take
    needs_approval: ClassVar[bool]  # False for read/score-only agents

    # Do the work for one task and return a summary of the result.
    def run(self, ctx: AgentContext) -> dict[str, Any]: ...
