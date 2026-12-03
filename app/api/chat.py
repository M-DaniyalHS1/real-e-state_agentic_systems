"""The customer chat page's web addresses: the page itself and the data behind it.

What it does: a customer opens http://localhost:8000/chat (no sign-in
needed: it is for the public), types a message, and sees the reply once a
manager has approved it.

    GET  /chat                    the chat page
    GET  /chat/api/messages       the chat so far, as JSON (the page asks every few seconds)
    POST /chat/api/messages       send a new message: {"text": "...", "name": "..."}
    POST /chat/api/new            start a fresh chat (forgets the old one in this browser)
    GET  /chat/static/<file>      the page's look (CSS) and behaviour (JavaScript)

The steps behind a message (agents, fact check, approval) are in
app/chat/service.py.

Safety points:
  * each chat is tied to a random code in a signed cookie that JavaScript
    cannot read (httponly), so a customer only ever sees their own chat;
  * POST only accepts JSON, so another website cannot send messages in a
    customer's name through a hidden form;
  * messages have a length limit and a chat has a message limit, so nobody
    can use up the AI model's free allowance.

(Route functions here use # comments rather than docstrings, because
FastAPI would show docstrings on the /docs page.)
"""
# Path finds files on disk (the chat page's HTML, CSS and JavaScript).
from pathlib import Path
# Any = any type.
from typing import Any

# FastAPI pieces: a group of routes, "give me this", web errors, the request and the response.
from fastapi import APIRouter, Depends, HTTPException, Request, Response
# Kinds of answers: a file, or a web page.
from fastapi.responses import FileResponse, HTMLResponse
# BaseModel describes the shape of incoming JSON; Field adds limits.
from pydantic import BaseModel, Field
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The settings helper (tests swap in their own settings).
from app.api.queue import settings_dep
# The chat steps.
from app.chat import service
# The settings.
from app.config import Settings
# Brand colours, the agency name, safe text, and the fill-in helper (shared with the dashboard).
from app.dashboard.frame import brand_values, fill, safe
# Gives each request a database session.
from app.db import get_session

router = APIRouter()  # main.py adds these pages to the web app

# The folder with the chat page's files.
STATIC = Path(__file__).resolve().parent.parent / "chat" / "static"
# The only files /chat/static/ will hand out, with their kind (nothing else on disk can be read).
FILES = {"chat.css": "text/css", "chat.js": "text/javascript"}
# The name of the browser cookie that remembers this customer's chat.
COOKIE = "gat_chat"
# How long the browser keeps the chat: 30 days.
COOKIE_SECONDS = 30 * 24 * 3600


# The JSON a new chat message must look like.
class ChatIn(BaseModel):
    # What the customer typed (1 to 4,000 characters; the settings can set a lower limit).
    text: str = Field(min_length=1, max_length=4000)
    # The customer's name, if they gave it (used only for the first message).
    name: str | None = Field(default=None, max_length=80)


def assistant_name(settings: Settings) -> str:
    """The name at the top of the chat: the setting, or "<agency> Assistant"."""
    return settings.chat_assistant_name.strip() or f"{settings.dashboard_agency_name} Assistant"


# The chat page itself (open to the public, no sign-in).
@router.get("/chat", response_class=HTMLResponse)
def chat_page(settings: Settings = Depends(settings_dep)) -> HTMLResponse:
    # Our HTML file, with the agency name, assistant name and brand colours filled in (all made safe).
    page = fill((STATIC / "chat.html").read_text(encoding="utf-8"),
                {**brand_values(settings), "ASSISTANT": safe(assistant_name(settings))})
    return HTMLResponse(page)


# The chat so far (empty on a first visit).
@router.get("/chat/api/messages")
def chat_messages(request: Request, session: Session = Depends(get_session),
                  settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    # Which chat: from the signed cookie (None if there is none yet).
    conversation_id = service.read_cookie(request.cookies.get(COOKIE), settings)
    return service.history(session, conversation_id)


# Send a new message. The agents run straight away; the answer appears after a manager's OK.
@router.post("/chat/api/messages")
def chat_send(body: ChatIn, request: Request, response: Response, session: Session = Depends(get_session),
              settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    # Tidy the text: remove spaces at the ends; it must not be empty.
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "type a message first")
    # Too long for the settings' limit: refuse with a clear message.
    if len(text) > settings.chat_max_message_chars:
        raise HTTPException(422, f"please keep a message under {settings.chat_max_message_chars} characters")
    # Which chat: the one in the cookie, or a brand-new one.
    conversation_id = service.read_cookie(request.cookies.get(COOKIE), settings) or service.new_conversation_id()
    # Save the message (refused if this chat already has too many).
    try:
        msg = service.save(session, settings, conversation_id, text)
    except service.ChatLimit as exc:
        raise HTTPException(429, str(exc)) from None
    # Run the agents (Lead Qualification on the first message, then the Responder).
    name = (body.name or "").strip() or None
    service.run(session, settings, msg, name=name)
    # Remember the chat in this browser (httponly: page scripts cannot read or steal it).
    response.set_cookie(COOKIE, service.make_cookie(conversation_id, settings), max_age=COOKIE_SECONDS,
                        httponly=True, samesite="lax")
    # Send back the whole chat, so the page can redraw it.
    return service.history(session, conversation_id)


# Start a fresh chat: forget the cookie (the old chat stays in the database for the team).
@router.post("/chat/api/new")
def chat_new(response: Response) -> dict[str, Any]:
    response.delete_cookie(COOKIE)
    return {"messages": [], "pending": False, "language": "english"}


# The page's CSS and JavaScript files (only the ones listed in FILES).
@router.get("/chat/static/{name}")
def chat_static(name: str) -> FileResponse:
    # Any other name: 404, so no other file on the computer can be read through here.
    if name not in FILES:
        raise HTTPException(404, "not found")
    return FileResponse(STATIC / name, media_type=FILES[name])
