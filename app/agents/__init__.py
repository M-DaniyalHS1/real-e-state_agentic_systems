"""The AI sub-agents: the specialist "team members" the orchestrator hands work to.

    base.py                the shared toolbox and the shape every agent follows
    lead_qualification.py  scores a new enquiry and picks a staff member for it
    responder.py           drafts a grounded reply to a customer's question
    appointment.py         offers viewing slots, books viewings, sends reminders
    crm_followup.py        keeps lead records tidy, follows up quiet leads
    content.py             drafts listing posts for social media and portals
    collections.py         rent and commission reminders, refunds
    voice.py               answers calls (text stand-in), discloses AI, hands over
    kpi_report.py          the weekly KPI and Cost Report (read-only, no AI model)
    scripted.py            a "fully tricked" stand-in agent, used by the gate tests
"""
# Bring the main pieces up to this folder's level, so other files can write
# "from app.agents import X" instead of naming the exact file.
from app.agents.appointment import AppointmentAgent
from app.agents.base import AgentContext, SubAgent
from app.agents.collections import CollectionsAgent
from app.agents.content import ContentAgent
from app.agents.crm_followup import CrmFollowupAgent
from app.agents.kpi_report import KpiReportAgent
from app.agents.lead_qualification import LeadQualificationAgent
from app.agents.responder import ResponderAgent
from app.agents.voice import VoiceAgent

# __all__ = the names this folder offers to the rest of the project.
# If you add a new piece above, add its name here too.
__all__ = ["AgentContext", "SubAgent", "LeadQualificationAgent", "ResponderAgent", "AppointmentAgent",
           "CrmFollowupAgent", "ContentAgent", "CollectionsAgent", "VoiceAgent", "KpiReportAgent"]
