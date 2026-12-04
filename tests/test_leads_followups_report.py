"""In plain words: tests for lead priority, automatic follow-ups and the monthly report.

They check that:
  * a customer who stopped replying gets ONE reminder after 2 days, in their
    own language (English or Roman Urdu), and only after a person approves it;
  * customers who replied, said STOP, or have a viewing booked get no reminder;
  * an approved website-chat reminder shows up in the customer's chat;
  * the priority score rises with a clear budget, a viewing and more messages;
  * the monthly report counts leads, deals and follow-ups, and its time saved
    is never negative;
  * the new dashboard pages need a sign-in, and their buttons need the page's
    secret code (CSRF).
"""
# datetime = a date and time; timedelta = a length of time.
from datetime import timedelta

# FastAPI's pretend browser.
from fastapi.testclient import TestClient
# pytest = the test runner.
import pytest
# select builds database questions; sessionmaker makes a session per web request.
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

# Helpers from conftest.py: the test clock's start time, and "a person approves".
from conftest import T0, approve
# The web app and its swappable parts.
from app.api import main as api
from app.api.queue import COOKIE, settings_dep
# The pieces under test.
from app import autofollowup
from app.approval import auth
from app.chat import service as chat
from app.dashboard import monthly, pipeline
from app.db import get_session
from app.models import Appointment, Approval, ChatMessage, Lead, OutboundMessage, Task
from app.tools import followups, lead_priority


# --- helpers -------------------------------------------------------------------------

def customer(session, lead_id, text, *, lang="english", replied_hours_ago=60, name="Test Customer",
             channel="web_chat"):
    """A chat customer who wrote `text`, and to whom WE replied `replied_hours_ago` hours before T0."""
    # They wrote a little before our reply.
    wrote = T0 - timedelta(hours=replied_hours_ago + 1)
    session.add(Lead(id=lead_id, name=name, channel=channel, message=text, created_at=wrote, stage="contacted"))
    session.add(ChatMessage(conversation_id=f"C-{lead_id}", lead_id=lead_id, text=text, language=lang,
                            created_at=wrote))
    # Our reply.
    session.add(OutboundMessage(action_type="reply", lead_id=lead_id, channel=channel, text="Thanks!",
                                sent_at=T0 - timedelta(hours=replied_hours_ago)))
    session.commit()


def states(session, settings, now=T0):
    """lead id -> follow-up state, for every quiet customer."""
    return {q.lead.id: q.state for q in followups.quiet_customers(session, settings, now)}


# --- who is quiet, and when a reminder is due ----------------------------------------

def test_quiet_customer_is_due_after_two_days(session, settings):
    # Replied 60 hours ago (more than 2 days): due. Replied 10 hours ago: still waiting.
    customer(session, "L-0500", "Looking for a house in DHA Phase 6", replied_hours_ago=60)
    customer(session, "L-0501", "Need a flat in Gulshan-e-Iqbal", replied_hours_ago=10)
    s = states(session, settings)
    assert s["L-0500"] == "due" and s["L-0501"] == "waiting"
    # Only the due one is handed to the agent.
    assert [q.lead.id for q in followups.due(session, settings, T0)] == ["L-0500"]


def test_no_reminder_if_they_replied_said_stop_or_booked_a_viewing(session, settings):
    customer(session, "L-0510", "House in DHA", replied_hours_ago=60)
    customer(session, "L-0511", "Plot in Bahria", replied_hours_ago=60)
    customer(session, "L-0512", "Flat in Clifton", replied_hours_ago=60)
    # L-0510 wrote again after our reply: their turn is over, ours has begun.
    session.add(ChatMessage(conversation_id="C-L-0510", lead_id="L-0510", text="ok thanks",
                            created_at=T0 - timedelta(hours=1)))
    # L-0511 said STOP.
    session.get(Lead, "L-0511").do_not_contact = True
    # L-0512 has a viewing coming up.
    session.add(Appointment(id="V-0900", lead_id="L-0512", property_id="P-001", staff_id="S-03",
                            start=T0 + timedelta(days=1), end=T0 + timedelta(days=1, hours=1)))
    session.commit()
    assert states(session, settings) == {}


