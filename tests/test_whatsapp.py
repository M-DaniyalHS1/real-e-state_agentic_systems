"""In plain words: tests for real WhatsApp (Meta WhatsApp Cloud API), with Meta faked.

No test ever talks to the real Meta: every "call to Meta" goes to a pretend
Meta inside the test (httpx.MockTransport), which notes what it was sent.

They check that:
  * WhatsApp is OFF by default: the webhook address does not even exist;
  * Meta's one-time set-up check works only with the right verify token;
  * a delivery without Meta's correct signature is thrown away;
  * a WhatsApp message goes through the same agents, fact check and manager
    approval as the chat page, and only the approved reply is sent back;
  * the reply is in the customer's language (Roman Urdu or English);
  * Meta sending the same message twice is handled once;
  * photos and delivery receipts do not wake the agents;
  * no reply goes out more than 24 hours after the customer's last message;
  * if Meta refuses, the reply is not marked as sent.
"""
# hashlib + hmac make Meta's signature in the tests (Meta does the same).
import hashlib
import hmac
# json turns the pretend delivery into text.
import json
# timedelta = a length of time.
from datetime import timedelta

# httpx = the web library; MockTransport makes the pretend Meta.
import httpx
# pytest = the test runner.
import pytest
# FastAPI's pretend browser.
from fastapi.testclient import TestClient
# select builds database questions; sessionmaker gives each request its own session.
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

# The language detector.
from app import language
# The WhatsApp sender (the part that talks to Meta).
from app.adapters import whatsapp_sender
# The web app.
from app.api import main as api
# The settings helper the pages use.
from app.api.queue import settings_dep
# A manager's decision on the Approvals page.
from app.approval.service import decide
# The settings.
from app.config import Settings
# Gives each request a database session (swapped for the test database).
from app.db import get_session
# The tables we look at.
from app.models import Approval, ChatMessage, Lead, OutboundMessage, Task, WhatsAppMessage, utcnow
# The check command.
from app import whatsapp_check

# Made-up values standing in for the company's real ones.
SECRET = "test-app-secret"
VERIFY = "my-made-up-verify-token"
PHONE_ID = "106540352242922"
CUSTOMER = "923001234567"


@pytest.fixture
def wa_settings():
    """Settings with WhatsApp switched ON and fully filled in (all made up)."""
    return Settings(model_provider="stub", whatsapp_enabled=True, whatsapp_access_token="EAAG-fake-token",
                    whatsapp_phone_number_id=PHONE_ID, whatsapp_business_account_id="1234567890",
                    whatsapp_verify_token=VERIFY, whatsapp_app_secret=SECRET)


@pytest.fixture
def meta(monkeypatch):
    """A pretend Meta: records every request; answers like the real one. Set meta.fail to refuse."""
    class FakeMeta:
        sent: list[dict] = []
        fail: bool = False

        def handler(self, request: httpx.Request) -> httpx.Response:
            # Asking about the phone number (the check command).
            if request.method == "GET":
                return httpx.Response(200, json={"display_phone_number": "+92 21 1234567",
                                                 "verified_name": "Test Estates", "id": PHONE_ID})
            # Sending a message: note it, and answer like Meta.
            self.sent.append({"url": str(request.url), "auth": request.headers.get("Authorization"),
                              "body": json.loads(request.content)})
            if self.fail:
                return httpx.Response(400, json={"error": {"code": 131047, "message": "Re-engagement message"}})
            return httpx.Response(200, json={"messages": [{"id": f"wamid.OUT{len(self.sent)}"}]})

    fake = FakeMeta()
    fake.sent = []
    real_client = httpx.Client
    # Every httpx.Client the sender makes talks to the pretend Meta instead of the internet.
    monkeypatch.setattr(whatsapp_sender.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(fake.handler)))
    return fake


