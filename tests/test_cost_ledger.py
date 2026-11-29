"""Tests for the cost ledger (week 10).

In plain words: every AI model call must land in the cost ledger, tagged
with its task, task type and agent, priced from the per-model price table
in settings. The ledger must agree with the audit log, a task can be given
a spending cap, and a task that crashes still has its spend recorded.
"""
from typing import Any, ClassVar

import pytest
from sqlalchemy import select

from app.audit import AuditLog
from app.config import Settings
from app.cost import CostLedger, config_name, price_call, price_for
from app.cost.ledger import totals
from app.cost.prices import Price
from app.eval.configs import CONFIGS, settings_for
from app.llm import Tier
from app.models import AuditEvent, ModelCall
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents


def ledger_rows(session, task_id: str | None = None) -> list[ModelCall]:
    """All cost ledger rows, or only one task's."""
    stmt = select(ModelCall).order_by(ModelCall.id)
    if task_id:
        stmt = stmt.where(ModelCall.task_id == task_id)
    return list(session.execute(stmt).scalars())


# --- prices -------------------------------------------------------------------------

def test_price_maths_matches_the_worked_example():
    # 800 tokens in and 150 out at USD 3 / USD 15 per million (see app/cost/prices.py).
    assert price_call(Price(3.0, 15.0), 800, 150) == pytest.approx(0.00465)


def test_unknown_or_broken_prices_count_as_unpriced():
    s = Settings(model_prices={"half": {"input": 1.0}, "negative": {"input": -1, "output": 2}})
    assert price_for(s, "not-in-table") is None
    assert price_for(s, "half") is None  # output price missing
    assert price_for(s, "negative") is None
    assert price_call(None, 100, 100) is None


def test_config_name_for_each_of_the_four_configurations():
    for name in CONFIGS:
        assert config_name(settings_for(name)) == name
    assert config_name(Settings(rag_enabled=False, claim_check_enabled=True)) == "custom"


# --- every call is recorded ---------------------------------------------------------------

def test_every_model_call_is_tagged_with_task_type_and_agent(orchestrator, session):
    r = orchestrator.handle("reply", {"lead_id": "L-0001", "message": "Is P-003 available, and what is the price?"})
    rows = ledger_rows(session, r.task_id)
    assert rows, "the Responder calls the model, so there must be ledger rows"
    for row in rows:
        assert (row.task_type, row.agent, row.config) == ("reply", "responder", "rag_check_routing")
        assert row.cost_usd == pytest.approx(price_call(price_for(orchestrator.settings, row.model),
                                                        row.input_tokens, row.output_tokens))
    # Routing on: the question is classified by the small model, the listing reply drafted by the large one.
    assert {row.tier for row in rows} == {"small", "large"}


def test_audit_log_line_carries_the_same_cost(orchestrator, session):
    r = orchestrator.handle("new_enquiry", {"lead_id": "L-0001"})
    (row,) = ledger_rows(session, r.task_id)
    (event,) = [e for e in AuditLog(session).events(r.task_id) if e.event_type == "model_call"]
    assert event.payload["cost_usd"] == pytest.approx(row.cost_usd)
    assert event.payload["agent"] == row.agent == "lead_qualification"


def test_ledger_and_audit_log_agree_on_the_number_of_calls(orchestrator, session):
    orchestrator.handle("new_enquiry", {"lead_id": "L-0002"})
    orchestrator.handle("reply", {"lead_id": "L-0002", "message": "What are your office timings?"})
    orchestrator.handle("collections", {"job": "reminders"}, trusted=True)
    orchestrator.handle("post", {"property_id": "P-002", "platform": "facebook"}, trusted=True)
    audit_calls = session.execute(select(AuditEvent).where(AuditEvent.event_type == "model_call")).scalars().all()
    assert len(audit_calls) == len(ledger_rows(session)) > 4


def test_prices_are_configurable_per_model(session):
    cheap = Settings(model_prices={"stub-small": {"input": 0, "output": 0}, "stub-large": {"input": 0, "output": 0}})
    r = Orchestrator(session, default_agents(), cheap).handle(
        "reply", {"lead_id": "L-0001", "message": "Is P-003 available?"})
    assert all(row.cost_usd == 0 for row in ledger_rows(session, r.task_id))


def test_a_model_without_a_price_is_logged_but_marked_unpriced(session):
    s = Settings(model_large="brand-new-model")  # not in the price table
    r = Orchestrator(session, default_agents(), s).handle(
        "reply", {"lead_id": "L-0001", "message": "Is P-003 available, and what is the price?"})
    rows = ledger_rows(session, r.task_id)
    large = [row for row in rows if row.model == "brand-new-model"]
    assert large and all(row.cost_usd is None for row in large)
    summary = totals(rows)
    assert summary["unpriced_calls"] == len(large) and summary["calls"] == len(rows)


def test_old_rows_keep_the_price_they_were_charged(orchestrator, session):
    r = orchestrator.handle("new_enquiry", {"lead_id": "L-0001"})
    (row,) = ledger_rows(session, r.task_id)
    before = row.cost_usd
    orchestrator.settings.model_prices = {"stub-small": {"input": 999, "output": 999}}
    session.expire_all()
    assert ledger_rows(session, r.task_id)[0].cost_usd == before
    assert ledger_rows(session, r.task_id)[0].input_price == 0.25


def test_totals_group_by_agent_dearest_first(orchestrator, session):
    orchestrator.handle("new_enquiry", {"lead_id": "L-0001"})
    orchestrator.handle("post", {"property_id": "P-002", "platform": "facebook"}, trusted=True)
    by_agent = totals(ledger_rows(session), by="agent")
    assert list(by_agent) == ["content", "lead_qualification"]  # the post uses the large model
    assert by_agent["lead_qualification"]["calls"] == 1


# --- budget cap and failed tasks ------------------------------------------------------------

def test_budget_cap_stops_a_task_and_keeps_what_it_spent(session):
    # So small that the first call already uses it up: the second call is refused.
    s = Settings(task_budget_usd=0.0000001)
    r = Orchestrator(session, default_agents(), s).handle(
        "reply", {"lead_id": "L-0001", "message": "Is P-003 available, and what is the price?"})
    assert r.status == "failed" and "BudgetExceeded" in (r.error or "")
    # The call that was made (and paid for) is still in the ledger and the audit log.
    rows = ledger_rows(session, r.task_id)
    assert len(rows) == 1 and rows[0].cost_usd > 0
    restored = [e for e in AuditLog(session).events(r.task_id) if e.event_type == "model_call"]
    assert restored and restored[0].payload["restored_after_failure"] is True
    assert AuditLog(session).verify().ok


class CrashAfterOneCall:
    """A test agent: makes one model call, then crashes."""

    name: ClassVar[str] = "crasher"
    handles: ClassVar[frozenset[str]] = frozenset({"crash"})
    needs_approval: ClassVar[bool] = False

    def run(self, ctx) -> dict[str, Any]:
        ctx.model.complete(tier=Tier.LARGE, task_id=ctx.task.id, agent=self.name, purpose="doomed",
                           system="s", prompt="p" * 400, stub=lambda: "some text")
        raise RuntimeError("agent bug")


def test_a_crashed_task_still_has_its_spend_recorded(session, settings):
    r = Orchestrator(session, [CrashAfterOneCall()], settings).handle("crash", {})
    assert r.status == "failed"
    (row,) = ledger_rows(session, r.task_id)
    assert (row.agent, row.purpose, row.task_type, row.tier) == ("crasher", "doomed", "crash", "large")
    assert CostLedger(session, settings).task_cost(r.task_id) == pytest.approx(row.cost_usd)
