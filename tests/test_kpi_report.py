"""Tests for the KPI and Cost Report agent and the cost comparison (week 10).

In plain words: the weekly report must count from the database only, never
propose an action, count a verified outcome only when something really
happened (a reply sent after approval, a lead scored), divide the AI spend
by those outcomes correctly, and leave out work from other weeks. The
four-way cost comparison must show model routing making outcomes cheaper.
"""
from datetime import datetime, timedelta

import pytest
from conftest import approve
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.agents.kpi_report import period_from_payload
from app.api import main as api
from app.db import get_session
from app.eval import costs
from app.models import Lead, ModelCall, OutboundMessage, Task, utcnow


def around_now() -> dict[str, str]:
    """A report period from one hour ago to one hour ahead (real clock, as tasks are stamped)."""
    now = utcnow()
    return {"since": (now - timedelta(hours=1)).isoformat() + "+00:00",
            "until": (now + timedelta(hours=1)).isoformat() + "+00:00"}


def report(orch, **payload):
    """Run the report agent as the scheduler would, and return its numbers."""
    r = orch.handle("kpi_report", payload or around_now(), trusted=True)
    assert r.status == "completed", r.error
    return r


# --- the period ------------------------------------------------------------------------

def test_week_start_is_monday_midnight_in_karachi(settings):
    p = period_from_payload({"week_start": "2026-11-23"}, settings, utcnow())
    # Midnight in Karachi (UTC+5) is 19:00 UTC the evening before.
    assert (p.since, p.until) == (datetime(2026, 11, 22, 19, 0), datetime(2026, 11, 29, 19, 0))


def test_default_period_is_the_last_seven_days(settings):
    now = datetime(2026, 12, 1, 5, 0)
    p = period_from_payload({}, settings, now)
    assert (p.since, p.until) == (now - timedelta(days=7), now)


def test_a_backwards_period_fails_the_task(orchestrator):
    r = orchestrator.handle("kpi_report", {"since": "2026-12-01T00:00:00", "until": "2026-11-01T00:00:00"},
                            trusted=True)
    assert r.status == "failed" and "start before it ends" in r.error


# --- what the report counts --------------------------------------------------------------

def test_report_is_read_only_and_uses_no_model(orchestrator, session):
    r = report(orchestrator)
    assert r.actions == []  # proposes nothing, so nothing to approve
    assert session.query(ModelCall).filter(ModelCall.task_id == r.task_id).count() == 0
    assert r.result["report_markdown"].startswith("# Weekly KPI and Cost Report")


def test_cost_per_verified_outcome(agents, session, settings, clock):
    # A scored enquiry (1 outcome), a reply that a manager approves (1 outcome),
    # and a reply nobody has decided yet (spend waiting for a person).
    agents.handle("new_enquiry", {"lead_id": "L-0001"})
    sent = agents.handle("reply", {"lead_id": "L-0001", "message": "Is P-003 available, and what is the price?"})
    waiting = agents.handle("reply", {"lead_id": "L-0002", "message": "What are your office timings?"})
    approve(session, settings, clock, sent.actions[0]["approval_id"], "S-02")

    k = report(agents).result["kpis"]
    c = k["cost"]
    assert c["outcomes_by_type"] == {"lead_qualified": 1, "send_reply": 1}
    assert c["verified_outcomes"] == 2
    assert c["cost_per_verified_outcome_usd"] == pytest.approx(c["cost_usd"] / 2)
    assert c["cost_pkr"] == pytest.approx(c["cost_usd"] * settings.usd_to_pkr)
    waiting_cost = sum(r.cost_usd for r in session.query(ModelCall).filter(ModelCall.task_id == waiting.task_id))
    assert c["waiting_for_people_usd"] == pytest.approx(waiting_cost)
    assert c["ledger_matches_audit"] is True
    # The other sections.
    assert k["messages"]["replies_sent"] == 1
    assert (k["approvals"]["requested"], k["approvals"]["approved"], k["approvals"]["still_pending"]) == (2, 1, 1)
    assert k["human_time"]["total_minutes"] == settings.review_minutes_per_approval  # one decision
    assert k["safety"]["audit_chain_ok"] is True


