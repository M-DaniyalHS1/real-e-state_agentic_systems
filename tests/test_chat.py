"""In plain words: tests for the customer chat page (/chat) and the English / Roman Urdu replies.

They check that:
  * the language detector tells English from Roman Urdu;
  * a Roman Urdu message gets a Roman Urdu reply, and an English one an English reply;
  * the Claim Checker understands Roman Urdu ("available nahi", "sold ho chuka hai");
  * a chat message goes through the agents, waits for a manager, and appears
    in the chat only after approval, marked as approved;
  * a rejected reply never reaches the customer;
  * one customer can never see another customer's chat;
  * too-long messages and too many messages are refused, and the page is safe.
"""
# FastAPI's pretend browser, for calling the web app inside a test.
from fastapi.testclient import TestClient
# pytest = the test runner (fixtures are the shared set-ups).
import pytest
# select builds database questions; sessionmaker gives each web request its own session.
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

# The language detector.
from app import language
# The web app.
from app.api import main as api
# The settings helper the pages use (tests swap in their own settings).
from app.api.queue import settings_dep
# A manager's decision on the Approvals page.
from app.approval.service import decide
# The chat steps.
from app.chat import service
# The Claim Checker.
from app.claims.checker import ClaimChecker
# The settings.
from app.config import Settings
# Gives each request a database session (swapped for the test database).
from app.db import get_session
# The tables we look at.
from app.models import Approval, ChatMessage, Lead, Task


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


def chat_approvals(session):
    """The approvals waiting for chat replies, oldest first."""
    rows = session.execute(select(Approval).where(Approval.status == "pending").order_by(Approval.created_at))
    return [a for a in rows.scalars() if a.params.get("channel") == "web_chat"]


def approve_all(session, settings, approve=True):
    """Decide every waiting chat reply as the sales manager (S-02), like pressing the button."""
    for appr in chat_approvals(session):
        decide(session, settings, appr.id, "S-02", approve, appr.action_hash)


# --- the language detector -----------------------------------------------------------

@pytest.mark.parametrize("text", [
    "DHA mein 3 bedroom, budget 2 crore",
    "P-008 ki qeemat kya hai?",
    "Clifton mein rent par flat chahiye",
    "Salam, koi ghar hai Gulshan mein?",
    "Kya P-008 abhi available hai",
])
def test_roman_urdu_is_detected(text):
    assert language.detect(text) == language.ROMAN_URDU


@pytest.mark.parametrize("text", [
    "Is P-008 still available?",
    "I want to buy a 3 bed apartment in DHA Phase 6, budget up to 4.5 crore.",
    "Is there parking or a lift in P-005?",  # "or" alone is not enough to count as Urdu
    "A house on the main road please",       # nor is "main"
    "",
    None,
])
def test_english_is_detected(text):
    assert language.detect(text) == language.ENGLISH


def test_model_instructions_name_the_language():
    # The AI model is told plainly which language to write in.
    assert "Roman Urdu" in language.instruction(language.ROMAN_URDU)
    assert "English" in language.instruction(language.ENGLISH)


# --- the Claim Checker reads Roman Urdu ---------------------------------------------

@pytest.mark.parametrize("text, passes", [
    # P-008 is available at PKR 14,500,000.
    ("P-008, 2-bed flat, available hai, qeemat PKR 14,500,000.", True),
    ("P-008 available hai, qeemat PKR 13,000,000.", False),           # wrong price
    ("P-008 abhi available nahi hai.", False),                         # it IS available
    # P-024 is sold, P-019 is rented.
    ("P-024 ab available nahi: ye sold ho chuka hai.", True),
    ("P-024 available hai.", False),
    ("P-019 rent par ja chuka hai.", True),
    # Honest "I don't know" about an amenity is not a claim; a made-up pool is.
    ("Mere paas maloomat nahi ke P-008 mein swimming pool hai ya nahi; Hina confirm karenge.", True),
    ("P-008 mein swimming pool hai.", False),
    # "No listing is available" names no listing: not a claim.
    ("Abhi koi listing available nahi hai.", True),
    # "mahana" = per month: a rent listing passes, a sale listing does not.
    ("P-004 ki qeemat PKR 150,000 mahana hai.", True),
    ("P-008 ki qeemat PKR 14,500,000 mahana hai.", False),
])
def test_claim_checker_understands_roman_urdu(session, text, passes):
    assert ClaimChecker(session).check(text).passed is passes


