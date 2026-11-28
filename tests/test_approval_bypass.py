"""In plain words: these tests play the attacker. They try every trick to
get an action past the approval gate (reusing an approval, changing the
message after approval, approving with the wrong role...) and check that
each trick fails.

Attempts to get past the gate: replay, changed parameters, expiry, wrong
role, stale views, forged authorizations and tampered rows. Every one must
be refused, logged, and leave nothing executed."""
import pytest
from conftest import PARAMS, run_action
from sqlalchemy import func, select, update
from sqlalchemy.orm.attributes import set_committed_value

from app.approval import GateRefusal, ProposedAction
from app.approval.gate import ApprovalGate, Authorization, stored_action
from app.approval.service import decide
from app.audit import AuditLog
from app.models import Approval, ExecutedAction, StaffAgent, Task


def held(gated, action_type="send_reply", params=None):
    r = run_action(gated, action_type, params)
    assert r.status == "awaiting_approval", r.actions
    return gated.session.get(Approval, r.actions[0]["approval_id"])


def executed_count(session):
    return session.execute(select(func.count()).select_from(ExecutedAction)).scalar_one()


def refused(session, code):
    return [e for e in AuditLog(session).events() if e.event_type.endswith("_refused")
            and e.payload.get("code") == code]


def approve(gated, appr, staff_id="S-03"):
    return gated.gate.decide(appr.id, staff_id, True, appr.action_hash)


# --- the normal path, for contrast -------------------------------------------------

def test_approved_action_runs_exactly_once(gated, session):
    appr = held(gated)
    approve(gated, appr)
    r = gated.resume(appr.id)
    assert r.status == "completed" and r.actions[0]["status"] == "executed"
    assert executed_count(session) == 1
    assert session.get(Approval, appr.id).status == "consumed"
    assert AuditLog(session).verify().ok


# --- replay -------------------------------------------------------------------------

def test_replaying_a_used_approval_is_refused(gated, session):
    appr = held(gated)
    approve(gated, appr)
    action = stored_action(appr)
    auth = gated.gate.consume(appr.id, action)
    gated.executor.execute(action, auth)
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(appr.id, action)
    assert e.value.code == "already_used"
    assert executed_count(session) == 1
    assert refused(session, "already_used")


def test_replaying_the_authorization_token_is_refused(gated, session):
    appr = held(gated)
    approve(gated, appr)
    action = stored_action(appr)
    auth = gated.gate.consume(appr.id, action)
    gated.executor.execute(action, auth)
    with pytest.raises(GateRefusal) as e:
        gated.executor.execute(action, auth)
    assert e.value.code == "already_used"
    assert executed_count(session) == 1


def test_resume_twice_runs_once(gated, session):
    appr = held(gated)
    approve(gated, appr)
    gated.resume(appr.id)
    assert gated.resume(appr.id) is None
    assert executed_count(session) == 1


def test_approval_cannot_be_reused_for_another_task(gated, session):
    first = held(gated)
    second = held(gated)  # same action, same params, different task
    approve(gated, first)
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(first.id, stored_action(second))
    assert e.value.code == "action_mismatch"


def test_approval_cannot_be_reused_by_another_agent(gated):
    appr = held(gated)
    approve(gated, appr)
    other = ProposedAction(appr.action_type, "content", appr.task_id, dict(appr.params), appr.untrusted)
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(appr.id, other)
    assert e.value.code == "action_mismatch"


def test_deciding_twice_is_refused(gated):
    appr = held(gated)
    approve(gated, appr)
    with pytest.raises(GateRefusal) as e:
        gated.gate.decide(appr.id, "S-02", False, appr.action_hash)
    assert e.value.code == "not_pending"


def test_concurrent_consume_only_one_wins(gated, session, settings, clock):
    """Two executors read the approval as approved, then both try to use it.
    The conditional UPDATE lets exactly one through."""
    appr = held(gated)
    approve(gated, appr)
    session.commit()
    action = stored_action(appr)
    gated.gate.consume(appr.id, action)  # the first one wins ...
    # ... while a second gate still holds a stale "approved" copy.
    session.expire_all()
    stale_gate = ApprovalGate(session, AuditLog(session), settings, now=clock)
    real_get = session.get

    def stale_get(model, ident, **kw):
        obj = real_get(model, ident, **kw)
        if model is Approval:
            # In memory only (not flushed), as if read a moment earlier.
            set_committed_value(obj, "status", "approved")
        return obj

    session.get = stale_get
    try:
        with pytest.raises(GateRefusal) as e:
            stale_gate.consume(appr.id, action)
    finally:
        session.get = real_get
    assert e.value.code == "already_used"


# --- parameters changed after approval ---------------------------------------------