def test_reminder_is_drafted_in_roman_urdu_and_waits_for_approval(session, settings):
    customer(session, "L-0520", "DHA Phase 6 mein ghar chahiye", lang="roman_urdu", name="Ahmed Raza")
    done = autofollowup.draft_now(session, settings, now=T0)
    assert done["drafted"] == 1
    # The reminder waits in Approvals (a person must say yes).
    appr = session.execute(select(Approval).where(Approval.action_type == "send_followup")).scalar_one()
    assert appr.status == "pending" and appr.params["channel"] == "web_chat"
    text = appr.params["message"]
    # Roman Urdu, with the unsubscribe line the law requires.
    assert "Ahmed" in text and "poocha tha" in text and "unsubscribe" in text.lower()
    # The customer now shows as "drafted", and a second run drafts nothing new.
    assert states(session, settings)["L-0520"] == "drafted"
    assert autofollowup.draft_now(session, settings, now=T0)["drafted"] == 0


def test_english_customer_gets_an_english_reminder(session, settings):
    customer(session, "L-0530", "Do you have a plot in Bahria Town Karachi?", name="Sara Khan")
    autofollowup.draft_now(session, settings, now=T0)
    text = session.execute(select(Approval.params).where(Approval.action_type == "send_followup")).scalar_one()["message"]
    assert "Are you still looking?" in text and "Reply STOP to unsubscribe." in text


def test_nobody_due_starts_no_task(session, settings):
    # Nobody is quiet: the background check must not fill the history with empty tasks.
    before = session.execute(select(func.count()).select_from(Task)).scalar_one()
    assert autofollowup.draft_now(session, settings, now=T0) == {"due": 0, "drafted": 0, "task_id": None}
    assert session.execute(select(func.count()).select_from(Task)).scalar_one() == before


def test_approved_chat_reminder_shows_in_the_chat_and_is_sent_once(session, settings, clock):
    customer(session, "L-0540", "DHA Phase 6 mein ghar chahiye", lang="roman_urdu", name="Ahmed Raza")
    autofollowup.draft_now(session, settings, now=T0)
    appr = session.execute(select(Approval).where(Approval.action_type == "send_followup")).scalar_one()
    # A sales manager approves it: it is sent into the chat.
    approve(session, settings, clock, appr.id, "S-02")
    items = chat.history(session, "C-L-0540")["messages"]
    reminder = [i for i in items if i.get("kind") == "followup"]
    assert len(reminder) == 1 and "Unsubscribe" in reminder[0]["text"]
    # The approval note is in the customer's language.
    assert reminder[0]["approved"].endswith("ne approve kiya")
    # Now it is the customer's turn: state "sent", and no second reminder, even days later.
    assert states(session, settings)["L-0540"] == "sent"
    assert autofollowup.draft_now(session, settings, now=T0 + timedelta(days=5))["drafted"] == 0


# --- lead priority ---------------------------------------------------------------------

def rank_of(session, settings, lead_id, now=T0):
    """The priority row for one lead."""
    return next(r for r in lead_priority.ranked(session, settings, now) if r["id"] == lead_id)


def test_priority_rises_with_budget_and_engagement(session, settings):
    customer(session, "L-0600", "DHA Phase 6 mein apartment chahiye", lang="roman_urdu", replied_hours_ago=1)
    before = rank_of(session, settings, "L-0600")
    assert "No budget given yet" in before["reasons"]
    # They give a budget in a later message, and keep chatting.
    for text in ("budget 4.5 crore tak hai", "kya P-001 available hai?"):
        session.add(ChatMessage(conversation_id="C-L-0600", lead_id="L-0600", text=text,
                                language="roman_urdu", created_at=T0 - timedelta(minutes=5)))
    session.commit()
    after = rank_of(session, settings, "L-0600")
    assert after["score"] > before["score"]
    assert after["parts"]["budget"] > 0 and after["parts"]["engagement"] > before["parts"]["engagement"]
    assert any(r.startswith("Budget up to PKR 4.5 crore") for r in after["reasons"])


def test_viewing_booked_puts_a_lead_on_top(session, settings):
    # L-0001 has a booked viewing in the sandbox, so it is "Call first" and near the top.
    row = rank_of(session, settings, "L-0001")
    assert row["parts"]["viewing"] == 30 and row["level"] == "call_first"
    # Every score is between 0 and 100, and the list is sorted highest first.
    scores = [r["score"] for r in lead_priority.ranked(session, settings, T0)]
    assert scores == sorted(scores, reverse=True) and all(0 <= s <= 100 for s in scores)