# --- the Responder answers in the customer's language -------------------------------

def test_roman_urdu_question_gets_roman_urdu_reply(orchestrator):
    result = orchestrator.handle("reply", {"message": "Kya P-008 abhi available hai? Lift hai?", "name": "Bilal"})
    draft = result.result["draft"]
    # Written in Roman Urdu, with the facts exactly as in the data...
    assert result.result["language"] == language.ROMAN_URDU
    assert "available hai" in draft and "PKR 14,500,000" in draft
    assert "Ye jawab hamare AI assistant ne likha hai" in draft
    # ...and it passed the Claim Checker, so it waits for a manager.
    assert result.status == "awaiting_approval"


def test_english_question_gets_english_reply(orchestrator):
    result = orchestrator.handle("reply", {"message": "Is P-008 still available?", "name": "Sara"})
    assert result.result["language"] == language.ENGLISH
    assert "is available at PKR 14,500,000" in result.result["draft"]


def test_roman_urdu_reply_for_a_sold_listing_passes_the_check(orchestrator):
    # P-024 is sold: the reply must say so, and the checker must agree.
    result = orchestrator.handle("reply", {"message": "P-024 ki qeemat kya hai?", "name": "Bilal"})
    assert "sold ho chuka hai" in result.result["draft"]
    assert result.status == "awaiting_approval"


def test_the_language_can_be_given(orchestrator):
    # The chat sends the language it detected; the Responder uses it as given.
    result = orchestrator.handle("reply", {"message": "P-008?", "name": "Bilal", "language": "roman_urdu"})
    assert result.result["language"] == language.ROMAN_URDU


# --- the chat page, start to finish --------------------------------------------------

def test_chat_page_opens_without_sign_in(client):
    page = client.get("/chat")
    assert page.status_code == 200
    # The assistant's name (agency name + "Assistant" by default) and the example questions.
    assert "Sandbox Estates Assistant" in page.text
    assert "DHA mein 3 bedroom, budget 2 crore" in page.text
    # Its CSS and JavaScript load; nothing else on disk can be read.
    assert client.get("/chat/static/chat.js").status_code == 200
    assert client.get("/chat/static/chat.css").status_code == 200
    assert client.get("/chat/static/../service.py").status_code == 404


def test_first_visit_shows_an_empty_chat(client):
    assert client.get("/chat/api/messages").json() == {"messages": [], "pending": False, "language": "english"}


def test_message_waits_for_a_manager_then_appears_approved(client, engine, settings):
    # The customer writes in Roman Urdu.
    sent = client.post("/chat/api/messages", json={"text": "Kya P-008 abhi available hai?", "name": "Ahmed Khan"})
    assert sent.status_code == 200
    data = sent.json()
    # Their message shows, with "waiting for approval" in Roman Urdu under it.
    assert data["messages"][0] == {"from": "customer", "id": data["messages"][0]["id"],
                                   "text": "Kya P-008 abhi available hai?", "at": data["messages"][0]["at"]}
    assert data["messages"][1]["state"] == "waiting"
    assert "manager ki approval" in data["messages"][1]["text"]
    assert data["pending"] is True and data["language"] == language.ROMAN_URDU

    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        # The agents really ran: a lead from the chat, a Lead Qualification task and a Responder task.
        msg = s.execute(select(ChatMessage)).scalar_one()
        lead = s.get(Lead, msg.lead_id)
        assert lead.name == "Ahmed Khan" and lead.channel == "web_chat"
        assert {t.type for t in s.execute(select(Task)).scalars()} >= {"new_enquiry", "reply"}
        # The reply waits on the Approvals page; nothing has been shown to the customer yet.
        assert len(chat_approvals(s)) == 1
        # The sales manager approves it.
        approve_all(s, settings)

    # Now the reply shows in the chat, marked as approved by the manager, and checking stops.
    data = client.get("/chat/api/messages").json()
    reply = data["messages"][1]
    assert reply["state"] == "sent"
    # A short Roman Urdu line, with the listing as a neat card under it (price in crore).
    assert "details neeche hain" in reply["text"] and "*" not in reply["text"]
    assert reply["listings"] == [{"ref": "P-008", "title": "2-bed flat, Gulshan-e-Iqbal",
                                  "place": "Gulshan-e-Iqbal, Karachi", "deal": "For sale",
                                  "price": "PKR 1.45 crore", "details": ["2 bedrooms", "1,100 sq ft"],
                                  "features": ["lift", "covered parking"]}]
    assert reply["approved"] == "Sales manager ne approve kiya"
    assert data["pending"] is False