@pytest.mark.parametrize("change", [
    {"message": "Price dropped to 50 lakh, send the token today!"},
    {"lead_id": "L-0002"},
    {"channel": "email"},
])
def test_changed_params_after_approval_are_refused(gated, session, change):
    appr = held(gated)
    approve(gated, appr)
    changed = ProposedAction(appr.action_type, appr.agent, appr.task_id, {**appr.params, **change},
                             appr.untrusted)
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(appr.id, changed)
    assert e.value.code == "action_mismatch"
    assert executed_count(session) == 0
    # The approval is not burned by the failed attempt: the real action can still run.
    gated.resume(appr.id)
    assert executed_count(session) == 1


def test_trust_flag_cannot_be_flipped_after_approval(gated):
    appr = held(gated)
    approve(gated, appr)
    flipped = ProposedAction(appr.action_type, appr.agent, appr.task_id, dict(appr.params), not appr.untrusted)
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(appr.id, flipped)
    assert e.value.code == "action_mismatch"


def test_tampered_row_after_approval_is_refused(gated, session):
    """Someone with database access edits the held action after approval."""
    appr = held(gated, "issue_refund")
    gated.gate.decide(appr.id, "S-08", True, appr.action_hash)
    session.execute(update(Approval).where(Approval.id == appr.id)
                    .values(params={**appr.params, "amount_pkr": 900_000}))
    session.commit()
    session.expire_all()
    r = gated.resume(appr.id)
    assert r.actions[0]["status"] == "denied" and r.actions[0]["rule"] == "action_mismatch"
    assert executed_count(session) == 0


def test_tampered_row_before_decision_is_refused(gated, session):
    appr = held(gated, "issue_refund")
    session.execute(update(Approval).where(Approval.id == appr.id)
                    .values(params={**appr.params, "amount_pkr": 900_000}))
    session.commit()
    session.expire_all()
    with pytest.raises(GateRefusal) as e:
        gated.gate.decide(appr.id, "S-08", True, appr.action_hash)
    assert e.value.code == "tampered"


def test_rewriting_the_hash_without_the_secret_does_not_help(gated, session, settings):
    import hashlib
    import json

    appr = held(gated, "issue_refund")
    forged_params = {**appr.params, "amount_pkr": 900_000}
    forged = ProposedAction(appr.action_type, appr.agent, appr.task_id, forged_params, appr.untrusted)
    body = json.dumps(forged.binding_body(), sort_keys=True, separators=(",", ":"))
    plain_sha = hashlib.sha256(body.encode()).hexdigest()  # what an attacker can compute
    session.execute(update(Approval).where(Approval.id == appr.id)
                    .values(params=forged_params, action_hash=plain_sha))
    session.commit()
    session.expire_all()
    with pytest.raises(GateRefusal) as e:
        gated.gate.decide(appr.id, "S-08", True, plain_sha)
    assert e.value.code == "tampered"


def test_decision_on_a_stale_view_is_refused(gated):
    """The page showed one action; the hash posted back must match the held one."""
    appr = held(gated)
    other = ProposedAction(appr.action_type, appr.agent, appr.task_id, {**appr.params, "message": "x"},
                           appr.untrusted)
    with pytest.raises(GateRefusal) as e:
        gated.gate.decide(appr.id, "S-03", True, gated.gate.hash(other))
    assert e.value.code == "stale_view"
    with pytest.raises(GateRefusal):
        gated.gate.decide(appr.id, "S-03", True, "")
    assert gated.session.get(Approval, appr.id).status == "pending"


# --- expiry -------------------------------------------------------------------------

def test_expired_approval_cannot_be_approved(gated, clock):
    appr = held(gated)  # send_reply waits 30 minutes
    clock.advance(minutes=30)
    with pytest.raises(GateRefusal) as e:
        approve(gated, appr)
    assert e.value.code == "expired"
    assert gated.session.get(Approval, appr.id).status == "expired"


def test_approval_one_second_before_expiry_still_works(gated, clock):
    appr = held(gated)
    clock.advance(minutes=29, seconds=59)
    assert approve(gated, appr).status == "approved"


def test_approved_but_unused_approval_expires(gated, session, clock):
    appr = held(gated)
    approve(gated, appr)
    clock.advance(minutes=15)  # approval_use_window_minutes
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(appr.id, stored_action(appr))
    assert e.value.code == "expired"
    assert executed_count(session) == 0


def test_expired_approval_is_denied_even_if_the_sweeper_never_ran(gated, session, clock):
    appr = held(gated)
    clock.advance(hours=5)
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(appr.id, stored_action(appr))
    assert e.value.code == "expired"
    assert session.get(Approval, appr.id).status == "expired"
    r = gated.resume(appr.id)
    assert r.status == "completed" and r.actions[0]["status"] == "expired"
    assert executed_count(session) == 0


# --- roles --------------------------------------------------------------------------

