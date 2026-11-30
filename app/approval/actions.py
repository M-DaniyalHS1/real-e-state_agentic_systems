"""A proposed action and the "fingerprint" that ties an approval to it.

What it does: when an agent wants to do something in the real world, it
fills in a ProposedAction, like a request form: "send_reply to lead L-0001
on WhatsApp saying ...". action_hash() then makes a fingerprint of that form.

Why: a manager's approval is attached to the fingerprint, not to the form.
If anyone changes even one word of the message after approval, the
fingerprint changes and the approval no longer matches. The fingerprint uses
a secret key, so someone who can edit the database still cannot fake one.
"""
# hashlib makes "fingerprints" (hashes) of data.
import hashlib
# hmac makes fingerprints that also need a secret key, so they cannot be faked.
import hmac
# json turns Python data into text and back.
import json
# dataclass = a simple box of named values; field = set a default for one value.
from dataclasses import dataclass, field
# "Any" = a value of any type.
from typing import Any


# Turns any data into text in one fixed way, so the same data always gives
# exactly the same text (and so exactly the same fingerprint).
def canonical(value: Any) -> str:
    """Write data as text the same way every time, so the fingerprint is stable."""
    # sort_keys: always list fields in A-Z order.
    # separators: no extra spaces.
    # ensure_ascii=False: keep Urdu and other letters as they are.
    # default=str: turn anything unusual (like a date) into plain text.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


# frozen=True: once filled in, the form cannot be changed.
@dataclass(frozen=True)
class ProposedAction:
    """Something an agent wants done in the outside world.

    `agent`, `task_id` and `untrusted` are filled in by the orchestrator, never
    by the agent, so a manipulated model cannot claim to be another agent or
    claim its run was trusted.
    """

    # What kind of action, e.g. "send_reply", "book_viewing", "issue_refund".
    action_type: str
    # Which agent asked for it, e.g. "responder".
    agent: str
    # Which task it belongs to, e.g. "T-0007".
    task_id: str
    # The details, e.g. {"lead_id": "L-0001", "text": "Hello..."}. Empty by default.
    params: dict[str, Any] = field(default_factory=dict)
    # True if the agent read something from an outsider (riskier). True by default, to be safe.
    untrusted: bool = True

    # Collects the parts of the form that the fingerprint must cover.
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


# Makes the fingerprint of an action, using the secret key from the settings.
def action_hash(action: ProposedAction, secret: str) -> str:
    """HMAC-SHA256 over the canonical action. Any change to the type, agent,
    task, params or trust flag gives a different hash. Keyed, so someone who
    can edit the approvals table still cannot forge a matching hash."""
    # Write the action as fixed text, then as bytes (computers hash bytes, not text).
    body = canonical(action.binding_body()).encode("utf-8")
    # Mix the secret key and the action together into a 64-character fingerprint.
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