def make_client(engine, settings):
    """A pretend browser talking to the app with these settings and the test database."""
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with SessionLocal() as s:
            yield s

    api.app.dependency_overrides[get_session] = override
    api.app.dependency_overrides[settings_dep] = lambda: settings
    return TestClient(api.app)


@pytest.fixture
def client(engine, wa_settings, meta):
    """The app with WhatsApp ON and Meta faked."""
    yield make_client(engine, wa_settings)
    api.app.dependency_overrides.clear()


def delivery(text: str | None = "Salam", wa_id: str = "wamid.IN1", kind: str = "text",
             phone: str = CUSTOMER, to_phone_id: str = PHONE_ID) -> dict:
    """What Meta sends us when a customer writes (the real shape, made-up values)."""
    message = {"from": phone, "id": wa_id, "timestamp": "1764780000", "type": kind}
    if kind == "text":
        message["text"] = {"body": text}
    elif kind == "image":
        message["image"] = {"id": "media-1", "mime_type": "image/jpeg"}
    return {"object": "whatsapp_business_account", "entry": [{"id": "1234567890", "changes": [{
        "field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "922112345678", "phone_number_id": to_phone_id},
            "contacts": [{"profile": {"name": "Kamran Ali"}, "wa_id": phone}],
            "messages": [message]}}]}]}


def post(client, data: dict, secret: str = SECRET):
    """Send a delivery to the webhook, signed the way Meta signs it."""
    body = json.dumps(data).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/whatsapp/webhook", content=body,
                       headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})


def wa_approvals(session):
    """The WhatsApp replies waiting for a manager."""
    rows = session.execute(select(Approval).where(Approval.status == "pending")).scalars()
    return [a for a in rows if a.params.get("channel") == "whatsapp"]


def approve_all(engine, settings, approve=True):
    """The sales manager (S-02) decides every waiting WhatsApp reply."""
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        for appr in wa_approvals(s):
            decide(s, settings, appr.id, "S-02", approve, appr.action_hash)


# --- off by default --------------------------------------------------------------------------

def test_whatsapp_is_off_by_default(engine, settings, meta):
    # The normal settings (what the FYP demo uses) have WhatsApp off...
    assert Settings().whatsapp_enabled is False and whatsapp_sender.enabled(settings) is False
    client = make_client(engine, settings)
    try:
        # ...so the webhook address does not exist, and nothing is stored.
        assert client.get("/whatsapp/webhook", params={"hub.mode": "subscribe"}).status_code == 404
        assert post(client, delivery()).status_code == 404
    finally:
        api.app.dependency_overrides.clear()
    with sessionmaker(bind=engine)() as s:
        assert s.execute(select(WhatsAppMessage)).first() is None
    # And Meta was never called.
    assert meta.sent == []


def test_half_set_up_is_refused_and_named(engine, meta):
    # Switched on but the token etc. are missing: the server says what is missing...
    half = Settings(model_provider="stub", whatsapp_enabled=True)
    problem = whatsapp_sender.settings_problem(half)
    assert "GAT_WHATSAPP_ACCESS_TOKEN" in problem and "GAT_WHATSAPP_APP_SECRET" in problem
    # ...and the webhook refuses to work.
    client = make_client(engine, half)
    try:
        assert post(client, delivery()).status_code == 503
    finally:
        api.app.dependency_overrides.clear()


# --- Meta's set-up check and signatures ---------------------------------------------------------

def test_meta_setup_check_needs_the_right_verify_token(client):
    ok = client.get("/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": VERIFY,
                                                 "hub.challenge": "1158201444"})
    # Right token: the challenge comes back exactly, as plain text.
    assert ok.status_code == 200 and ok.text == "1158201444"
    bad = client.get("/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "guess",
                                                  "hub.challenge": "1158201444"})
    assert bad.status_code == 403


def test_unsigned_or_wrongly_signed_messages_are_thrown_away(client, engine):
    # No signature at all.
    assert client.post("/whatsapp/webhook", json=delivery()).status_code == 401
    # Signed with the wrong secret (a stranger pretending to be Meta).
    assert post(client, delivery(), secret="wrong").status_code == 401
    with sessionmaker(bind=engine)() as s:
        assert s.execute(select(WhatsAppMessage)).first() is None and s.execute(select(Task)).first() is None


