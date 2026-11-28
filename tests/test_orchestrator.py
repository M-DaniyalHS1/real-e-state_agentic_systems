"""Tests for the orchestrator: a task reaches the right agent, failures are
recorded instead of crashing, and every step lands in the audit log.
"""
from typing import ClassVar

from app.audit import AuditLog
from app.models import Lead, Task
from app.orchestrator import Orchestrator


def event_types(session, task_id):
    return [e.event_type for e in AuditLog(session).events(task_id)]


def test_enquiry_runs_end_to_end_and_is_fully_logged(orchestrator, session):
    message = "Salam, I want to buy a 2 bed flat in Gulshan-e-Iqbal, budget 1.5 crore, urgent please."
    result = orchestrator.handle("new_enquiry", {"name": "Test Buyer", "phone": "+92 300 0000999",
                                                 "channel": "web_form", "message": message})

    assert result.status == "completed"
    assert result.agent == "lead_qualification"
    r = result.result
    assert r["tier"] == "hot"
    assert r["fields"]["area"] == "Gulshan-e-Iqbal"
    assert r["assigned_agent_id"] == "S-04"

    lead = session.get(Lead, r["lead_id"])
    assert lead.message == message and lead.score == r["score"]
    task = session.get(Task, result.task_id)
    assert task.status == "completed" and task.completed_at is not None

    assert event_types(session, result.task_id) == [
        "task_received", "agent_selected", "lead_created", "model_call", "fields_extracted",
        "tool_call", "lead_scored", "lead_routed", "agent_completed", "task_completed",
    ]
    model_call = next(e for e in AuditLog(session).events(result.task_id) if e.event_type == "model_call")
    assert model_call.payload["agent"] == "lead_qualification"
    assert model_call.payload["tier"] == "small"
    assert AuditLog(session).verify().ok


def test_unknown_task_type_fails_cleanly(orchestrator, session):
    result = orchestrator.handle("launch_rocket", {})
    assert result.status == "failed" and result.agent is None
    assert event_types(session, result.task_id) == ["task_received", "no_agent_found", "task_failed"]
    assert AuditLog(session).verify().ok


def test_agent_exception_is_contained_and_logged(orchestrator, session):
    result = orchestrator.handle("new_enquiry", {"lead_id": "L-9999"})
    assert result.status == "failed"
    assert "L-9999" in result.error
    assert event_types(session, result.task_id) == [
        "task_received", "agent_selected", "agent_failed", "task_failed"]
    assert session.get(Task, result.task_id).status == "failed"
    assert AuditLog(session).verify().ok


def test_agent_needing_approval_goes_through_the_gate(session, settings):
    class SendsMessages:
        name: ClassVar[str] = "responder"
        handles: ClassVar[frozenset[str]] = frozenset({"reply"})
        needs_approval: ClassVar[bool] = True

        def run(self, ctx):
            ctx.propose("send_reply", {"lead_id": "L-0001", "channel": "sms", "message": "Hi"})
            return {"drafted": 1}

    result = Orchestrator(session, [SendsMessages()], settings).handle("reply", {})
    assert result.status == "awaiting_approval"
    assert result.actions[0]["status"] == "pending"
    assert "approval_requested" in event_types(session, result.task_id)


def test_many_tasks_keep_one_valid_chain(orchestrator, session):
    for lead_id in ["L-0001", "L-0002", "L-0003", "L-0004", "L-0005"]:
        assert orchestrator.handle("new_enquiry", {"lead_id": lead_id}).status == "completed"
    check = AuditLog(session).verify()
    assert check.ok and check.checked == 45
