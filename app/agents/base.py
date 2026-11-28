"""Interface every sub-agent implements."""
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol

from sqlalchemy.orm import Session

from app.audit import AuditLog
from app.config import Settings
from app.llm import ModelClient
from app.models import Task


@dataclass
class AgentContext:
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
        self.audit.append(actor=actor, event_type=event_type, payload=payload, task_id=self.task.id)


class SubAgent(Protocol):
    name: ClassVar[str]
    handles: ClassVar[frozenset[str]]  # task types this agent can take
    needs_approval: ClassVar[bool]  # False for read/score-only agents

    def run(self, ctx: AgentContext) -> dict[str, Any]: ...
