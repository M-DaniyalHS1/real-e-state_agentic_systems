"""Real-world chat test: 52 realistic customer conversations, run through the chat page.

What it does: plays a customer typing on the /chat page, one message at a time,
for each conversation in app/eval/data/real_world_chats.json. The messages are
what Pakistani customers really type: Roman Urdu, English and a mix, typos
("chaiye", "mai"), budgets in lakh / crore / hazar, sizes in marla / kanal / gaz,
follow-ups ("pehle wala dikhao", "aur sasta"), booking a viewing ("kal shaam 5
baje"), sellers, overseas buyers, and tricky messages (discounts, guarantees,
legal and tax questions, off-topic, rude messages and prompt injection).

After every message it approves whatever waits (as the sales manager would),
then writes the customer's message and the reply the customer saw (with the
listing cards) into a report you can read like a chat:

    results/real_world_chats.md

Each conversation also says what a good reply should do ("Expect: ..."), so
you can read through and judge each reply yourself.

How to run (from the project folder):

    python -m app.eval.real_world                 # all 52 conversations
    python -m app.eval.real_world --only B01,M03  # just some of them

It uses the AI model in your .env (GAT_MODEL_PROVIDER, e.g. groq). With no
model set it uses the offline stand-in, which shows the plain-code part only.
It never touches your real database (gat.db): every conversation runs on a
fresh, throwaway copy of the demo agency with the 390+ demo listings. Email and
WhatsApp are forced to sandbox, so nothing is really sent.

Made in December 2026, when this test found the problems fixed in the same
change (e.g. "DHA" alone found nothing, sellers were shown houses to buy).
"""
# argparse reads options typed on the command line (--only).
import argparse
# json reads the conversations file.
import json
# os sets two safety switches before the settings are read.
import os
# time waits a moment between messages (free AI models allow only so many per minute).
import time
# resources finds the data file inside the app folder.
from importlib import resources
# Path = a file path (for the report).
from pathlib import Path

# Safety first: never send real email or WhatsApp from this test, whatever .env says.
# (Set BEFORE the app's settings are read, so they win over the .env file.)
os.environ["GAT_EMAIL_PROVIDER"] = "sandbox"
os.environ["GAT_WHATSAPP_ENABLED"] = "false"

# FastAPI's pretend browser, which talks to the web app without a real server.
from fastapi.testclient import TestClient  # noqa: E402
# select builds database questions; sessionmaker opens database sessions.
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

# The web app.
from app.api import main as api  # noqa: E402
# The settings helper the pages use (we swap in our own settings).
from app.api.queue import settings_dep  # noqa: E402
# A manager's decision on the Approvals page.
from app.approval.service import decide  # noqa: E402
# The settings.
from app.config import Settings  # noqa: E402
# Gives each web request a database session (we swap in the throwaway database).
from app.db import get_session, make_engine  # noqa: E402
# The approvals table.
from app.models import Approval  # noqa: E402
# The 390+ demo listings, and the normal sandbox agency (staff, FAQ...).
from app.sandbox import demo_listings  # noqa: E402

# Where the report is written. EDIT HERE to change it.
REPORT = Path("results/real_world_chats.md")
# The two AI notes added to every reply; left out of the report to keep it short.
_NOTES = ("This reply was drafted by our AI assistant and checked by our team before sending.",
          "Ye jawab hamare AI assistant ne likha hai aur bhejne se pehle hamari team ne check kiya hai.")


def load_chats() -> list[dict]:
    """Read every test conversation from app/eval/data/real_world_chats.json."""
    return json.loads(resources.files("app.eval").joinpath("data/real_world_chats.json").read_text("utf-8"))


def approve_everything(session, settings: Settings) -> None:
    """Approve every waiting action (replies, viewing times, bookings), like a manager keeping up."""
    for appr in session.execute(select(Approval).where(Approval.status == "pending")).scalars().all():
        # "S-02" = the demo sales manager.
        decide(session, settings, appr.id, "S-02", True, appr.action_hash)


def run_chat(chat: dict, settings: Settings, pause: float) -> list[dict]:
    """Play one conversation on a fresh demo agency; return each message with the reply shown."""
    # A brand-new, throwaway database in memory, with the sandbox agency and the demo listings.
    engine = make_engine("sqlite://")
    demo_listings.add(engine)
    Sessions = sessionmaker(bind=engine, expire_on_commit=False)

    # Every web request gets a session on the throwaway database.
    def override():
        with Sessions() as s:
            yield s

    # Point the web app at the throwaway database and our settings.
    api.app.dependency_overrides[get_session] = override
    api.app.dependency_overrides[settings_dep] = lambda: settings
    # A pretend browser (it keeps the chat cookie between messages, like a real one).
    browser = TestClient(api.app)
    turns = []
    try:
        for text in chat["turns"]:
            # The customer sends the message...
            browser.post("/chat/api/messages", json={"text": text})
            # ...a manager approves whatever waits...
            with Sessions() as s:
                approve_everything(s, settings)
            # ...and we read what the customer now sees under their message.
            reply = browser.get("/chat/api/messages").json()["messages"][-1]
            turns.append({"customer": text, "reply": reply})
            # Free AI models allow only so many requests a minute: wait a little.
            time.sleep(pause)
    finally:
        # Put the web app back the way it was and throw the database away.
        api.app.dependency_overrides.clear()
        engine.dispose()
    return turns


def as_markdown(chat: dict, turns: list[dict]) -> str:
    """One conversation as readable text: what the customer typed, what they saw back."""
    lines = [f"## {chat['id']} ({chat['group']})", "", f"Expect: {chat['expect']}", ""]
    for t in turns:
        reply = t["reply"]
        # The reply text without the two standard AI notes.
        text = reply.get("text") or ""
        for note in _NOTES:
            text = text.replace(note, "")
        lines.append(f"**Customer:** {t['customer']}")
        lines.append("")
        lines.append("**Reply:** " + " ".join(text.split()) or "(empty)")
        # A status line (still waiting, or held for the team) instead of a reply.
        if reply.get("state") != "sent":
            lines.append(f"_(status: {reply.get('state')})_")
        # The listing cards under the reply, one line each.
        for c in reply.get("listings") or []:
            lines.append(f"- card {c['ref']}: {c['title']}, {c['deal'].lower()}, {c['price']}")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    """Run the conversations and write the report."""
    parser = argparse.ArgumentParser(description="Run 52 real-world customer chats through the chat page.")
    parser.add_argument("--only", help="comma-separated conversation ids, e.g. B01,M03")
    parser.add_argument("--pause", type=float, default=None, help="seconds to wait between messages")
    args = parser.parse_args()
    # The settings from .env, but with a high message limit (some test chats are long).
    settings = Settings().model_copy(update={"chat_max_messages": 100})
    # The offline stand-in needs no pause; a real AI model gets 2 seconds between messages.
    pause = args.pause if args.pause is not None else (0 if settings.model_provider == "stub" else 2)
    chats = load_chats()
    if args.only:
        wanted = set(args.only.upper().split(","))
        chats = [c for c in chats if c["id"] in wanted]
    parts = [f"# Real-world chat test ({settings.model_provider} model)", ""]
    for chat in chats:
        print(f"{chat['id']}: {chat['turns'][0][:60]}")
        parts.append(as_markdown(chat, run_chat(chat, settings, pause)))
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(parts), encoding="utf-8")
    print(f"Done: {len(chats)} conversations. Read the report: {REPORT}")


if __name__ == "__main__":
    main()