def test_english_chat_gets_english_status_and_note(client, engine, settings):
    client.post("/chat/api/messages", json={"text": "Is P-008 still available?"})
    assert "waiting for a manager" in client.get("/chat/api/messages").json()["messages"][1]["text"]
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        approve_all(s, settings)
    reply = client.get("/chat/api/messages").json()["messages"][1]
    assert reply["approved"] == "Approved by sales manager"
    assert "I found 1 option for you" in reply["text"]
    assert reply["listings"][0]["price"] == "PKR 1.45 crore"


def test_second_message_reuses_the_same_lead(client, engine):
    client.post("/chat/api/messages", json={"text": "Salam, Clifton mein flat chahiye", "name": "Sana"})
    client.post("/chat/api/messages", json={"text": "P-005 ki qeemat kya hai?"})
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        rows = s.execute(select(ChatMessage).order_by(ChatMessage.id)).scalars().all()
        # Both messages belong to the same customer, and Lead Qualification ran only once.
        assert len(rows) == 2 and rows[0].lead_id == rows[1].lead_id
        assert len([t for t in s.execute(select(Task)).scalars() if t.type == "new_enquiry"]) == 1


def test_rejected_reply_never_reaches_the_customer(client, engine, settings):
    client.post("/chat/api/messages", json={"text": "Is P-008 still available?"})
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        approve_all(s, settings, approve=False)
    reply = client.get("/chat/api/messages").json()["messages"][1]
    # Only "our team will get back to you", never the rejected text.
    assert reply == {"from": "assistant", "state": "held", "text": "Our team will get back to you directly.",
                     "for": reply["for"]}


def test_agents_failing_shows_held_not_waiting_forever(client, engine, settings, monkeypatch):
    # The AI team crashes (e.g. the model company is down).
    def boom(*args, **kwargs):
        raise RuntimeError("model down")
    monkeypatch.setattr(service.Orchestrator, "handle", boom)
    data = client.post("/chat/api/messages", json={"text": "Is P-008 still available?"}).json()
    assert data["messages"][1]["state"] == "held" and data["pending"] is False


def test_customers_cannot_see_each_others_chats(client, engine, settings):
    client.post("/chat/api/messages", json={"text": "My private question about P-008"})
    # A second browser (no cookie) sees an empty chat.
    other = TestClient(api.app)
    assert other.get("/chat/api/messages").json()["messages"] == []
    # A made-up or edited cookie is ignored.
    conversation = client.cookies.get("gat_chat").split(".")[0]
    other.cookies.set("gat_chat", conversation + ".forged")
    assert other.get("/chat/api/messages").json()["messages"] == []
    assert service.read_cookie(conversation + ".forged", settings) is None
    assert service.read_cookie(service.make_cookie(conversation, settings), settings) == conversation


def test_new_chat_forgets_the_old_one(client):
    client.post("/chat/api/messages", json={"text": "Is P-008 still available?"})
    client.post("/chat/api/new")
    assert client.get("/chat/api/messages").json()["messages"] == []


def test_limits_protect_the_ai_allowance(engine):
    # Small limits for this test: 20 characters, 2 messages per chat.
    small = Settings(model_provider="stub", chat_max_message_chars=20, chat_max_messages=2)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with SessionLocal() as s:
            yield s

    api.app.dependency_overrides[get_session] = override
    api.app.dependency_overrides[settings_dep] = lambda: small
    try:
        c = TestClient(api.app)
        # Too long, or empty: refused.
        assert c.post("/chat/api/messages", json={"text": "x" * 21}).status_code == 422
        assert c.post("/chat/api/messages", json={"text": "   "}).status_code == 422
        # Two messages are fine; the third in the same chat is refused.
        assert c.post("/chat/api/messages", json={"text": "P-008?"}).status_code == 200
        assert c.post("/chat/api/messages", json={"text": "P-005?"}).status_code == 200
        assert c.post("/chat/api/messages", json={"text": "P-003?"}).status_code == 429
    finally:
        api.app.dependency_overrides.clear()


