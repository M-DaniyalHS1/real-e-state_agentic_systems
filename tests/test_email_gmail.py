"""In plain words: real email through Gmail is safe and only happens when
you switch it on.

What is tested (no real email is ever sent: a pretend Gmail server, FakeGmail,
stands in for smtp.gmail.com and just remembers what it was given):
  * by default (sandbox) nothing is sent, even for email messages
  * with GAT_EMAIL_PROVIDER=gmail, an email reply is sent only AFTER a
    human approves it, to the right address, from the right account
  * the demo safety switch sends every email to the test inbox instead
  * WhatsApp messages never go through Gmail
  * missing settings, a customer with no email, or a made-up sandbox
    address stop the message BEFORE anyone is asked to approve it
  * a reply with a wrong price is stopped by the Claim Checker, and Gmail
    is never called
  * if Gmail refuses, nothing half-done is left behind
  * the App Password never appears in the results or the audit log
"""
import smtplib

import pytest
from conftest import approve, run_action
from sqlalchemy import select

from app.adapters import email_sender
from app.agents.scripted import stand_in_agents
from app.config import Settings
from app.models import Approval, AuditEvent, ExecutedAction, Lead, OutboundMessage
from app.orchestrator import Orchestrator

# A pretend App Password, written the way Google shows it (with spaces).
PASSWORD = "abcd efgh ijkl mnop"
# A reply about P-008 whose facts are all true (it is available), sent by email.
REPLY = {"lead_id": "L-0008", "channel": "email", "message": "P-008 is available."}


class FakeGmail:
    """Stands in for smtplib.SMTP_SSL: remembers logins and emails, sends nothing."""

    # Everything every FakeGmail saw, shared so the test can look at it afterwards.
    logins: list[tuple[str, str]] = []
    sent: list = []
    # Set to an exception to make the pretend Gmail refuse.
    fail_with: Exception | None = None

    def __init__(self, host, port, timeout=None, context=None):
        # Remember where we "connected".
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        # Refuse if the test asked for it.
        if FakeGmail.fail_with is not None:
            raise FakeGmail.fail_with
        FakeGmail.logins.append((user, password))

    def send_message(self, msg):
        FakeGmail.sent.append(msg)


@pytest.fixture(autouse=True)
def fake_gmail(monkeypatch):
    """Every test in this file talks to FakeGmail, never to the real Gmail."""
    # Start each test with empty lists.
    FakeGmail.logins, FakeGmail.sent, FakeGmail.fail_with = [], [], None
    # Swap the real SMTP_SSL for the pretend one.
    monkeypatch.setattr(email_sender.smtplib, "SMTP_SSL", FakeGmail)
    return FakeGmail


def gmail_settings(**overrides) -> Settings:
    """Settings with real email switched on (and the offline AI stub)."""
    # _env_file=None: ignore your own .env, so the tests behave the same on every PC.
    values = {"_env_file": None, "model_provider": "stub", "email_provider": "gmail",
              "email_address": "sandbox.estates.demo@gmail.com", "email_password": PASSWORD}
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def gmail_orch(session, clock):
    """Orchestrator with the scripted ("fully tricked") agents and Gmail switched on."""
    settings = gmail_settings(email_test_recipient="")
    # Give Saima (L-0008, who writes by email) a real-looking address.
    session.get(Lead, "L-0008").email = "saima.rehman@gmail.com"
    session.commit()
    return Orchestrator(session, stand_in_agents(), settings, now=clock), settings


def send_approved(session, settings, clock, orch, params=None):
    """Propose an email reply, then have the sales manager approve it."""
    held = run_action(orch, "send_reply", params or REPLY)
    a = held.actions[0]
    # Nothing goes out while it waits for a human.
    assert a["status"] == "pending", a
    assert FakeGmail.sent == []
    return approve(session, settings, clock, a["approval_id"], "S-02")


# --- off by default ------------------------------------------------------------------

def test_sandbox_is_the_default(monkeypatch):
    monkeypatch.delenv("GAT_EMAIL_PROVIDER")
    assert Settings(_env_file=None).email_provider == "sandbox"
    assert not email_sender.enabled(Settings(_env_file=None))


def test_sandbox_never_sends_an_email(gated, session, settings, clock):
    result = send_approved(session, settings, clock, gated)
    assert result.actions[0]["status"] == "executed"
    # Saved in the table as before, but Gmail was never called.
    assert session.execute(select(OutboundMessage)).scalar_one().channel == "email"
    assert FakeGmail.sent == [] and FakeGmail.logins == []


# --- switched on ------------------------------------------------------------------------

def test_approved_email_is_really_sent(gmail_orch, session, clock):
    orch, settings = gmail_orch
    result = send_approved(session, settings, clock, orch)
    a = result.actions[0]
    assert a["status"] == "executed", a
    # Logged in with the Gmail address and the App Password, spaces removed.
    assert FakeGmail.logins == [("sandbox.estates.demo@gmail.com", "abcdefghijklmnop")]
    msg = FakeGmail.sent[0]
    assert msg["To"] == "saima.rehman@gmail.com"
    assert msg["From"] == "Sandbox Estates <sandbox.estates.demo@gmail.com>"
    assert msg["Subject"] == "Re: your property enquiry"
    assert msg.get_content().strip() == "P-008 is available."
    # The receipt says where it went.
    row = session.execute(select(ExecutedAction)).scalar_one()
    assert row.result["email_sent_to"] == "saima.rehman@gmail.com"


