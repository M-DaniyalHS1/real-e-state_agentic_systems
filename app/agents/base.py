"""Interface every sub-agent implements."""
from dataclasses import dataclass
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

    def log(self, actor: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        self.audit.append(actor=actor, event_type=event_type, payload=payload, task_id=self.task.id)


class SubAgent(Protocol):
    name: ClassVar[str]
    handles: ClassVar[frozenset[str]]  # task types this agent can take
    needs_approval: ClassVar[bool]  # False for read/score-only agents

    def run(self, ctx: AgentContext) -> dict[str, Any]: ...