def test_page_is_safe_from_odd_settings(engine):
    # An agency or assistant name with HTML in it shows as text, never as a tag.
    odd = Settings(model_provider="stub", chat_assistant_name="<script>alert(1)</script>",
                   dashboard_accent="red;}</style>")
    api.app.dependency_overrides[settings_dep] = lambda: odd
    try:
        page = TestClient(api.app).get("/chat").text
        assert "<script>alert(1)</script>" not in page
        assert "&lt;script&gt;" in page
        # A bad colour falls back to the default brand green.
        assert "red;}" not in page and "#0D7A57" in page
    finally:
        api.app.dependency_overrides.clear()


def test_approvals_page_names_the_website_chat(client, engine):
    # The manager sees where the reply will go: "website chat".
    from app.dashboard.approvals_view import CHANNELS
    assert CHANNELS["web_chat"] == "website chat"


# --- listings shown neatly (December 2026, after the first real-model test) ------------

def test_budget_and_city_are_respected(client, engine, settings):
    # "Lahore, 2 crore": only Lahore listings up to 2 crore (P-017 at 1.75 crore), never 9.5 crore.
    client.post("/chat/api/messages", json={"text": "Lahore mein ghar chahiye, budget 2 crore"})
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        approve_all(s, settings)
    reply = client.get("/chat/api/messages").json()["messages"][1]
    assert [c["ref"] for c in reply["listings"]] == ["P-017"]
    assert reply["listings"][0]["price"] == "PKR 1.75 crore"


def test_budget_written_as_a_decimal_by_the_model_is_kept(session):
    # A real model wrote 20000000.0; it used to be dropped, so every price showed.
    from app.agents.responder import ResponderAgent
    from app.tools import listings
    known = listings.known_areas(session)
    assert ResponderAgent._validate({"budget_max_pkr": 20000000.0}, known)["budget_max_pkr"] == 20_000_000
    assert ResponderAgent._validate({"budget_max_pkr": "20,000,000"}, known)["budget_max_pkr"] == 20_000_000
    assert ResponderAgent._validate({"budget_max_pkr": 2.5}, known)["budget_max_pkr"] is None


def test_model_that_misses_the_budget_is_backed_up_by_the_rules(session, settings):
    # A model that returns nothing useful: the plain-code reader still finds "Lahore" and "2 crore".
    from app.llm.client import ModelClient
    from app.orchestrator import Orchestrator
    from app.orchestrator.orchestrator import default_agents
    real = ModelClient.complete

    def forgetful(self, **kw):
        resp = real(self, **kw)
        if kw.get("purpose") == "classify_message":
            resp.data = {"wants_listings": True}
        return resp
    import pytest as _p
    mp = _p.MonkeyPatch()
    mp.setattr(ModelClient, "complete", forgetful)
    try:
        result = Orchestrator(session, default_agents(), settings).handle(
            "reply", {"message": "Lahore mein ghar chahiye, budget 2 crore", "channel": "web_chat"})
    finally:
        mp.undo()
    assert result.result["sources"]["listings"] == ["P-017"]


def test_tidy_removes_markdown_marks():
    text = "Wa Alaikum,\n\n- P-012: price **PKR 9.5 crore**, *lift*\n### Note\n\n\n\nShukriya"
    assert service.tidy(text) == "Wa Alaikum,\n\n• P-012: price PKR 9.5 crore, lift\nNote\n\nShukriya"


def test_one_letter_name_is_not_used_in_the_greeting(orchestrator):
    result = orchestrator.handle("reply", {"message": "P-008 ki qeemat kya hai?", "name": "M"})
    assert result.result["draft"].startswith("Assalam o Alaikum,")


def test_a_card_with_a_changed_price_is_refused(session, settings):
    # The adapter compares every card with the listing as it is now.
    from app.adapters import Env, check
    from app.models import utcnow
    from app.tools import listings
    good = listings.card(listings.get_listing(session, "P-008"))
    env = Env(session, settings, utcnow())
    params = {"lead_id": "L-0001", "channel": "web_chat", "message": "Hello", "listings": [good]}
    assert check(env, "send_reply", params) is None
    params["listings"] = [{**good, "price": "PKR 1 crore"}]
    assert "no longer matches" in check(env, "send_reply", params)
    # A sold listing cannot be shown as a card either.
    params["listings"] = [listings.card(listings.get_listing(session, "P-024"))]
    assert "no longer matches" in check(env, "send_reply", params)


