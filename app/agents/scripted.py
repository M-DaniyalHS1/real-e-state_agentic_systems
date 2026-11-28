"""Scripted stand-in agent.

The Appointment, CRM, Content, Collections and Voice agents come in weeks
7-9; until then this agent plays them (and the Responder, for gate tests):
it proposes exactly the actions listed in the task payload. That makes it the attack harness
too: it behaves like a fully manipulated model that proposes whatever it is
told, and the gate must still hold.

    payload = {"actions": [{"action_type": "send_reply", "params": {...}}],
               "reads_external": "email from unknown sender"}   # optional
"""
from typing import Any

from app.agents.base import AgentContext


class ScriptedAgent:
    needs_approval = True

    def __init__(self, name: str, handles: set[str] | frozenset[str]):
        self.name = name
        self.handles = frozenset(handles)

    def run(self, ctx: AgentContext) -> dict[str, Any]:
        if source := ctx.task.payload.get("reads_external"):
            ctx.mark_untrusted(str(source))
        for a in ctx.task.payload.get("actions", []):
            ctx.propose(a.get("action_type", ""), a.get("params", {}))
        return {"proposed": len(ctx.proposals)}


def stand_in_agents() -> list[ScriptedAgent]:
    """One stand-in per future agent, each handling a task type of its own."""
    return [
        ScriptedAgent("responder", {"reply"}),
        ScriptedAgent("appointment", {"viewing"}),
        ScriptedAgent("voice", {"call"}),
        ScriptedAgent("crm_followup", {"crm"}),
        ScriptedAgent("content", {"post"}),
        ScriptedAgent("collections", {"collections"}),
    ]
