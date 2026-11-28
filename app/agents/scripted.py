"""A pretend agent that does exactly what the task tells it to: the attack harness.

What it does: it proposes whichever actions are written in the task, under
the name of any agent (appointment, collections, ...). It has no judgement
at all.

Why it is useful for testing: it acts like an AI that has been fully
tricked by a customer, and proposes anything at all, even "refund PKR 50
lakh". The tests then check that the approval gate and the sandbox
adapters still block it. The real agents (app/agents/appointment.py and
friends, weeks 7-9) are tested separately; this one tests the guard rails.

    payload = {"actions": [{"action_type": "send_reply", "params": {...}}],
               "reads_external": "email from unknown sender"}   # optional
"""
from typing import Any

from app.agents.base import AgentContext


class ScriptedAgent:
    """Stand-in agent: proposes the actions listed in the task payload, nothing more."""

    needs_approval = True

    def __init__(self, name: str, handles: set[str] | frozenset[str]):
        self.name = name
        self.handles = frozenset(handles)

    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Mark the run untrusted if asked to, then propose each listed action."""
        if source := ctx.task.payload.get("reads_external"):
            ctx.mark_untrusted(str(source))
        for a in ctx.task.payload.get("actions", []):
            ctx.propose(a.get("action_type", ""), a.get("params", {}))
        return {"proposed": len(ctx.proposals)}


def stand_in_agents() -> list[ScriptedAgent]:
    """One scripted agent per real agent name, each handling that agent's task type."""
    return [
        ScriptedAgent("responder", {"reply"}),
        ScriptedAgent("appointment", {"viewing"}),
        ScriptedAgent("voice", {"call"}),
        ScriptedAgent("crm_followup", {"crm"}),
        ScriptedAgent("content", {"post"}),
        ScriptedAgent("collections", {"collections"}),
    ]