# --- the full journey ------------------------------------------------------------------------------

def test_roman_urdu_message_gets_approved_roman_urdu_reply_on_whatsapp(client, engine, wa_settings, meta):
    # The customer writes in Roman Urdu on WhatsApp.
    assert post(client, delivery("Kya P-008 abhi available hai?")).json() == {"ok": True}
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        # The agents ran: a WhatsApp lead with the customer's number and WhatsApp name.
        msg = s.execute(select(ChatMessage)).scalar_one()
        assert msg.conversation_id.startswith(f"W-{CUSTOMER}-") and msg.language == language.ROMAN_URDU
        lead = s.get(Lead, msg.lead_id)
        assert lead.channel == "whatsapp" and lead.phone == "+" + CUSTOMER and lead.name == "Kamran Ali"
        # The reply waits for a manager; nothing has gone to WhatsApp yet.
        assert len(wa_approvals(s)) == 1
    assert meta.sent == []

    # The sales manager approves it.
    approve_all(engine, wa_settings)

    # Exactly one message went to Meta: to the customer, with the token, in Roman Urdu.
    assert len(meta.sent) == 1
    out = meta.sent[0]
    assert out["url"] == f"https://graph.facebook.com/v25.0/{PHONE_ID}/messages"
    assert out["auth"] == "Bearer EAAG-fake-token"
    assert out["body"]["to"] == CUSTOMER and out["body"]["type"] == "text"
    reply = out["body"]["text"]["body"]
    assert "P-008" in reply and language.detect(reply) == language.ROMAN_URDU
    with sessionmaker(bind=engine)() as s:
        # It is also saved like every other message, as before.
        saved = s.execute(select(OutboundMessage).where(OutboundMessage.channel == "whatsapp")).scalar_one()
        assert saved.text == reply


def test_english_message_gets_english_reply(client, engine, wa_settings, meta):
    post(client, delivery("Is P-008 still available?"))
    approve_all(engine, wa_settings)
    reply = meta.sent[0]["body"]["text"]["body"]
    assert "is available at PKR 14,500,000" in reply and language.detect(reply) == language.ENGLISH


def test_rejected_reply_never_reaches_whatsapp(client, engine, wa_settings, meta):
    post(client, delivery("Is P-008 still available?"))
    approve_all(engine, wa_settings, approve=False)
    assert meta.sent == []


def test_second_message_reuses_the_same_lead(client, engine):
    post(client, delivery("Salam, Clifton mein flat chahiye", wa_id="wamid.A"))
    post(client, delivery("P-005 ki qeemat kya hai?", wa_id="wamid.B"))
    with sessionmaker(bind=engine)() as s:
        rows = s.execute(select(ChatMessage).order_by(ChatMessage.id)).scalars().all()
        assert len(rows) == 2 and rows[0].lead_id == rows[1].lead_id
        assert len([t for t in s.execute(select(Task)).scalars() if t.type == "new_enquiry"]) == 1


def test_meta_sending_the_same_message_twice_is_handled_once(client, engine):
    post(client, delivery("Is P-008 still available?", wa_id="wamid.SAME"))
    post(client, delivery("Is P-008 still available?", wa_id="wamid.SAME"))
    with sessionmaker(bind=engine)() as s:
        assert len(s.execute(select(ChatMessage)).scalars().all()) == 1
        assert len(s.execute(select(WhatsAppMessage)).scalars().all()) == 1