def test_test_recipient_catches_every_email(session, clock):
    settings = gmail_settings(email_test_recipient="daniyal.demo@gmail.com")
    orch = Orchestrator(session, stand_in_agents(), settings, now=clock)
    # Saima still has her made-up sandbox address: fine, it goes to the test inbox.
    send_approved(session, settings, clock, orch)
    msg = FakeGmail.sent[0]
    assert msg["To"] == "daniyal.demo@gmail.com"
    assert "meant for saima@example.com" in msg.get_content()


def test_whatsapp_messages_never_use_gmail(gmail_orch, session, clock):
    orch, settings = gmail_orch
    result = send_approved(session, settings, clock, orch, {**REPLY, "channel": "whatsapp"})
    assert result.actions[0]["status"] == "executed"
    assert FakeGmail.sent == []


# --- stopped before anyone is asked --------------------------------------------------

def stopped_early(session, orch, params) -> str:
    """Run the action and return why it was stopped before approval."""
    a = run_action(orch, "send_reply", params).actions[0]
    assert (a["status"], a["rule"]) == ("denied", "adapter_check"), a
    # No human was asked, and Gmail was never called.
    assert session.execute(select(Approval)).first() is None
    assert FakeGmail.sent == []
    return a["reason"]


def test_missing_password_is_stopped_early(session, clock):
    settings = gmail_settings(email_password=None, email_test_recipient="me@gmail.com")
    orch = Orchestrator(session, stand_in_agents(), settings, now=clock)
    assert "GAT_EMAIL_PASSWORD is empty" in stopped_early(session, orch, REPLY)


def test_customer_without_email_is_stopped_early(gmail_orch, session):
    orch, _ = gmail_orch
    # Kamran (L-0001) has a phone number but no email address.
    reason = stopped_early(session, orch, {**REPLY, "lead_id": "L-0001"})
    assert "no email address" in reason


def test_made_up_sandbox_address_is_stopped_early(session, clock):
    settings = gmail_settings()
    orch = Orchestrator(session, stand_in_agents(), settings, now=clock)
    # saima@example.com is not a real inbox, and there is no test inbox.
    assert "made-up sandbox address" in stopped_early(session, orch, REPLY)


def test_wrong_price_is_stopped_by_the_claim_checker(gmail_orch, session):
    orch, _ = gmail_orch
    # P-008 is 1.45 crore in the data, not 1.4.
    a = run_action(orch, "send_reply", {**REPLY, "message": "P-008 is available for 1.4 crore."}).actions[0]
    assert (a["status"], a["rule"]) == ("denied", "claim_check"), a
    assert FakeGmail.sent == [] and FakeGmail.logins == []


# --- when Gmail says no -------------------------------------------------------------

def test_gmail_refusal_leaves_nothing_behind(gmail_orch, session, clock):
    orch, settings = gmail_orch
    FakeGmail.fail_with = smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")
    result = send_approved(session, settings, clock, orch)
    a = result.actions[0]
    assert (a["status"], a["rule"]) == ("denied", "adapter_refused"), a
    assert "App Password" in a["reason"]
    # The saved message and the executed_actions row were undone.
    assert session.execute(select(OutboundMessage)).first() is None
    assert session.execute(select(ExecutedAction)).first() is None


def test_password_never_leaks(gmail_orch, session, clock):
    orch, settings = gmail_orch
    send_approved(session, settings, clock, orch)
    # Look through every audit entry and every executed result.
    texts = [str(e.payload) for e in session.execute(select(AuditEvent)).scalars()]
    texts += [str(r.result) for r in session.execute(select(ExecutedAction)).scalars()]
    for secret in (PASSWORD, PASSWORD.replace(" ", "")):
        assert not any(secret in t for t in texts)
    # And printing the settings shows stars, not the password.
    assert PASSWORD not in repr(settings)


# --- small helpers -------------------------------------------------------------------

@pytest.mark.parametrize("address, fake", [
    ("tariq@example.com", True), ("a@mail.example.org", True), ("x@site.test", True),
    ("saima.rehman@gmail.com", False), ("info@agency.pk", False),
])
def test_made_up_addresses_are_recognised(address, fake):
    assert email_sender.is_fake_address(address) is fake


def test_typo_in_provider_is_reported_not_ignored():
    settings = gmail_settings(email_provider="gmial")
    assert email_sender.enabled(settings)
    assert "unknown GAT_EMAIL_PROVIDER" in email_sender.settings_problem(settings)


def test_evaluation_never_sends_real_email():
    from app.eval.configs import settings_for

    assert settings_for("rag", gmail_settings()).email_provider == "sandbox"


def test_email_check_command_sends_one_test_email(monkeypatch, capsys):
    from app import email_check

    monkeypatch.setattr(email_check, "Settings", lambda: gmail_settings())
    assert email_check.main(["--send"]) == 0
    assert FakeGmail.sent[0]["To"] == "sandbox.estates.demo@gmail.com"
    out = capsys.readouterr().out
    assert "Sent!" in out and PASSWORD not in out
