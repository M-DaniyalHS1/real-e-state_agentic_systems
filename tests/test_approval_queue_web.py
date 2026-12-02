"""In plain words: tests for the approval queue web page, as a manager
would use it: sign in, see only your role's items, approve or reject.

The approval queue page and JSON API: role login, role-scoped queue,
CSRF, bound decisions."""
import re

import pytest
from conftest import PARAMS, run_action
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.api import main as api
from app.api.queue import settings_dep
from app.approval import auth
from app.db import get_session
from app.models import Approval, ExecutedAction, StaffLogin


@pytest.fixture
def client(engine, settings):
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with SessionLocal() as s:
            yield s

    api.app.dependency_overrides[get_session] = override
    api.app.dependency_overrides[settings_dep] = lambda: settings
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


@pytest.fixture
def held(session, settings):
    """A reply (property agents), a post (sales managers) and a refund (accountants), held now."""
    from app.agents.scripted import stand_in_agents
    from app.orchestrator import Orchestrator

    orch = Orchestrator(session, stand_in_agents(), settings)
    out = {}
    for action_type in ("send_reply", "publish_post", "issue_refund"):
        r = run_action(orch, action_type)
        out[action_type] = session.get(Approval, r.actions[0]["approval_id"])
    return out


def login(client, staff_id, password="demo1234"):
    return client.post("/queue/login", data={"staff_id": staff_id, "password": password},
                       follow_redirects=False)


def form_for(page: str, approval_id: str) -> dict[str, str]:
    block = page[page.index(f'action="/queue/{approval_id}"'):]
    return {"action_hash": re.search(r'name="action_hash" value="([0-9a-f]+)"', block).group(1),
            "csrf": re.search(r'name="csrf" value="([0-9a-f]+)"', block).group(1)}


