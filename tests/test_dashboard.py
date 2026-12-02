"""In plain words: tests for the manager dashboard (/dashboard and /dashboard/live).

They check that only signed-in managers can see it, that the numbers and
the live steps are right and in plain English, and that nothing a customer
or a setting contains can break or inject into the page.
"""
# FastAPI's pretend browser, for calling the web app inside a test.
from fastapi.testclient import TestClient
# pytest = the test runner (fixtures are the shared set-ups).
import pytest
# sessionmaker makes a fresh database session for each web request.
from sqlalchemy.orm import sessionmaker

# Helpers from conftest.py: example actions and a way to run one.
from conftest import run_action
# The web app.
from app.api import main as api
# The settings helper the pages use (tests swap in their own settings).
from app.api.queue import settings_dep
# The dashboard's data code.
from app.dashboard import data
# Gives each request a database session (swapped for the test database).
from app.db import get_session
# The diary line type, to build example lines.
from app.models import AuditEvent


@pytest.fixture
def client(engine, settings):
    """A pretend browser talking to the app, using the test database and settings."""
    # Each request gets its own session on the test database.
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with SessionLocal() as s:
            yield s

    # Swap in the test database and settings, then hand out the pretend browser.
    api.app.dependency_overrides[get_session] = override
    api.app.dependency_overrides[settings_dep] = lambda: settings
    yield TestClient(api.app)
    # Put everything back afterwards.
    api.app.dependency_overrides.clear()


def sign_in(client, staff_id="S-02", next_page="/dashboard"):
    """Sign in as a staff member (S-02 is the sales manager) through the normal sign-in form."""
    return client.post("/queue/login", data={"staff_id": staff_id, "password": "demo1234", "next": next_page},
                       follow_redirects=False)


@pytest.fixture
def held(session, settings):
    """Three actions waiting for a person: a reply, a post and a refund."""
    # Use the stand-in agents, which propose exactly the action we ask for.
    from app.agents.scripted import stand_in_agents
    from app.orchestrator import Orchestrator

    orch = Orchestrator(session, stand_in_agents(), settings)
    return [run_action(orch, a) for a in ("send_reply", "publish_post", "issue_refund")]


# --- who may see it --------------------------------------------------------------

