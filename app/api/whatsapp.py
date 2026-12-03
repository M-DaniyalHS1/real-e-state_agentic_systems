"""The WhatsApp web address Meta talks to: /whatsapp/webhook.

What it does (only when GAT_WHATSAPP_ENABLED=true; otherwise both answer
"404 not found", as if the address did not exist):

    GET  /whatsapp/webhook   Meta's one-time set-up check. Meta sends the
                             verify token the company typed into Meta's
                             webhook settings; if it matches
                             GAT_WHATSAPP_VERIFY_TOKEN we answer with Meta's
                             "challenge" number, and Meta saves the webhook.
    POST /whatsapp/webhook   Meta delivers customers' messages here. We check
                             Meta's signature, store each message, answer
                             "OK" straight away (Meta wants a quick answer),
                             and then run the agents in the background.

The steps behind a message are in app/chat/whatsapp.py.

Safety points:
  * a delivery without Meta's correct signature (made with the app secret)
    is refused, so a stranger cannot pretend to be a customer;
  * customers' words are untrusted data for the agents, exactly like the
    chat page; nothing goes back without the Claim Checker and a manager.

(Route functions here use # comments rather than docstrings, because
FastAPI would show docstrings on the /docs page.)
"""
# json reads the message Meta sends (we read the raw bytes first, to check the signature).
import json
# logging writes a note in the server window.
import logging
# Any = any type.
from typing import Any

# FastAPI pieces: a group of routes, background jobs, "give me this", web errors, the request.
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
# A plain-text answer (Meta wants the challenge back as plain text).
from fastapi.responses import PlainTextResponse
# Session = an open conversation with the database; sessionmaker makes new ones.
from sqlalchemy.orm import Session, sessionmaker

# The settings helper (tests swap in their own settings).
from app.api.queue import settings_dep
# The WhatsApp helper (signature and token checks).
from app.adapters import whatsapp_sender
# The incoming-message steps.
from app.chat import whatsapp
# The settings.
from app.config import Settings
# Gives each request a database session.
from app.db import get_session

# Notes for the server window.
log = logging.getLogger(__name__)

router = APIRouter()  # main.py adds these addresses to the web app


def _require_on(settings: Settings) -> None:
    """Answer 404 unless WhatsApp is switched on AND fully set up."""
    # Off (the FYP default): the address simply does not exist.
    if not whatsapp_sender.enabled(settings):
        raise HTTPException(404, "not found")
    # On but half set up: say so in the server window, and refuse.
    if problem := whatsapp_sender.settings_problem(settings):
        log.error("WhatsApp webhook called but %s", problem)
        raise HTTPException(503, "WhatsApp is not fully set up on this server")


def _process(bind: Any, settings: Settings, chat_message_id: int, phone: str, name: str | None) -> None:
    """Background job: run the agents on one message, with its own database session."""
    # The web request's session is closed by now, so open a fresh one on the same database.
    with sessionmaker(bind=bind, expire_on_commit=False)() as session:
        try:
            whatsapp.run_agents(session, settings, chat_message_id, phone, name)
        except Exception:  # never let one bad message stop the server
            log.exception("WhatsApp message %s: the agents could not run", chat_message_id)


# Meta's set-up check ("is this really your server?").
@router.get("/whatsapp/webhook", response_class=PlainTextResponse)
def whatsapp_verify(request: Request, settings: Settings = Depends(settings_dep)) -> PlainTextResponse:
    _require_on(settings)
    # Meta sends hub.mode=subscribe, hub.verify_token=<the company's token> and hub.challenge=<a number>.
    q = request.query_params
    if q.get("hub.mode") != "subscribe" or not whatsapp_sender.verify_token_ok(settings, q.get("hub.verify_token")):
        # Wrong token: refuse (Meta then shows "could not be validated").
        raise HTTPException(403, "verify token does not match")
    # Right token: send the challenge back exactly, and Meta saves the webhook.
    return PlainTextResponse(q.get("hub.challenge", ""))


# Meta delivers customers' messages (and delivery receipts) here.
@router.post("/whatsapp/webhook")
async def whatsapp_receive(request: Request, background: BackgroundTasks,
                           session: Session = Depends(get_session),
                           settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    _require_on(settings)
    # Step 1: the raw message, exactly as sent (the signature is made over these exact bytes).
    body = await request.body()
    # Step 2: is it really from Meta? (signed with the app secret)
    if not whatsapp_sender.signature_ok(settings, body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(401, "bad signature")
    # Step 3: read it as JSON (anything else is thrown away).
    try:
        data = json.loads(body)
    except ValueError:
        raise HTTPException(400, "not JSON") from None
    # Step 4: store each customer message, then run the agents after we have answered Meta.
    for item in whatsapp.read_messages(settings, data if isinstance(data, dict) else {}):
        msg = whatsapp.store(session, settings, item)
        if msg is not None:
            background.add_task(_process, session.get_bind(), settings, msg.id, item.phone, item.name)
    # Step 5: tell Meta "got it" (otherwise Meta keeps sending the same message again).
    return {"ok": True}