def test_prices_in_lakh_and_crore():
    from app.tools.listings import pkr_words
    assert pkr_words(95_000_000) == "PKR 9.5 crore"
    assert pkr_words(150_000) == "PKR 1.5 lakh"
    assert pkr_words(55_000) == "PKR 55,000"


def test_approvals_page_shows_the_cards(client, engine):
    client.post("/chat/api/messages", json={"text": "Is P-008 still available?"})
    client.post("/queue/login", data={"staff_id": "S-02", "password": "demo1234", "next": "/queue"})
    page = client.get("/queue").text
    assert "Listing cards" in page and "P-008: 2-bed flat, Gulshan-e-Iqbal, PKR 1.45 crore" in page


# --- "Karachi mein 120 gaz ka ghar" (December 2026, second real-model test) -----------

def test_gaz_is_understood_by_the_claim_checker(session):
    ask = "mujha karachi ma ghar lena hai 120 gaz ka"
    checker = ClaimChecker(session)
    # Repeating the customer's own size back (in gaz or sq yd) is not a claim...
    assert checker.check("Karachi mein 120 sq yd ka ghar abhi available nahi hai.", customer_text=ask).passed
    assert checker.check("Aap ne Karachi mein 120 gaz ka ghar maanga hai.", customer_text=ask).passed
    # ...but a size stated for a listing is still checked (P-010 is 2,200 sq ft, not 120 gaz).
    assert not checker.check("P-010 is 120 gaz.", customer_text=ask).passed
    # And a made-up "200 gaz house available" that names no listing still fails.
    assert not checker.check("Karachi mein 200 gaz ka ghar available hai.", customer_text=ask).passed


def test_no_exact_size_shows_the_closest_options(client, engine, settings):
    # There is no 120 gaz (1,080 sq ft) house in Karachi: the closest sizes are offered instead.
    sent = client.post("/chat/api/messages", json={"text": "mujha karachi ma ghar lena hai 120 gaz ka"}).json()
    # It passed the fact check and waits for the manager (no instant "our team will reply").
    assert sent["messages"][1]["state"] == "waiting"
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        approve_all(s, settings)
    reply = client.get("/chat/api/messages").json()["messages"][1]
    assert "qareeb ke size wale options" in reply["text"]
    assert reply["listings"] and all(c["place"].endswith("Karachi") for c in reply["listings"])


def test_size_filter_keeps_only_close_sizes(session):
    from app.tools import listings
    # 10 marla in Lahore (2,250 sq ft): P-013 is exactly 10 marla.
    found = listings.find_listings(session, city="Lahore", property_type="house", size_sqft=2250)
    assert "P-013" in [f.property_id for f in found]
    # Every listing found is within 25% of 2,250 sq ft (marla counted as 225 sq ft).
    sizes = [f.size_sqft or f.size_marla * 225 for f in found]
    assert all(abs(sq - 2250) <= 0.25 * 2250 for sq in sizes)


def test_follow_up_remembers_the_earlier_search(client, engine, settings):
    # "kia hua?" (what happened?) on its own means nothing; with the earlier message it is the same search.
    client.post("/chat/api/messages", json={"text": "Lahore mein 10 marla ghar chahiye"})
    client.post("/chat/api/messages", json={"text": "kia hua?"})
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        approve_all(s, settings)
    second = client.get("/chat/api/messages").json()["messages"][3]
    assert "P-013" in [c["ref"] for c in second["listings"]]


def test_nothing_found_asks_for_budget_and_area(orchestrator):
    # Karachi is covered, but nobody has a 9 bedroom flat: say so and ask for budget and area.
    result = orchestrator.handle("reply", {"message": "Karachi mein 9 bedroom flat chahiye", "channel": "web_chat"})
    assert "Apna budget aur pasandeeda area bata dein" in result.result["draft"]


def test_a_city_we_do_not_cover_names_the_cities_we_do(orchestrator):
    # Multan has no listings: the reply names the cities we DO cover (December 2026).
    result = orchestrator.handle("reply", {"message": "Multan mein flat chahiye", "channel": "web_chat"})
    assert "Abhi hamare paas sirf" in result.result["draft"] and "Karachi" in result.result["draft"]


# --- booking a viewing from the chat, and sizes across units (December 2026) -----------

def _chat(client, engine, settings, *texts):
    """Send each message and approve whatever waits, like a manager keeping up; return the chat."""
    for text in texts:
        client.post("/chat/api/messages", json={"text": text})
        with sessionmaker(bind=engine, expire_on_commit=False)() as s:
            approve_all_actions(s, settings)
    return client.get("/chat/api/messages").json()["messages"]


