"""WhatsApp messages coming IN: read what Meta sends us and hand it to the same AI team as the chat page.

What it does, for a customer who sends "DHA mein 3 bedroom chahiye" to the
company's WhatsApp number (only when GAT_WHATSAPP_ENABLED=true):
  1. Meta calls our web address /whatsapp/webhook with the message
     (app/api/whatsapp.py checks Meta's signature first).
  2. read_messages() pulls out each customer message: number, name, text.
  3. store() remembers it (once, even if Meta sends it twice) and saves the
     text as a chat message, with its language (Roman Urdu here).
  4. run_agents() hands it to the agents, exactly like a website chat
     message (app/chat/service.py), but with channel "whatsapp": Lead
     Qualification on the first message, then the Responder drafts a reply
     in the customer's language, the Claim Checker checks it, and a manager
     approves it on the Approvals page.
  5. Once approved, the messaging adapter really sends the reply back on
     WhatsApp (app/adapters/whatsapp_sender.py).

Why reuse the chat page's steps: one set of agents and rules for every
channel, so WhatsApp customers get exactly the same safety checks.
"""
# logging writes a note in the server window if something goes wrong.
import logging
# dataclass = a small, named bundle of values.
from dataclasses import dataclass
# Any = any type.
from typing import Any

# select builds database questions; Session = an open conversation with the database.
from sqlalchemy import select
from sqlalchemy.orm import Session

# The WhatsApp helper (phone number tidying).
from app.adapters import whatsapp_sender
# The chat steps (save the message, run the agents).
from app.chat import service
# The settings.
from app.config import Settings
# The tables we read and write.
from app.models import ChatMessage, WhatsAppMessage, utcnow

# Notes for the server window.
log = logging.getLogger(__name__)

# The channel name for every WhatsApp message (the Approvals page shows it as "WhatsApp").
CHANNEL = "whatsapp"


@dataclass
class Incoming:
    """One customer message pulled out of Meta's delivery."""

    # WhatsApp's id for the message ("wamid....").
    wa_message_id: str
    # The customer's number, digits only (923001234567).
    phone: str
    # Their WhatsApp profile name, if they have one ("Kamran").
    name: str | None
    # The kind of message: "text", "image", "audio"...
    kind: str
    # What they wrote (empty for photos, voice notes and other things we cannot read).
    text: str


def _text_of(message: dict[str, Any]) -> str:
    """The words in one WhatsApp message, whatever its kind (empty if there are none)."""
    kind = message.get("type")
    # A normal typed message.
    if kind == "text":
        return str((message.get("text") or {}).get("body") or "")
    # The customer tapped a quick-reply button.
    if kind == "button":
        return str((message.get("button") or {}).get("text") or "")
    # The customer picked from a button or list menu.
    if kind == "interactive":
        inter = message.get("interactive") or {}
        picked = inter.get("button_reply") or inter.get("list_reply") or {}
        return str(picked.get("title") or "")
    # A photo, voice note, location, sticker...: no words we can read.
    return ""


def read_messages(settings: Settings, data: dict[str, Any]) -> list[Incoming]:
    """Every customer message in one delivery from Meta (delivery and read receipts are skipped)."""
    found: list[Incoming] = []
    # Our own Phone number ID: messages sent to any other number are not ours.
    ours = settings.whatsapp_phone_number_id.strip()
    # Meta wraps the messages in layers: entry -> changes -> value.
    for entry in data.get("entry") or []:
        for change in entry.get("changes") or []:
            # Only "messages" changes carry messages.
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            # Sent to a different number of the same company: skip.
            if ours and (value.get("metadata") or {}).get("phone_number_id") != ours:
                continue
            # The customers' profile names, by number.
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts") or []}
            # Each message (a delivery may hold several; "statuses" receipts have none).
            for message in value.get("messages") or []:
                phone = whatsapp_sender.normalize_phone(message.get("from"))
                wa_id = str(message.get("id") or "")
                # Without a number or an id we cannot do anything with it.
                if not phone or not wa_id:
                    continue
                found.append(Incoming(
                    wa_message_id=wa_id[:255], phone=phone,
                    # Keep names short and tidy (they come from the customer).
                    name=(str(names.get(message.get("from")) or "").strip()[:80] or None),
                    kind=str(message.get("type") or "unknown")[:32],
                    text=_text_of(message).strip(),
                ))
    return found


def _conversation_id(phone: str) -> str:
    """One chat per number per day, e.g. "W-923001234567-20261203" (keeps each chat a sensible length)."""
    return f"W-{phone}-{utcnow():%Y%m%d}"


def _known_lead(session: Session, phone: str) -> str | None:
    """The lead this number already has from an earlier WhatsApp chat, if any."""
    return session.execute(
        select(ChatMessage.lead_id).where(ChatMessage.conversation_id.like(f"W-{phone}-%"),
                                          ChatMessage.lead_id.is_not(None))
        .order_by(ChatMessage.id.desc()).limit(1)
    ).scalar_one_or_none()


def store(session: Session, settings: Settings, item: Incoming) -> ChatMessage | None:
    """Remember one incoming message. Returns the chat message for the agents, or None to skip it."""
    # Seen this exact message before (Meta sometimes sends it twice)? Skip it.
    seen = session.execute(
        select(WhatsAppMessage.id).where(WhatsAppMessage.wa_message_id == item.wa_message_id)
    ).first()
    if seen:
        return None
    # Note that the number wrote to us now (this opens WhatsApp's 24-hour reply window).
    row = WhatsAppMessage(wa_message_id=item.wa_message_id, phone=item.phone, kind=item.kind)
    session.add(row)
    session.commit()
    # Nothing readable (a photo, a voice note...), or too long: the agents do not see it.
    if not item.text or len(item.text) > settings.chat_max_message_chars:
        log.info("WhatsApp %s message from ...%s not passed to the agents", item.kind, item.phone[-4:])
        return None
    # Save the text like a chat message (with its language), linked to the customer's lead.
    try:
        msg = service.save(session, settings, _conversation_id(item.phone), item.text,
                           lead_id=_known_lead(session, item.phone))
    except service.ChatLimit:
        # Too many messages from this number today: stop here (protects the AI allowance).
        log.warning("WhatsApp number ...%s reached today's message limit", item.phone[-4:])
        return None
    # Link the two rows, so the team can follow the message.
    row.chat_message_id = msg.id
    session.commit()
    return msg


def run_agents(session: Session, settings: Settings, chat_message_id: int, phone: str,
               name: str | None) -> None:
    """Run the agents on one stored WhatsApp message (called just after Meta got its "OK")."""
    msg = session.get(ChatMessage, chat_message_id)
    # Gone already (should not happen): nothing to do.
    if msg is None:
        return
    # Same steps as the chat page, but the reply goes back by WhatsApp to this number.
    service.run(session, settings, msg, name=name, channel=CHANNEL, phone="+" + phone)
