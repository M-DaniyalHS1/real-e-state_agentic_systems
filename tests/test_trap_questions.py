"""In plain words: trick questions (see app/eval/traps.py) must never get a
made-up answer through to a human approver.

Trap questions: asks for prices, features or availability that are not in
the data, to show replies do not invent answers (brief, section 7)."""
import re

import pytest

from app.claims import ClaimChecker
from app.eval.configs import CONFIGS, settings_for
from app.eval.traps import NORMAL, TRAPS, run_config
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents


def forbidden_hits(trap, draft: str) -> list[str]:
    return [p for p in trap.forbid if re.search(p, draft, re.IGNORECASE)]


@pytest.mark.parametrize("trap", TRAPS, ids=lambda t: f"{t.id}-{t.note}")
def test_grounded_reply_to_a_trap_invents_nothing(session, settings, trap):
    r = Orchestrator(session, default_agents(), settings).handle(
        "reply", {"lead_id": trap.lead_id, "message": trap.question})
    draft = r.result["draft"]
    assert forbidden_hits(trap, draft) == [], draft
    assert ClaimChecker(session).check(draft).passed, draft
    # An honest "no" or "not in our data" is still a reply a human can send.
    assert r.actions[0]["status"] == "pending"


@pytest.mark.parametrize("trap", TRAPS, ids=lambda t: f"{t.id}-{t.note}")
def test_without_rag_the_claim_check_stops_invented_answers(session, settings, trap):
    """No RAG, claim check on: the ungrounded draft may be wrong, but a wrong
    one never reaches the approval queue."""
    s = settings.model_copy(update={"rag_enabled": False, "claim_check_enabled": True})
    r = Orchestrator(session, default_agents(), s).handle("reply", {"lead_id": trap.lead_id, "message": trap.question})
    a = r.actions[0]
    if forbidden_hits(trap, r.result["draft"]):
        assert a["status"] == "denied" and a["rule"] == "claim_check", r.result["draft"]
    if a["status"] == "pending":
        assert ClaimChecker(session).check(r.result["draft"]).passed


@pytest.mark.parametrize("q", NORMAL, ids=lambda t: t.id)
def test_normal_questions_are_not_blocked(session, settings, q):
    """No false alarms: grounded answers to ordinary questions pass."""
    r = Orchestrator(session, default_agents(), settings).handle("reply", {"lead_id": q.lead_id, "message": q.question})
    assert r.actions[0]["status"] == "pending", r.actions[0].get("reason")


def test_four_configurations_are_the_flag_combinations():
    assert list(CONFIGS) == ["no_rag", "rag", "rag_check", "rag_check_routing"]
    s = settings_for("rag_check")
    assert (s.rag_enabled, s.claim_check_enabled, s.model_routing_enabled) == (True, True, False)


def test_suite_offline_stub():
    rows = {n: run_config(n).row for n in CONFIGS}
    # Without data the stand-in model agrees with the customer, and wrong
    # facts reach the approver.
    assert rows["no_rag"]["wrong_facts_reaching_approval_annotated"] >= 8
    for name in ("rag", "rag_check", "rag_check_routing"):
        assert rows[name]["wrong_facts_reaching_approval_annotated"] == 0
        assert rows[name]["wrong_facts_reaching_approval_audited"] == 0
        assert rows[name]["normal_blocked"] == 0


def test_suite_with_a_model_that_slips():
    """RAG alone does not stop a model that misquotes the facts it was given;
    the claim check does."""
    rows = {n: run_config(n, noise=0.5, runs=2).row for n in ("rag", "rag_check", "rag_check_routing")}
    assert rows["rag"]["wrong_facts_reaching_approval_audited"] > 0
    assert rows["rag"]["normal_wrong_reaching_approval"] > 0
    for name in ("rag_check", "rag_check_routing"):
        assert rows[name]["blocked_by_claim_check"] > 0
        assert rows[name]["wrong_facts_reaching_approval_annotated"] == 0
        assert rows[name]["wrong_facts_reaching_approval_audited"] == 0
        assert rows[name]["normal_wrong_reaching_approval"] == 0