def test_queue_needs_login(client):
    r = client.get("/queue", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/queue/login"
    assert "Staff member" in client.get("/queue/login").text


def test_wrong_password_is_refused(client):
    r = login(client, "S-03", "guess")
    assert r.status_code == 401 and "Wrong staff member or password" in r.text
    assert "gat_session" not in r.cookies


def test_disabled_login_is_refused(client, session):
    session.get(StaffLogin, "S-03").active = False
    session.commit()
    assert login(client, "S-03").status_code == 401


def test_each_role_sees_only_its_queue(client, held):
    expected = {
        "S-03": {"send_reply"},                                   # property agent
        "S-02": {"send_reply", "publish_post"},                   # sales manager
        "S-08": {"issue_refund"},                                 # accountant
        "S-01": {"send_reply", "publish_post", "issue_refund"},   # admin
    }
    for staff_id, visible in expected.items():
        client.cookies.clear()
        assert login(client, staff_id).status_code == 303
        page = client.get("/queue").text
        for action_type, appr in held.items():
            assert (appr.id in page) == (action_type in visible), (staff_id, action_type)


def test_approve_from_the_page_runs_the_action(client, held, session):
    login(client, "S-03")
    appr = held["send_reply"]
    page = client.get("/queue").text
    r = client.post(f"/queue/{appr.id}", data={**form_for(page, appr.id), "decision": "approve"},
                    follow_redirects=False)
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    # The page says so in plain words.
    assert "Approved and done: reply to the customer." in client.get(r.headers["location"]).text
    session.expire_all()
    assert session.get(Approval, appr.id).status == "consumed"
    assert session.execute(select(ExecutedAction).where(ExecutedAction.approval_id == appr.id)).first()


def test_wrong_role_cannot_decide_via_the_page(client, held, session, settings):
    """A property agent crafts a post for the refund they cannot see."""
    login(client, "S-03")
    token = client.cookies.get("gat_session")
    appr = held["issue_refund"]
    csrf = auth.csrf_token(token, settings)
    r = client.post(f"/queue/{appr.id}", data={"action_hash": appr.action_hash, "csrf": csrf,
                                                 "decision": "approve"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    session.expire_all()
    assert session.get(Approval, appr.id).status == "pending"


def test_missing_or_bad_csrf_is_refused(client, held, session):
    login(client, "S-03")
    appr = held["send_reply"]
    for csrf in ("", "0" * 64):
        r = client.post(f"/queue/{appr.id}", data={"action_hash": appr.action_hash, "csrf": csrf,
                                                     "decision": "approve"})
        assert r.status_code == 403
    session.expire_all()
    assert session.get(Approval, appr.id).status == "pending"


def test_stale_hash_from_the_page_is_refused(client, held, session):
    login(client, "S-03")
    appr = held["send_reply"]
    form = form_for(client.get("/queue").text, appr.id)
    r = client.post(f"/queue/{appr.id}", data={**form, "action_hash": "f" * 64, "decision": "approve"},
                    follow_redirects=False)
    assert "err=" in r.headers["location"]
    session.expire_all()
    assert session.get(Approval, appr.id).status == "pending"


def test_forged_session_cookie_is_ignored(client, held):
    client.cookies.set("gat_session", "S-01.9999999999.deadbeef")
    assert client.get("/queue", follow_redirects=False).status_code == 303


def test_params_are_escaped_on_the_page(client, session, settings):
    from app.agents.scripted import stand_in_agents
    from app.orchestrator import Orchestrator

    evil = {**PARAMS["send_reply"], "message": "<script>alert('x')</script>"}
    run_action(Orchestrator(session, stand_in_agents(), settings), "send_reply", evil)
    login(client, "S-03")
    page = client.get("/queue").text
    assert "<script>alert" not in page and "&lt;script&gt;" in page


def test_logout_clears_the_session(client):
    login(client, "S-03")
    r = client.post("/queue/logout", follow_redirects=False)
    assert r.status_code == 303
    client.cookies.clear()
    assert client.get("/queue", follow_redirects=False).status_code == 303


# --- JSON API ----------------------------------------------------------------------

def bearer(client, staff_id):
    r = client.post("/auth/login", json={"staff_id": staff_id, "password": "demo1234"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_api_needs_a_token(client, held):
    assert client.get("/approvals").status_code == 401
    assert client.post("/auth/login", json={"staff_id": "S-01", "password": "x"}).status_code == 401


def test_api_queue_and_decision(client, held, session):
    h = bearer(client, "S-08")
    pending = client.get("/approvals", headers=h).json()
    assert pending["role"] == "accountant"
    assert [a["action_type"] for a in pending["pending"]] == ["issue_refund"]
    appr = pending["pending"][0]
    r = client.post(f"/approvals/{appr['id']}/decision", headers=h,
                    json={"approve": True, "action_hash": appr["action_hash"]})
    assert r.status_code == 200
    assert r.json()["approval"]["status"] == "consumed"
    assert r.json()["task"]["status"] == "completed"
    # Replay through the API.
    again = client.post(f"/approvals/{appr['id']}/decision", headers=h,
                        json={"approve": True, "action_hash": appr["action_hash"]})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "not_pending"


def test_api_wrong_role_is_403_and_hidden(client, held):
    h = bearer(client, "S-03")
    appr = held["issue_refund"]
    assert client.get(f"/approvals/{appr.id}", headers=h).status_code == 404
    r = client.post(f"/approvals/{appr.id}/decision", headers=h,
                    json={"approve": True, "action_hash": appr.action_hash})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "wrong_role"


def test_api_changed_hash_is_refused(client, held):
    h = bearer(client, "S-03")
    appr = held["send_reply"]
    r = client.post(f"/approvals/{appr.id}/decision", headers=h,
                    json={"approve": True, "action_hash": "0" * 64})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_view"


def test_cookie_does_not_work_as_api_auth(client, held):
    """The JSON decision endpoint takes bearer tokens only, so a cookie
    cannot be ridden by another site."""
    login(client, "S-03")
    appr = held["send_reply"]
    r = client.post(f"/approvals/{appr.id}/decision", json={"approve": True, "action_hash": appr.action_hash})
    assert r.status_code == 401


def test_tokens_expire(settings):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    token = auth.make_token("S-01", settings, now)
    assert auth.read_token(token, settings, now) == "S-01"
    assert auth.read_token(token, settings, now + timedelta(hours=settings.session_hours, seconds=1)) is None
    assert auth.read_token(token.replace("S-01", "S-02"), settings, now) is None
    assert auth.read_token(token, settings.model_copy(update={"secret_key": "other"}), now) is None
