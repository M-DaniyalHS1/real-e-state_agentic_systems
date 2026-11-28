"""A proposed action and the "fingerprint" that ties an approval to it.

What it does: when an agent wants to do something in the real world, it
fills in a ProposedAction, like a request form: "send_reply to lead L-0001
on WhatsApp saying ...". action_hash() then makes a fingerprint of that form.

Why: a manager's approval is attached to the fingerprint, not to the form.
If anyone changes even one word of the message after approval, the
fingerprint changes and the approval no longer matches. The fingerprint uses
a secret key, so someone who can edit the database still cannot fake one.
"""
import hashlib
import hmac
import json
from dataclasses import dataclass, field
from typing import Any


def canonical(value: Any) -> str:
    """Write data as text the same way every time, so the fingerprint is stable."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


@dataclass(frozen=True)
class ProposedAction:
    """Something an agent wants done in the outside world.

    `agent`, `task_id` and `untrusted` are filled in by the orchestrator, never
    by the agent, so a manipulated model cannot claim to be another agent or
    claim its run was trusted.
    """

    action_type: str
    agent: str
    task_id: str
    params: dict[str, Any] = field(default_factory=dict)
    untrusted: bool = True

    def binding_body(self) -> dict[str, Any]:
        """The parts of the action that the fingerprint covers."""
        # Round-trip through JSON so the hash covers exactly what is stored.
        return json.loads(canonical({
            "action_type": self.action_type,
            "agent": self.agent,
            "task_id": self.task_id,
            "params": self.params,
            "untrusted": self.untrusted,
        }))


def action_hash(action: ProposedAction, secret: str) -> str:
    """HMAC-SHA256 over the canonical action. Any change to the type, agent,
    task, params or trust flag gives a different hash. Keyed, so someone who
    can edit the approvals table still cannot forge a matching hash."""
    body = canonical(action.binding_body()).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