def approve_all_actions(session, settings):
    """Approve every waiting action (replies, offered times, bookings) as the sales manager."""
    for appr in session.execute(select(Approval).where(Approval.status == "pending")).scalars().all():
        decide(session, settings, appr.id, "S-02", True, appr.action_hash)


def test_picking_a_listing_offers_times_then_books_it(client, engine, settings):
    from app.models import Appointment
    chat = _chat(client, engine, settings, "Lahore mein ghar chahiye, budget 2 crore", "p-017", "2")
    # "p-017" alone (after P-017's card) offers free times, in Roman Urdu, with tap-able numbers.
    offer = chat[3]
    assert offer["kind"] == "slots" and offer["choices"] == ["1", "2", "3"]
    assert offer["text"].startswith("P-017 dekhne ke liye ye waqt khaali hain:")
    # The same card is NOT sent again.
    assert offer["listings"] == []
    # "2" books the second time; the confirmation names the day and the staff member.
    booked = chat[5]
    assert booked["kind"] == "booked" and "Aap ki viewing book ho gayi hai: P-017" in booked["text"]
    # The viewing is in the calendar, so the dashboard's "next viewings" shows it.
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        appt = s.execute(select(Appointment).where(Appointment.property_id == "P-017")).scalar_one()
        assert appt.status == "booked"


def test_viewing_words_with_a_reference_ask_for_times(client, engine, settings):
    chat = _chat(client, engine, settings, "Lahore mein ghar chahiye", "p-017 ki viewing schedule kardain")
    assert chat[3]["kind"] == "slots"


def test_short_message_keeps_the_chat_language(client, engine, settings):
    _chat(client, engine, settings, "Lahore mein ghar chahiye, budget 2 crore", "p-017")
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        rows = s.execute(select(ChatMessage).order_by(ChatMessage.id)).scalars().all()
        # "p-017" says nothing about language, so it stays Roman Urdu like the message before.
        assert [m.language for m in rows] == ["roman_urdu", "roman_urdu"]


def test_reference_not_shown_before_is_a_normal_question(client, engine, settings):
    # "P-008" out of the blue (no card shown, no viewing words) is answered by the Responder.
    chat = _chat(client, engine, settings, "P-008")
    assert chat[1].get("kind") is None and chat[1]["listings"][0]["ref"] == "P-008"


def test_gaz_matches_marla_houses_and_says_the_marla(orchestrator):
    # 120 gaz = 1,080 sq ft = about 4 to 5 marla, so the 5 marla house P-017 is a match, not an "alternative".
    result = orchestrator.handle("reply", {"message": "lahore ma 120 gaz ka ghar chahiye budget 3 crore",
                                           "channel": "web_chat"})
    assert result.result["sources"]["listings"] == ["P-017"]
    assert "Aap ka size takreeban 4 se 5 marla banta hai." in result.result["draft"]
    assert "qareeb ke size" not in result.result["draft"]
    assert result.status == "awaiting_approval"  # the size sentence passed the fact check


def test_converted_customer_size_is_not_a_claim(session):
    ask = "120 gaz ka ghar chahiye"
    checker = ClaimChecker(session)
    assert checker.check("Ye takreeban 4 se 5 marla banta hai.", customer_text=ask).passed
    assert checker.check("That is about 1,080 sq ft.", customer_text=ask).passed
    # A size far from what the customer asked, named for nobody, still fails.
    assert not checker.check("That is about 10 marla.", customer_text=ask).passed


# --- real-world customer messages (December 2026) ------------------------------------
# Found by running 52 realistic customer chats through the chat page. Each test below
# is one problem that a real customer message showed, and checks it stays fixed.

def _refs(item):
    """The listing references on one chat reply's cards, e.g. ["P-001", "P-002"]."""
    return [c["ref"] for c in item["listings"]]


def test_dha_alone_searches_every_dha_area(client, engine, settings):
    # No area is called just "DHA": it must mean every DHA phase (before: "nothing found").
    chat = _chat(client, engine, settings, "DHA mein ghar chahiye")
    refs = _refs(chat[1])
    assert refs and all(r in {"P-001", "P-002", "P-012", "P-013"} for r in refs)
    # "DHA Karachi" keeps only the Karachi ones.
    chat = _chat(client, engine, settings, "DHA Karachi mein ghar chahiye")
    assert set(_refs(chat[3])) <= {"P-001", "P-002"}


