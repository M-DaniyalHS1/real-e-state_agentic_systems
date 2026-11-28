"""In plain words: if nobody approves in time, the action must be treated
as a "no" and never carried out.

The scheduled timeout job. No decision means denial."""
import asyncio

import pytest
from conftest import run_action
from sqlalchemy import func, select

from app.approval import sweeper
from app.approval.service import sweep
from app.audit import AuditLog
from app.models import Approval, ExecutedAction, Task


def test_sweep_expires_overdue_and_denies_the_action(gated, session, settings, clock):
    reply = run_action(gated, "send_reply")          # 30 min
    post = run_action(gated, "publish_post")         # 24 h
    clock.advance(minutes=31)
    expired = sweep(session, settings, now=clock)
    assert [a.id for a in expired] == [reply.actions[0]["approval_id"]]

    task = session.get(Task, reply.task_id)
    assert task.status == "completed"
    assert task.result["actions"][0]["status"] == "expired"
    assert session.get(Task, post.task_id).status == "awaiting_approval"
    assert session.execute(select(func.count()).select_from(ExecutedAction)).scalar_one() == 0
    types = [e.event_type for e in AuditLog(session).events(reply.task_id)]
    assert types[-3:] == ["approval_expired", "action_denied", "task_completed"]
    assert AuditLog(session).verify().ok


def test_sweep_is_idempotent(gated, session, settings, clock):
    run_action(gated, "send_reply")
    clock.advance(hours=1)
    assert len(sweep(session, settings, now=clock)) == 1
    assert sweep(session, settings, now=clock) == []


def test_sweep_leaves_decided_and_fresh_approvals_alone(gated, session, settings, clock):
    r = run_action(gated, "send_reply")
    appr = session.get(Approval, r.actions[0]["approval_id"])
    gated.gate.decide(appr.id, "S-03", False, appr.action_hash)
    run_action(gated, "voice_commitment")
    clock.advance(minutes=5)  # voice waits 10 minutes
    assert sweep(session, settings, now=clock) == []
    assert session.get(Approval, appr.id).status == "rejected"


def test_sweep_expires_approved_but_unused(gated, session, settings, clock):
    r = run_action(gated, "send_reply")
    appr = session.get(Approval, r.actions[0]["approval_id"])
    gated.gate.decide(appr.id, "S-03", True, appr.action_hash)
    session.commit()  # approved, but the process died before resuming
    clock.advance(minutes=16)
    assert [a.id for a in sweep(session, settings, now=clock)] == [appr.id]
    assert session.get(Task, r.task_id).result["actions"][0]["status"] == "expired"


@pytest.mark.parametrize("action_type,minutes", [
    ("voice_commitment", 10), ("send_reply", 30), ("negotiate_price", 120),
    ("send_followup", 240), ("publish_post", 1440), ("issue_refund", 1440), ("crm_delete", 1440)])
def test_default_timeouts(gated, session, action_type, minutes):
    r = run_action(gated, action_type)
    appr = session.get(Approval, r.actions[0]["approval_id"])
    assert (appr.expires_at - appr.created_at).total_seconds() == minutes * 60


def test_timeout_override(session, settings, clock):
    from app.agents.scripted import stand_in_agents
    from app.orchestrator import Orchestrator

    s = settings.model_copy(update={"approval_timeouts": {"send_reply": 2}})
    r = run_action(Orchestrator(session, stand_in_agents(), s, now=clock), "send_reply")
    appr = session.get(Approval, r.actions[0]["approval_id"])
    assert (appr.expires_at - appr.created_at).total_seconds() == 120


def test_background_job_runs_and_survives_errors(engine, settings, monkeypatch):
    calls = []

    def fake_run_once(engine, settings):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database hiccup")
        return []

    monkeypatch.setattr(sweeper, "run_once", fake_run_once)
    fast = settings.model_copy(update={"approval_sweep_interval_seconds": 0})

    async def main():
        task = asyncio.create_task(sweeper.run_forever(engine, fast))
        while len(calls) < 3:
            await asyncio.sleep(0.01)
        task.cancel()

    asyncio.run(main())
    assert len(calls) >= 3


def test_run_once_uses_its_own_session(engine, settings):
    assert sweeper.run_once(engine, settings) == []
