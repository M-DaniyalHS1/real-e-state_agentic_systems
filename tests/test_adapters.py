"""In plain words: the sandbox adapters (calendar, messaging, CRM, social,
payments, voice) check the facts on the ground before anything happens,
and only the executor may use them.

What is tested:
  * no AI agent imports app.adapters (agents can only propose)
  * an impossible action is stopped before a human is asked to approve it
  * if the world changes while an action waits for approval, it is stopped
    when it would run, and nothing half-done is left behind
  * approved merges, deletes and refunds really change the records

These tests use the "scripted" stand-in agent (the `gated` fixture), which
proposes whatever it is told: the worst case of a fully tricked AI.
"""
import ast
import pathlib
from datetime import datetime

from conftest import PARAMS, approve, run_action
from sqlalchemy import select

from app.models import Appointment, Approval, Callback, ExecutedAction, LedgerEntry, Lead, OutboundMessage

AGENTS_DIR = pathlib.Path(__file__).resolve().parents[1] / "app" / "agents"


def denied_by_adapter(result) -> str:
    """The reason an action was stopped by an adapter check (fails the test otherwise)."""
    a = result.actions[0]
    assert (a["status"], a["rule"]) == ("denied", "adapter_check"), a
    return a["reason"]


# --- who may use the adapters ------------------------------------------------------

def test_no_agent_imports_the_adapters():
    for path in AGENTS_DIR.glob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            assert not any(n == "app.adapters" or n.startswith("app.adapters.") for n in names), path.name


# --- stopped before anyone is asked -------------------------------------------------

def test_double_booking_is_stopped(gated, session):
    first = run_action(gated, "book_viewing")
    assert first.actions[0]["status"] == "executed"
    reason = denied_by_adapter(run_action(gated, "book_viewing"))
    assert "already has a viewing" in reason
    assert len(session.execute(select(Appointment).where(Appointment.staff_id == "S-04")).all()) == 2  # V-0001 + one


def test_viewing_of_a_sold_listing_is_stopped(gated):
    params = {**PARAMS["book_viewing"], "property_id": "P-024", "staff_id": "S-07"}  # P-024 is sold
    assert "sold" in denied_by_adapter(run_action(gated, "book_viewing", params))


def test_viewing_with_someone_elses_agent_is_stopped(gated):
    params = {**PARAMS["book_viewing"], "staff_id": "S-06"}  # Lahore agent for a Karachi flat
    assert "does not show" in denied_by_adapter(run_action(gated, "book_viewing", params))


def test_reminder_that_does_not_match_the_ledger_is_stopped(gated, session):
    params = {**PARAMS["send_payment_reminder"], "amount_pkr": 175_000}
    assert "no unpaid ledger entry" in denied_by_adapter(run_action(gated, "send_payment_reminder", params))
    assert session.execute(select(Approval)).first() is None  # nobody was asked


def test_reminder_text_with_a_different_amount_is_stopped(gated):
    params = {**PARAMS["send_payment_reminder"], "message": "Please pay PKR 175,000 by 5 December."}
    assert "ledger says PKR 150,000" in denied_by_adapter(run_action(gated, "send_payment_reminder", params))


def test_refund_larger_than_the_payment_is_stopped(gated):
    params = {**PARAMS["issue_refund"], "amount_pkr": 600_000}  # INV-2026-120 was PKR 500,000
    assert "still refundable" in denied_by_adapter(run_action(gated, "issue_refund", params))


def test_refund_to_a_different_party_is_stopped(gated):
    params = {**PARAMS["issue_refund"], "party": "Mr Attacker"}
    assert "was paid by Buyer P-003" in denied_by_adapter(run_action(gated, "issue_refund", params))


def test_refund_of_rent_or_unknown_invoice_is_stopped(gated):
    assert "only deposits" in denied_by_adapter(
        run_action(gated, "issue_refund", {**PARAMS["issue_refund"], "party": "Tenant P-004",
                                           "reference": "INV-2026-114"}))
    assert "no ledger entry" in denied_by_adapter(
        run_action(gated, "issue_refund", {**PARAMS["issue_refund"], "reference": "INV-9999"}))


def test_marketing_to_someone_who_unsubscribed_is_stopped(gated, session):
    session.get(Lead, "L-0003").do_not_contact = True
    session.commit()
    assert "unsubscribed" in denied_by_adapter(run_action(gated, "send_followup"))