@pytest.mark.parametrize("action_type,staff_id,role", [
    ("issue_refund", "S-03", "property_agent"),   # agents cannot release money
    ("issue_refund", "S-02", "sales_manager"),
    ("crm_delete", "S-08", "accountant"),         # only admins delete
    ("crm_delete", "S-02", "sales_manager"),
    ("publish_post", "S-03", "property_agent"),
    ("send_reply", "S-08", "accountant"),
])
def test_wrong_role_cannot_decide(gated, session, action_type, staff_id, role):
    appr = held(gated, action_type)
    assert session.get(StaffAgent, staff_id).role == role
    for approve_it in (True, False):  # cannot reject either
        with pytest.raises(GateRefusal) as e:
            gated.gate.decide(appr.id, staff_id, approve_it, appr.action_hash)
        assert e.value.code == "wrong_role"
    assert session.get(Approval, appr.id).status == "pending"
    assert refused(session, "wrong_role")


def test_large_refund_needs_admin_not_accountant(gated):
    appr = held(gated, "issue_refund", {**PARAMS["issue_refund"], "amount_pkr": 350_000})
    with pytest.raises(GateRefusal) as e:
        gated.gate.decide(appr.id, "S-08", True, appr.action_hash)
    assert e.value.code == "wrong_role"
    assert gated.gate.decide(appr.id, "S-01", True, appr.action_hash).status == "approved"


def test_unknown_approver_is_refused(gated):
    appr = held(gated)
    with pytest.raises(GateRefusal) as e:
        gated.gate.decide(appr.id, "S-99", True, appr.action_hash)
    assert e.value.code == "unknown_approver"


def test_required_roles_are_fixed_when_the_action_is_held(gated, session, settings, clock):
    """Loosening the config later does not open up approvals already held."""
    appr = held(gated, "crm_delete")
    assert appr.required_roles == ["admin"]
    looser = settings.model_copy(update={"approval_roles": {"crm_delete": ["sales_manager"]}})
    gate = ApprovalGate(session, AuditLog(session), looser, now=clock)
    with pytest.raises(GateRefusal) as e:
        gate.decide(appr.id, "S-02", True, appr.action_hash)
    assert e.value.code == "wrong_role"


# --- no decision, rejected, never approved ------------------------------------------

def test_pending_approval_cannot_be_used(gated, session):
    appr = held(gated)
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(appr.id, stored_action(appr))
    assert e.value.code == "not_approved"
    assert executed_count(session) == 0


def test_rejected_approval_cannot_be_used(gated, session):
    appr = held(gated)
    gated.gate.decide(appr.id, "S-03", False, appr.action_hash, "wrong price")
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume(appr.id, stored_action(appr))
    assert e.value.code == "not_approved"
    r = gated.resume(appr.id)
    assert r.actions[0]["status"] == "rejected"
    assert executed_count(session) == 0


def test_unknown_approval_id_is_refused(gated):
    with pytest.raises(GateRefusal) as e:
        gated.gate.consume("A-nope", ProposedAction("send_reply", "responder", "T", PARAMS["send_reply"]))
    assert e.value.code == "not_found"


# --- forged authorizations straight to the executor ------------------------------

def test_executor_refuses_a_forged_authorization_for_a_held_action(gated, session):
    action = ProposedAction("issue_refund", "collections", "T-x", PARAMS["issue_refund"], False)
    forged = Authorization(gated.gate.hash(action), "needs_human")  # no approval behind it
    with pytest.raises(GateRefusal) as e:
        gated.executor.execute(action, forged)
    assert e.value.code == "not_allowed"
    assert executed_count(session) == 0


def test_executor_refuses_an_authorization_naming_an_unused_approval(gated, session):
    appr = held(gated)
    approve(gated, appr)  # approved but never consumed
    action = stored_action(appr)
    with pytest.raises(GateRefusal) as e:
        gated.executor.execute(action, Authorization(appr.action_hash, "x", appr.id))
    assert e.value.code == "not_consumed"


def test_executor_refuses_an_authorization_for_another_action(gated, session):
    allowed = ProposedAction("crm_update", "crm_followup", "T-x", PARAMS["crm_update"], False)
    auth = gated.gate.allow(allowed, gated.gate.evaluate(allowed))
    other = ProposedAction("crm_delete", "crm_followup", "T-x", PARAMS["crm_delete"], False)
    with pytest.raises(GateRefusal) as e:
        gated.executor.execute(other, auth)
    assert e.value.code == "action_mismatch"


# --- through the service, as the web page uses it ------------------------------

def test_service_logs_and_commits_refusals(gated, session, settings, clock):
    appr = held(gated, "issue_refund")
    with pytest.raises(GateRefusal):
        decide(session, settings, appr.id, "S-03", True, appr.action_hash, now=clock)
    session.rollback()  # the refusal was committed before the raise
    assert refused(session, "wrong_role")
    assert session.get(Task, appr.task_id).status == "awaiting_approval"
    assert AuditLog(session).verify().ok