def test_dashboard_needs_sign_in(client):
    # Not signed in: sent to the sign-in page, which will come back to the dashboard.
    for page in ("/dashboard", "/dashboard/live"):
        r = client.get(page, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/queue/login?next={page}"
    # The data needs a sign-in too.
    assert client.get("/dashboard/api/overview").status_code == 401
    assert client.get("/dashboard/api/live").status_code == 401


def test_sign_in_returns_to_the_dashboard(client):
    # The sign-in form remembers where to go next...
    assert 'name="next" value="/dashboard/live"' in client.get("/queue/login?next=/dashboard/live").text
    # ...and goes there after a good password.
    r = sign_in(client, next_page="/dashboard/live")
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/live"


def test_sign_in_never_sends_people_to_another_website(client):
    # A link from elsewhere cannot use "next" to send people to another site: they go to the queue.
    r = sign_in(client, next_page="https://evil.example/")
    assert r.headers["location"] == "/queue"


def test_manager_sees_both_pages(client):
    sign_in(client)
    for page, title in (("/dashboard", "Overview"), ("/dashboard/live", "Live activity")):
        r = client.get(page)
        assert r.status_code == 200
        # The title, the light/dark switch, and no placeholder left unfilled.
        assert f"<h1>{title}</h1>" in r.text and 'id="theme-toggle"' in r.text
        assert "{{" not in r.text


def test_property_agent_cannot_see_money_totals(client):
    # S-03 is a property agent: a friendly "no access" page, and no data.
    sign_in(client, staff_id="S-03")
    r = client.get("/dashboard")
    assert r.status_code == 403 and "approval queue" in r.text
    assert client.get("/dashboard/api/overview").status_code == 403


# --- the Overview numbers ------------------------------------------------------------

def test_overview_counts_what_waits_for_people(client, held):
    sign_in(client)
    d = client.get("/dashboard/api/overview").json()
    # Three actions are waiting, and the AI side says so too.
    assert d["business"]["pending_approvals"] == 3
    assert d["ai"]["sent_to_people"] == 3
    # The audit diary is untouched.
    assert d["ai"]["audit_ok"] is True
    # One row per AI assistant, in plain English.
    names = [a["name"] for a in d["agents"]]
    assert len(names) == len(data.AGENTS) and "Reply Writer" in names


def test_overview_counts_money_due(session, settings):
    # The seeded money book has unpaid lines; the dashboard adds them up.
    d = data.overview(session, settings)
    assert d["business"]["dues_count"] > 0 and d["business"]["dues_pkr"] > 0


# --- the Live steps ------------------------------------------------------------------

def test_live_shows_each_step_in_plain_english(client, orchestrator):
    # A real enquiry goes through the real Lead Qualification agent.
    orchestrator.handle("new_enquiry", {"lead_id": "L-0001"})
    sign_in(client)
    d = client.get("/dashboard/api/live").json()
    task = d["tasks"][0]
    titles = [s["title"] for s in task["steps"]]
    # Received -> handed to the right agent -> finished, in that order.
    assert titles[0] == "New enquiry received"
    assert "Handed to Enquiry Assistant" in titles
    assert titles[-1] == "Finished" and task["status"] == "Done"
    # Steps are in diary order, and the page gets the newest diary number.
    seqs = [s["seq"] for s in task["steps"]]
    assert seqs == sorted(seqs) and d["latest_seq"] >= seqs[-1]


def test_live_shows_a_held_action_as_waiting(client, held):
    sign_in(client)
    tasks = client.get("/dashboard/api/live").json()["tasks"]
    # Every held task says "Waiting for you" and names who must decide.
    assert all(t["status"] == "Waiting for you" for t in tasks)
    assert any(s["title"].startswith("Waiting for") for t in tasks for s in t["steps"])


def test_wrong_fact_step_is_red():
    # A failed fact check becomes a red "Wrong fact caught" step with the reason.
    e = AuditEvent(seq=1, event_type="claim_check_failed", actor="claim_checker",
                   payload={"summary": "price 'PKR 1 crore': listing price is PKR 1.45 crore"})
    step = data._step(e)
    assert step["title"] == "Wrong fact caught" and step["tone"] == "bad" and "1.45 crore" in step["detail"]


def test_model_calls_are_hidden():
    # Technical lines (like each AI model call) are not shown to managers.
    assert data._step(AuditEvent(seq=1, event_type="model_call", actor="model_client", payload={})) is None


# --- safety of the page itself ---------------------------------------------------------

def test_agency_name_cannot_inject_html(client, settings):
    # Even a name with HTML in it is shown as text.
    settings.dashboard_agency_name = "<script>alert(1)</script>"
    sign_in(client)
    r = client.get("/dashboard")
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text


def test_bad_colour_setting_falls_back(client, settings):
    # A colour that is not "#RRGGBB" is ignored, so it cannot break the page's style.
    settings.dashboard_accent = "red; background:url(x)"
    sign_in(client)
    assert "--accent-light: #0D7A57;" in client.get("/dashboard").text


def test_only_listed_files_are_served(client):
    # The page's own files load...
    assert client.get("/dashboard/static/dashboard.css").status_code == 200
    assert client.get("/dashboard/static/live.js").status_code == 200
    # ...but nothing else (not the HTML templates, not other files on disk).
    assert client.get("/dashboard/static/page.html").status_code == 404
    assert client.get("/dashboard/static/..%2F..%2Fconfig.py").status_code == 404


# --- the Approvals and sign-in pages in the same design ---------------------------------

def test_approvals_page_uses_the_dashboard_design(client, held):
    sign_in(client)
    r = client.get("/queue")
    # Same frame as the dashboard: title, light/dark switch, Approvals lit up in the menu.
    assert r.status_code == 200 and "<h1>Approvals</h1>" in r.text and 'id="theme-toggle"' in r.text
    assert '<a href="/queue" aria-current="page">' in r.text and "{{" not in r.text
    # Plain English: who asks, what it is, and the two buttons (sales manager sees the reply and the post).
    assert "Reply Writer asks for your OK" in r.text and "Social media post" in r.text
    assert 'value="approve">Approve</button>' in r.text and 'value="reject">Reject</button>' in r.text
    # The menu shows how many are waiting.
    assert "2 waiting" in r.text


def test_property_agent_sees_approvals_but_not_dashboard_links(client, held):
    # S-03 is a property agent: the Overview and Live links are hidden in the menu.
    sign_in(client, staff_id="S-03")
    page = client.get("/queue").text
    assert 'href="/dashboard"  hidden>' in page and 'href="/dashboard/live"  hidden>' in page


def test_reject_says_nothing_was_sent(client, held):
    sign_in(client)
    appr = held[1].actions[0]["approval_id"]
    page = client.get("/queue").text
    block = page[page.index(f'action="/queue/{appr}"'):]
    import re
    form = {k: re.search(rf'name="{k}" value="([0-9a-f]+)"', block).group(1) for k in ("action_hash", "csrf")}
    r = client.post(f"/queue/{appr}", data={**form, "decision": "reject"}, follow_redirects=False)
    assert "Rejected: social media post. Nothing was sent." in client.get(r.headers["location"]).text


def test_curly_brackets_in_a_message_are_shown_as_they_are(client, session, settings):
    # A customer message with "{{TITLE}}" in it must not be swapped for the page title.
    from app.agents.scripted import stand_in_agents
    from app.orchestrator import Orchestrator
    from conftest import PARAMS

    odd = {**PARAMS["send_reply"], "message": "Hello {{TITLE}} <b>x</b>"}
    run_action(Orchestrator(session, stand_in_agents(), settings), "send_reply", odd)
    sign_in(client)
    page = client.get("/queue").text
    # The brackets are written as HTML codes (the browser shows "{{TITLE}}"), and the page title stays put.
    assert "Hello &#123;&#123;TITLE&#125;&#125; &lt;b&gt;x&lt;/b&gt;" in page and "{{" not in page


def test_sign_in_page_uses_the_dashboard_design(client):
    r = client.get("/queue/login?next=/dashboard")
    # Brand, light/dark switch, the dashboard's style sheet, and the page to come back to.
    assert "Sandbox Estates" in r.text and 'id="theme-toggle"' in r.text and "dashboard.css" in r.text
    assert 'name="next" value="/dashboard"' in r.text and "{{" not in r.text
