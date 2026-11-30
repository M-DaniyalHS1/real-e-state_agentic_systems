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
# "Any" means a value of any type.
from typing import Any

# AgentContext is the toolbox every agent receives when it runs.
from app.agents.base import AgentContext


# The blueprint for this pretend agent.
class ScriptedAgent:
    """Stand-in agent: proposes the actions listed in the task payload, nothing more."""

    # Everything it proposes must go through the approval gate.
    needs_approval = True

    # Runs when a new ScriptedAgent is made.
    # "name" is which real agent it pretends to be (e.g. "collections");
    # "handles" is the set of task types it accepts (e.g. {"collections"}).
    def __init__(self, name: str, handles: set[str] | frozenset[str]):
        # Remember the name.
        self.name = name
        # Remember the task types, as a set that cannot be changed later.
        self.handles = frozenset(handles)

    # The orchestrator calls run() when it hands this agent a task.
    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Mark the run untrusted if asked to, then propose each listed action."""
        # If the task says "you read something from outside" (e.g. a stranger's email)...
        if source := ctx.task.payload.get("reads_external"):
            # ...flag this run as untrusted, so stricter approval rules apply.
            ctx.mark_untrusted(str(source))
        # Go through every action written in the task...
        for a in ctx.task.payload.get("actions", []):
            # ...and propose it, exactly as written, with no judgement at all.
            ctx.propose(a.get("action_type", ""), a.get("params", {}))
        # Report how many actions were proposed.
        return {"proposed": len(ctx.proposals)}


# Builds a full fake team: one scripted agent for each real agent's name.
def stand_in_agents() -> list[ScriptedAgent]:
    """One scripted agent per real agent name, each handling that agent's task type."""
    # Each line: (agent name, the task type it takes).
    return [
        # Pretends to be the reply writer; takes "reply" tasks.
        ScriptedAgent("responder", {"reply"}),
        # Pretends to be the viewing booker.
        ScriptedAgent("appointment", {"viewing"}),
        # Pretends to be the phone agent.
        ScriptedAgent("voice", {"call"}),
        # Pretends to be the customer-records agent.
        ScriptedAgent("crm_followup", {"crm"}),
        # Pretends to be the social media post writer.
        ScriptedAgent("content", {"post"}),
        # Pretends to be the rent and refunds agent.
        ScriptedAgent("collections", {"collections"}),
    ]
