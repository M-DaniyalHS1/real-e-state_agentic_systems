"""The AI sub-agents: the specialist "team members" the orchestrator hands work to.

    base.py                the shared toolbox and the shape every agent follows
    lead_qualification.py  scores a new enquiry and picks a staff member for it
    responder.py           drafts a grounded reply to a customer's question
    scripted.py            stand-in for agents still to be built (weeks 7-9)
"""
from app.agents.base import AgentContext, SubAgent
from app.agents.lead_qualification import LeadQualificationAgent
from app.agents.responder import ResponderAgent

__all__ = ["AgentContext", "SubAgent", "LeadQualificationAgent", "ResponderAgent"]