def test_won_and_lost_leads_leave_the_list(session, settings):
    session.get(Lead, "L-0001").stage = "won"
    session.get(Lead, "L-0002").stage = "lost"
    session.commit()
    ids = {r["id"] for r in lead_priority.ranked(session, settings, T0)}
    assert "L-0001" not in ids and "L-0002" not in ids


# --- monthly report --------------------------------------------------------------------

def test_monthly_report_counts_leads_deals_and_followups(session, settings, agents, clock):
    # One deal won this month, through the normal recorded CRM update.
    agents.handle("crm", {"job": "update", "lead_id": "L-0001", "fields": {"stage": "won"}}, trusted=True)
    customer(session, "L-0700", "House in DHA", replied_hours_ago=60)
    report = monthly.monthly(session, settings, "2026-12", now=T0 + timedelta(hours=1))
    assert report["label"] == "December 2026" and report["so_far"] is True
    assert report["deals"]["won"] == 1
    # L-0700 was created on 28 Nov, so it belongs to November, not December.
    assert monthly.monthly(session, settings, "2026-11", now=T0)["leads"]["received"] >= 1
    # Time saved is an estimate and never negative.
    assert report["time"]["net_minutes"] >= 0
    # The weeks cover the whole month: 1-7, 8-14, 15-21, 22-28, 29-31.
    assert [w["label"] for w in report["weeks"]][-1] == "29–31 Dec"


def test_month_picker_ignores_odd_or_future_months():
    assert monthly.parse_month("2026-11", T0) == (2026, 11)
    assert monthly.parse_month("2027-05", T0) == (2026, 12)   # the future: this month instead
    assert monthly.parse_month("nonsense", T0) == (2026, 12)


def test_followups_page_data_words(session, settings):
    customer(session, "L-0800", "Flat in Clifton", replied_hours_ago=60)
    d = pipeline.followups(session, settings, now=T0)
    assert d["settings"]["wait"] == "2 days" and d["counts"]["due"] == 1
    assert d["customers"][0]["channel"] == "Website chat"
    assert pipeline.wait_text(2) == "2 minutes" and pipeline.wait_text(120) == "2 hours"


# --- the web pages and buttons -----------------------------------------------------------

@pytest.fixture
def client(engine, settings):
    """A pretend browser talking to the app, using the test database and settings."""
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with SessionLocal() as s:
            yield s

    api.app.dependency_overrides[get_session] = override
    api.app.dependency_overrides[settings_dep] = lambda: settings
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def sign_in(client):
    """Sign in as the sales manager (S-02)."""
    client.post("/queue/login", data={"staff_id": "S-02", "password": "demo1234", "next": "/dashboard"},
                follow_redirects=False)


@pytest.mark.parametrize("page", ["leads", "followups", "report"])
def test_new_pages_need_sign_in_and_then_load(client, page):
    r = client.get(f"/dashboard/{page}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/queue/login?next=/dashboard/{page}"
    assert client.get(f"/dashboard/api/{page}").status_code == 401
    sign_in(client)
    assert client.get(f"/dashboard/{page}").status_code == 200
    assert client.get(f"/dashboard/api/{page}").status_code == 200


def test_buttons_need_the_page_secret_code(client, settings, session):
    sign_in(client)
    # No secret code: refused.
    assert client.post("/dashboard/api/followups/run").status_code == 403
    assert client.post("/dashboard/api/leads/L-0003/stage", json={"stage": "won"}).status_code == 403
    # With the code from the page: works.
    code = auth.csrf_token(client.cookies.get(COOKIE), settings)
    assert code in client.get("/dashboard/leads").text
    headers = {"X-CSRF-Token": code}
    assert client.post("/dashboard/api/followups/run", headers=headers).json()["drafted"] == 0
    r = client.post("/dashboard/api/leads/L-0003/stage", json={"stage": "won"}, headers=headers)
    assert r.json()["ok"] is True
    session.expire_all()
    assert session.get(Lead, "L-0003").stage == "won"
    # Only "won" and "lost" are allowed.
    assert client.post("/dashboard/api/leads/L-0003/stage", json={"stage": "new"}, headers=headers).status_code == 400