def test_photos_receipts_and_other_numbers_do_not_wake_the_agents(client, engine):
    # A photo: noted (it opens the 24-hour window), but the agents have nothing to read.
    assert post(client, delivery(kind="image", wa_id="wamid.PIC")).status_code == 200
    # A delivery receipt ("statuses", no messages).
    receipt = {"entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": PHONE_ID},
        "statuses": [{"id": "wamid.OUT1", "status": "read", "recipient_id": CUSTOMER}]}}]}]}
    assert post(client, receipt).status_code == 200
    # A message sent to a different number of the company: not ours.
    assert post(client, delivery("Hello", wa_id="wamid.OTHER", to_phone_id="999")).status_code == 200
    with sessionmaker(bind=engine)() as s:
        assert [m.kind for m in s.execute(select(WhatsAppMessage)).scalars()] == ["image"]
        assert s.execute(select(ChatMessage)).first() is None and s.execute(select(Task)).first() is None


# --- WhatsApp's rules ------------------------------------------------------------------------------

def test_no_reply_after_the_24_hour_window(client, engine, wa_settings, meta):
    post(client, delivery("Is P-008 still available?"))
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        # Pretend the customer wrote 25 hours ago and the manager only approves now.
        row = s.execute(select(WhatsAppMessage)).scalar_one()
        row.received_at = utcnow() - timedelta(hours=25)
        s.commit()
        problem = whatsapp_sender.check(wa_settings, s, "+" + CUSTOMER, utcnow())
        assert "24 hours" in problem
    approve_all(engine, wa_settings)
    # Nothing was sent to Meta, and no WhatsApp message counts as sent.
    assert meta.sent == []
    with sessionmaker(bind=engine)() as s:
        assert s.execute(select(OutboundMessage).where(OutboundMessage.channel == "whatsapp")).first() is None


def test_sandbox_customers_never_get_real_whatsapp(session, wa_settings):
    # The made-up sandbox customers never wrote to us, so nothing can go to them.
    lead = session.execute(select(Lead).where(Lead.phone.is_not(None))).scalars().first()
    assert "24 hours" in whatsapp_sender.check(wa_settings, session, lead.phone, utcnow())


def test_meta_refusing_means_the_reply_is_not_marked_sent(client, engine, wa_settings, meta):
    post(client, delivery("Is P-008 still available?"))
    meta.fail = True
    approve_all(engine, wa_settings)
    # Meta was asked once, said no, and the saved "sent" row was undone.
    assert len(meta.sent) == 1
    with sessionmaker(bind=engine)() as s:
        assert s.execute(select(OutboundMessage).where(OutboundMessage.channel == "whatsapp")).first() is None


def test_send_explains_metas_refusal(wa_settings, meta):
    meta.fail = True
    with pytest.raises(whatsapp_sender.WhatsAppError, match="131047"):
        whatsapp_sender.send(wa_settings, CUSTOMER, "Salam")


# --- small helpers -------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, digits", [
    ("+92 300 1234567", "923001234567"),
    ("0300-1234567", "923001234567"),
    ("923001234567", "923001234567"),
    ("", ""),
    (None, ""),
])
def test_phone_numbers_are_tidied(raw, digits):
    assert whatsapp_sender.normalize_phone(raw) == digits


def test_check_command_never_prints_secrets(monkeypatch, capsys, meta):
    # Off: it says so and succeeds.
    assert whatsapp_check.main([]) == 0
    assert "WhatsApp is OFF" in capsys.readouterr().out
    # On and complete (made-up values): it asks pretend Meta which number this is.
    for key, value in {"GAT_WHATSAPP_ENABLED": "true", "GAT_WHATSAPP_ACCESS_TOKEN": "EAAG-fake-token",
                       "GAT_WHATSAPP_PHONE_NUMBER_ID": PHONE_ID, "GAT_WHATSAPP_VERIFY_TOKEN": VERIFY,
                       "GAT_WHATSAPP_APP_SECRET": SECRET}.items():
        monkeypatch.setenv(key, value)
    assert whatsapp_check.main([]) == 0
    out = capsys.readouterr().out
    assert "Test Estates" in out
    assert "EAAG-fake-token" not in out and SECRET not in out and VERIFY not in out