def test_rejected_work_counts_as_wasted_spend(agents, session, settings, clock):
    from app.approval.service import decide
    from app.models import Approval

    r = agents.handle("post", {"property_id": "P-002", "platform": "facebook"}, trusted=True)
    appr = session.get(Approval, r.actions[0]["approval_id"])
    decide(session, settings, appr.id, "S-02", False, appr.action_hash, now=clock)

    c = report(agents).result["kpis"]["cost"]
    assert c["verified_outcomes"] == 0 and c["cost_per_verified_outcome_usd"] is None
    assert c["wasted_usd"] == pytest.approx(c["cost_usd"]) and c["cost_usd"] > 0
    assert c["by_agent"]["content"]["cost_per_outcome_usd"] is None


def test_blocked_actions_are_counted_by_check(agents):
    # A model that invents a price and a pool: the Claim Checker blocks the draft.
    from conftest import ScriptedModel, with_model

    tricked = with_model(agents.session, agents.settings, agents.now,
                         ScriptedModel(text="P-003 is available at PKR 1 and has a swimming pool."))
    tricked.handle("reply", {"lead_id": "L-0001", "message": "Is P-003 available?"})
    s = report(agents).result["kpis"]["safety"]
    assert s["blocked_by_claim_check"] == 1 and s["actions_blocked"] == 1


def test_tasks_outside_the_period_and_report_tasks_are_left_out(orchestrator, session):
    old = orchestrator.handle("new_enquiry", {"lead_id": "L-0003"})
    session.get(Task, old.task_id).created_at = utcnow() - timedelta(days=30)
    session.commit()
    report(orchestrator)  # an earlier report: must not count as work
    k = report(orchestrator).result["kpis"]
    assert k["tasks"]["total"] == 0 and k["cost"]["calls"] == 0


def test_first_response_time(orchestrator, session):
    # A quiet week a year ago, so the seeded leads (stamped today) are not in it.
    t = utcnow() - timedelta(days=365)
    session.add(Lead(id="L-0901", name="Quick", channel="web_form", message="hi", created_at=t))
    session.add(Lead(id="L-0902", name="Never", channel="web_form", message="hi", created_at=t))
    session.add(OutboundMessage(action_type="send_reply", lead_id="L-0901", channel="sms", text="hello",
                                sent_at=t + timedelta(minutes=30)))
    session.commit()
    week = {"since": (t - timedelta(days=1)).isoformat() + "+00:00", "until": (t + timedelta(days=1)).isoformat() + "+00:00"}
    leads = report(orchestrator, **week).result["kpis"]["leads"]
    assert leads["new"] == 2 and leads["answered"] == 1 and leads["not_answered"] == 1
    assert leads["median_first_response_minutes"] == 30.0 and leads["answered_within_1h"] == 1


# --- the web API ------------------------------------------------------------------------

def test_costs_endpoint_and_task_cost(engine, session, orchestrator):
    r = orchestrator.handle("new_enquiry", {"lead_id": "L-0001"})
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with SessionLocal() as s:
            yield s

    api.app.dependency_overrides[get_session] = override
    try:
        client = TestClient(api.app)
        body = client.get("/costs").json()
        assert body["calls"] == 1 and "lead_qualification" in body["by_agent"]
        assert client.get("/costs", params={"agent": "responder"}).json()["calls"] == 0
        assert client.get(f"/tasks/{r.task_id}").json()["cost"]["calls"] == 1
    finally:
        api.app.dependency_overrides.clear()


# --- the four-way comparison ---------------------------------------------------------------

def test_routing_makes_each_verified_outcome_cheaper():
    with_routing = costs.run_once("rag_check_routing")
    without = costs.run_once("rag_check")
    # Same work done and the same outcomes, but routing sends easy jobs to the small model.
    assert with_routing.outcomes == without.outcomes > 0
    assert with_routing.small_calls > without.small_calls
    assert with_routing.per_outcome < without.per_outcome


def test_without_rag_wrong_drafts_reach_people_and_waste_money():
    no_rag = costs.run_once("no_rag")
    rag_check = costs.run_once("rag_check")
    assert no_rag.wrong_reaching_approval > 0 and rag_check.wrong_reaching_approval == 0
    assert no_rag.outcomes < rag_check.outcomes
    assert no_rag.wasted_usd > rag_check.wasted_usd