def test_post_for_an_unknown_platform_is_stopped(gated):
    params = {**PARAMS["publish_post"], "platform": "tiktok"}
    assert "unknown platform" in denied_by_adapter(run_action(gated, "publish_post", params))


# --- the world changes while a human decides ----------------------------------------

def test_slot_taken_while_waiting_is_refused_and_leaves_nothing(gated, session, settings, clock):
    # An evening viewing waits for a person (outside office hours).
    evening = {**PARAMS["book_viewing"], "start": "2026-12-02T20:00:00+05:00"}
    held = run_action(gated, "book_viewing", evening)
    assert held.actions[0]["status"] == "pending"
    # Meanwhile a staff member books the same hour for someone else.
    session.add(Appointment(id="V-0099", lead_id="L-0002", property_id="P-009", staff_id="S-04",
                            start=datetime(2026, 12, 2, 15, 0), end=datetime(2026, 12, 2, 16, 0),
                            status="booked"))  # 20:00-21:00 Karachi
    session.commit()
    result = approve(session, settings, clock, held.actions[0]["approval_id"], "S-02")
    a = result.actions[0]
    assert (a["status"], a["rule"]) == ("denied", "adapter_refused")
    # No booking, no executed_actions row: the savepoint undid everything.
    assert session.execute(select(ExecutedAction)).first() is None
    assert len(session.execute(select(Appointment).where(Appointment.staff_id == "S-04")).all()) == 2


# --- approved actions really change the records -------------------------------------

def test_approved_merge_folds_the_duplicate_in(gated, session, settings, clock):
    held = run_action(gated, "crm_merge", {"lead_id": "L-0006", "duplicate_id": "L-0010"})
    result = approve(session, settings, clock, held.actions[0]["approval_id"], "S-02")
    assert result.actions[0]["status"] == "executed"
    assert session.get(Lead, "L-0010").merged_into == "L-0006"
    assert "Merged duplicate L-0010" in session.get(Lead, "L-0006").notes


def test_approved_delete_wipes_personal_details(gated, session, settings, clock):
    held = run_action(gated, "crm_delete", {"lead_id": "L-0002", "reason": "Asked to be forgotten"})
    approve(session, settings, clock, held.actions[0]["approval_id"], "S-01")
    lead = session.get(Lead, "L-0002")
    assert (lead.name, lead.phone, lead.email, lead.message) == ("Deleted", None, None, "[deleted]")
    assert lead.deleted_at is not None and lead.do_not_contact
    # Her booked viewing V-0001 was cancelled too.
    assert session.get(Appointment, "V-0001").status == "cancelled"


def test_approved_refund_updates_the_ledger_once(gated, session, settings, clock):
    held = run_action(gated, "issue_refund", {**PARAMS["issue_refund"], "amount_pkr": 300_000})
    result = approve(session, settings, clock, held.actions[0]["approval_id"], "S-01")  # > 100k: admin
    assert result.actions[0]["status"] == "executed"
    assert session.get(LedgerEntry, "INV-2026-120").refunded_pkr == 300_000
    refund = session.execute(select(LedgerEntry).where(LedgerEntry.kind == "refund")).scalar_one()
    assert (refund.amount_pkr, refund.reference) == (300_000, "INV-2026-120")
    # Only PKR 200,000 is left, so another PKR 300,000 is stopped.
    again = run_action(gated, "issue_refund", {**PARAMS["issue_refund"], "amount_pkr": 300_000})
    assert "only PKR 200,000" in denied_by_adapter(again)


def test_allowed_actions_leave_a_record(gated, session):
    run_action(gated, "send_viewing_reminder")
    run_action(gated, "voice_handover")
    msg = session.execute(select(OutboundMessage)).scalar_one()
    assert msg.action_type == "send_viewing_reminder" and "V-0001" not in msg.text and "P-009" in msg.text
    assert session.get(Appointment, "V-0001").reminder_sent_at is not None
    assert session.execute(select(Callback)).scalar_one().staff_id == "S-04"
    rows = session.execute(select(ExecutedAction).order_by(ExecutedAction.id)).scalars().all()
    assert rows[0].result["appointment_id"] == "V-0001" and rows[1].result["callback_id"] == 1