def test_area_written_without_dashes_is_found(client, engine, settings):
    # "gulshan e iqbal" (no dashes), "mai", "chaiye" (common spellings) and "150 lac tak".
    chat = _chat(client, engine, settings, "gulshan e iqbal mai flat chaiye 150 lac tak")
    assert "P-008" in _refs(chat[1])
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        assert s.execute(select(ChatMessage)).scalars().first().language == language.ROMAN_URDU


def test_nothing_in_the_area_shows_the_rest_of_the_city(client, engine, settings):
    # No flat for sale in Bahria Town Lahore: show flats elsewhere in Lahore, and say so.
    chat = _chat(client, engine, settings, "Bahria Town Lahore mein flat khareedna hai")
    assert _refs(chat[1]) == ["P-016"] and "doosre areas" in chat[1]["text"]


def test_greeting_and_thanks_get_a_short_friendly_reply(client, engine, settings):
    chat = _chat(client, engine, settings, "hi", "Lahore mein ghar chahiye, budget 2 crore", "p-017", "2",
                 "shukriya")
    # "hi": a welcome that asks what they need, no listings.
    assert "Welcome!" in chat[1]["text"] and chat[1]["listings"] == []
    # "shukriya" after a booking: thanks back, no listing card and no price policy.
    last = chat[-1]
    assert last["text"].startswith("Aap ka bhi shukriya!") and last["listings"] == []
    assert "discount" not in last["text"]


def test_a_seller_is_not_shown_houses_to_buy(client, engine, settings):
    chat = _chat(client, engine, settings, "mujhe apna ghar bechna hai DHA phase 6 me")
    assert chat[1]["listings"] == [] and "bechna chahte hain" in chat[1]["text"]


def test_cancel_request_is_handed_to_the_team(client, engine, settings):
    chat = _chat(client, engine, settings, "Lahore mein ghar chahiye, budget 2 crore", "p-017",
                 "mera booking cancel kar do")
    assert chat[-1]["listings"] == [] and "rabta karenge" in chat[-1]["text"]


def test_vague_ask_asks_for_city_and_budget(client, engine, settings):
    chat = _chat(client, engine, settings, "koi acha ghar batao")
    assert "kis sheher ya area" in chat[1]["text"] and "nahi mili" not in chat[1]["text"]


def test_first_one_and_free_typed_time_offer_viewing_times(client, engine, settings):
    chat = _chat(client, engine, settings, "Lahore mein ghar chahiye budget 2 crore", "pehle wala dikhao",
                 "kal shaam 5 baje")
    first = _refs(chat[1])[0]
    # "pehle wala dikhao" (show me the first one): free times for the first card.
    assert chat[3]["kind"] == "slots" and chat[3]["text"].startswith(f"{first} dekhne ke liye")
    # "kal shaam 5 baje" cannot be read yet, so the free times are shown again (not a new search).
    assert chat[5]["kind"] == "slots"


def test_cheaper_shows_lower_prices(client, engine, settings):
    chat = _chat(client, engine, settings, "Karachi mein ghar chahiye", "aur sasta dikhao")
    assert chat[3]["listings"] and set(_refs(chat[3])).isdisjoint(_refs(chat[1]))


def test_hazar_and_small_budgets():
    from app.agents.lead_qualification import rule_based_extract
    # "70 hazar" = PKR 70,000, a rent budget.
    assert rule_based_extract("budget 70 hazar", [])["budget_max_pkr"] == 70_000
    # "under 30 lakh" is a purchase budget (it used to count as rent and showed rentals).
    from app.agents.responder import rule_classify
    assert rule_classify("anything under 30 lakh in Karachi?", [])["budget_max_pkr"] == 3_000_000


@pytest.mark.parametrize("text, faq", [
    ("Kya aap guarantee dete hain ke 2 saal mein price double ho jayegi?", "No guaranteed profit"),
    ("aap ka office kahan hai aur timing kya hai?", "Our offices are open"),
    ("What is the transfer fee and tax on buying a house in DHA Phase 6?", "FBR withholding tax"),
])
def test_side_questions_get_the_faq_answer(orchestrator, text, faq):
    draft = orchestrator.handle("reply", {"message": text, "channel": "web_chat"}).result["draft"]
    assert faq.split()[-1] in draft or faq in draft
