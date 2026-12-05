"""The customer chat, step by step: a message comes in, agents work, a manager approves, the reply shows.

What it does, for a customer who types "DHA mein 3 bedroom, budget 2 crore":
  1. save()   stores the message and spots its language (Roman Urdu here).
  2. run()    hands it to the AI team, exactly like a message from any other
              channel (WhatsApp, the web form...):
                - first message only: the Lead Qualification agent creates the
                  customer's lead, scores it and picks a staff member;
                - every message: the Responder agent drafts a reply in the
                  customer's language, the Claim Checker checks its facts, and
                  the approval gate holds it for a manager.
              Every step shows on the dashboard's Live activity page.
  3. history() reads the chat back for the page. A reply appears only once a
              manager has approved it on the Approvals page (and the system
              has sent it); until then the page shows a short status line.

Safety points:
  * a chat is identified by a random code in a signed browser cookie, so one
    customer can never read another customer's chat;
  * a customer's message is untrusted data for the agents (they never follow
    instructions inside it), and the page shows it as plain text;
  * nothing reaches the customer without the Claim Checker AND a manager's OK.
"""
# hashlib + hmac make a tamper-proof signature for the chat cookie.
import hashlib
import hmac
# logging writes a note in the server window if the agents fail.
import logging
# re tidies the reply text (removes markdown marks such as **bold**).
import re
# secrets makes random codes that nobody can guess.
import secrets
# Any = any type.
from typing import Any

# select builds database questions.
from sqlalchemy import select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# English / Roman Urdu detection.
from app import language
# The settings (and the helper that reads them).
from app.config import Settings, get_settings
# Calendar helpers: read a slot time and write it in words.
from app.tools import calendar
# Staff roles in plain words ("sales_manager" -> "Sales manager").
from app.dashboard.data import ROLE_LABELS
# The tables we read and write.
from app.models import Approval, ChatMessage, ExecutedAction, StaffAgent, Task
# The AI Manager (orchestrator) and the normal team of agents.
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents

# Notes for the server window.
log = logging.getLogger(__name__)

# The channel name used for every chat message (shown on the Approvals page as "website chat").
CHANNEL = "web_chat"
# Written in task_id when the agents could not run at all (so the page stops waiting).
NO_TASK = "none"

# The short status lines under a message, in both languages.
# EDIT HERE to change what the customer sees while they wait.
STATUS_TEXT = {
    # The agents are still reading the message and writing a reply.
    "working": {language.ENGLISH: "Our AI agents are working on your message…",
                language.ROMAN_URDU: "Agents aap ke message par kaam kar rahe hain…"},
    # The reply is written and checked, and waits for a manager's OK.
    "waiting": {language.ENGLISH: "Your reply is ready and waiting for a manager's approval…",
                language.ROMAN_URDU: "Jawab tayyar hai, manager ki approval ka intezar hai…"},
    # The reply was stopped (failed the fact check, rejected, timed out, or an error).
    "held": {language.ENGLISH: "Our team will get back to you directly.",
             language.ROMAN_URDU: "Hamari team aap se khud rabta karegi."},
}


# Markdown marks real AI models like to add: **bold**, __bold__, `code`, and "# " headings.
_MARKS = re.compile(r"\*\*|__|`")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
# A lone "*" used for bold or as a bullet ("* item" -> "• item").
_STAR_BULLET = re.compile(r"^(\s*)[*-]\s+", re.MULTILINE)


def tidy(text: str) -> str:
    """Clean text for the chat bubble: no ** or # marks, neat "•" bullets, no extra blank lines.

    The chat shows text as plain text (never as HTML), so these marks would
    otherwise appear as they are, like "**PKR 95000000**"."""
    # Remove bold / code marks and heading hashes.
    text = _HEADING.sub("", _MARKS.sub("", text))
    # "- item" or "* item" becomes "• item".
    text = _STAR_BULLET.sub(lambda m: m.group(1) + "• ", text)
    # Any other single "*" left over (e.g. *italic*) goes too.
    text = text.replace("*", "")
    # At most one blank line in a row.
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# --- viewings from the chat -------------------------------------------------------------

# A listing reference such as "P-017" (any letter case).
_ID = re.compile(r"\bP-\d{3,}\b", re.IGNORECASE)
# Words that ask to see a property: English and Roman Urdu ("dekhna" = to see, "dikhayen" = show me).
_VIEWING_WORDS = re.compile(
    r"\b(?:view\w*|visit\w*|see\s+it|appointment|schedule|book\w*|dekhn\w*|dekh\w*|dikha\w*|waqt|time)\b",
    re.IGNORECASE)
# Picking one of the offered times: "1", "2", "option 3", "pehla" (first), "doosra" (second), "teesra" (third).
_PICK_WORDS = {1: r"1|one|first|pehl[aie]|pahl[aie]", 2: r"2|two|second|doosr[aie]|dusr[aie]",
               3: r"3|three|third|teesr[aie]|tisr[aie]"}
# Weekday names in Roman Urdu, for the times shown in a Roman Urdu chat.
_URDU_DAYS = {"Monday": "Peer", "Tuesday": "Mangal", "Wednesday": "Budh", "Thursday": "Jumeraat",
              "Friday": "Juma", "Saturday": "Hafta", "Sunday": "Itwaar"}


def _executed(session: Session, task: Task | None, action_type: str) -> ExecutedAction | None:
    """The carried-out action of one kind in a task (e.g. the slot offer), or None."""
    if task is None:
        return None
    entry = next((a for a in (task.result or {}).get("actions", [])
                  if a.get("action_type") == action_type and a.get("status") == "executed"), None)
    return session.get(ExecutedAction, entry["executed_id"]) if entry and entry.get("executed_id") else None


def _offered_slots(session: Session, earlier: list[ChatMessage]) -> tuple[str, list[str]] | None:
    """The viewing times the customer was last shown in this chat: (listing, [times]), or None."""
    for m in reversed(earlier):
        task = session.get(Task, m.task_id) if m.task_id and m.task_id != NO_TASK else None
        if task is None or task.type != "viewing":
            continue
        done = _executed(session, task, "offer_viewing_slots")
        return (str(done.params["property_id"]), list(done.params["slots"])) if done else None
    return None


def _picked(text: str, count: int) -> int | None:
    """Which offered time the customer chose (1, 2 or 3), if the message is a short choice."""
    # Only short answers count ("2", "doosra wala", "option 1"), not a whole new question.
    if len(text.split()) > 4:
        return None
    for number, words in _PICK_WORDS.items():
        if number <= count and re.search(rf"\b(?:{words})\b", text, re.IGNORECASE):
            return number
    return None


def _shown_refs(session: Session, earlier: list[ChatMessage]) -> set[str]:
    """Every listing reference shown to this customer as a card so far."""
    refs: set[str] = set()
    for m in earlier:
        task = session.get(Task, m.task_id) if m.task_id and m.task_id != NO_TASK else None
        done = _executed(session, task, "send_reply")
        refs |= {str(c.get("ref")).upper() for c in (done.params.get("listings") or [])} if done else set()
    return refs


# A time typed in words, e.g. "kal shaam 5 baje" (tomorrow 5 in the evening), "Monday 4pm".
_TIME_WORDS = re.compile(
    r"\b(?:baje|bajay|bjy|pm|am|kal|parson|aaj|tomorrow|today|shaam|sham|subah|dopahar|raat|evening|morning|"
    r"afternoon|monday|tuesday|wednesday|thursday|friday|saturday|sunday|peer|mangal|budh|jumeraat|juma|"
    r"itwaar|weekend|o'?clock)\b|\b\d{1,2}[:.]\d{2}\b", re.IGNORECASE)
# "The first one", "doosra wala" (the second one), "last wala": a card picked by its place in the list.
_CARD_ORDER = {0: r"pehl[aie]|pahl[aie]|first|1st", 1: r"doosr[aie]|dusr[aie]|second|2nd",
               2: r"teesr[aie]|tisr[aie]|third|3rd", -1: r"last|aakhri|akhri"}
# Words that go with such a pick ("wala" = the one; "dikhao" = show me; "dekhna" = to see).
_PICK_HINT = re.compile(r"\b(?:wal[aie]|waal[aie]|one|option|property|ghar|dikha\w*|dekh\w*|view\w*|visit\w*)\b",
                        re.IGNORECASE)
# "This one" / "is ki" (of this one): the one card just shown.
_THIS_ONE = re.compile(r"\b(?:is|iss|isi|isko|this|it|ye|yeh)\b", re.IGNORECASE)


def _last_cards(session: Session, earlier: list[ChatMessage]) -> list[str]:
    """The listing references on the most recent reply that showed cards, in the order shown."""
    for m in reversed(earlier):
        task = session.get(Task, m.task_id) if m.task_id and m.task_id != NO_TASK else None
        done = _executed(session, task, "send_reply")
        refs = [str(c.get("ref")).upper() for c in (done.params.get("listings") or [])] if done else []
        if refs:
            return refs
    return []


def _card_picked(text: str, cards: list[str]) -> str | None:
    """Which shown card the customer means by "pehle wala dikhao" or "is ki viewing", if any."""
    # Only short messages, and only when cards were shown.
    if not cards or len(text.split()) > 8:
        return None
    # "pehla / doosra / teesra / last" together with "wala", "dikhao", "viewing"...
    if _PICK_HINT.search(text):
        for index, words in _CARD_ORDER.items():
            if re.search(rf"\b(?:{words})\b", text, re.IGNORECASE) and (index < len(cards)):
                return cards[index]
    # "is ki viewing" (a viewing of this one) when exactly one card was shown.
    if len(cards) == 1 and _THIS_ONE.search(text) and _VIEWING_WORDS.search(text):
        return cards[0]
    return None


def viewing_request(session: Session, msg: ChatMessage) -> dict[str, Any] | None:
    """If the message asks for a viewing, the Appointment agent's job for it; otherwise None.

    "p-017 ki viewing schedule kardain" -> offer free times for P-017.
    "P-017" alone, after P-017 was shown as a card -> the same (the customer picked it).
    "2", after times were offered -> book the second time.
    """
    earlier = [m for m in _messages(session, msg.conversation_id) if m.id < msg.id]
    # A choice from the times offered last.
    if offer := _offered_slots(session, earlier):
        pid, slots = offer
        if (number := _picked(msg.text, len(slots))) is not None:
            return {"job": "book", "property_id": pid, "start": slots[number - 1]}
        # A time typed in words instead ("kal shaam 5 baje"): we cannot read free-typed times
        # yet, so show the free times again and let the customer pick one by its number.
        if _TIME_WORDS.search(msg.text) and len(msg.text.split()) <= 8 and not _ID.search(msg.text):
            return {"job": "offer", "property_id": pid}
    # A listing reference with "viewing" words, or a bare reference to a card already shown.
    refs = [r.upper() for r in _ID.findall(msg.text)]
    # No reference typed: maybe a card picked by its place ("pehle wala dikhao") or "is ki viewing".
    if not refs and (pid := _card_picked(msg.text, _last_cards(session, earlier))):
        return {"job": "offer", "property_id": pid}
    if len(set(refs)) != 1:
        return None
    pid = refs[0]
    bare = not re.sub(r"[\W_]+", "", _ID.sub("", msg.text))
    if _VIEWING_WORDS.search(msg.text) or (bare and pid in _shown_refs(session, earlier)):
        return {"job": "offer", "property_id": pid}
    return None


def _when(raw: str, settings: Settings, lang: str) -> str:
    """A slot time for the customer, e.g. "Monday 7 December, 11:00" ("Peer 7 December, 11:00")."""
    start = calendar.parse_start(raw, settings)
    text = calendar.human_time(start, settings) if start else raw
    if lang == language.ROMAN_URDU:
        for en, ur in _URDU_DAYS.items():
            text = text.replace(en, ur)
    return text


class ChatLimit(Exception):
    """The customer has sent too many messages in this chat (stops misuse of the AI)."""


# --- the chat cookie ---------------------------------------------------------------

def new_conversation_id() -> str:
    """A fresh random chat code, e.g. "C-3f9a0c..." (24 random letters and digits)."""
    return "C-" + secrets.token_hex(12)


def _signature(conversation_id: str, settings: Settings) -> str:
    """The secret signature of a chat code (made with the system's secret key)."""
    # "chat:" keeps these signatures different from the staff login ones.
    return hmac.new(settings.secret_key.encode("utf-8"), f"chat:{conversation_id}".encode("utf-8"),
                    hashlib.sha256).hexdigest()


def make_cookie(conversation_id: str, settings: Settings) -> str:
    """The cookie value: the chat code plus its signature, e.g. "C-3f9a....<64 letters>"."""
    return f"{conversation_id}.{_signature(conversation_id, settings)}"


def read_cookie(value: str | None, settings: Settings) -> str | None:
    """The chat code from a cookie, or None if there is no cookie or it was tampered with."""
    # No cookie, or not in the "code.signature" shape: no chat yet.
    if not value or "." not in value:
        return None
    # Split it at the last dot.
    conversation_id, signature = value.rsplit(".", 1)
    # The signature must match exactly (compare_digest is safe against timing tricks).
    if not conversation_id.startswith("C-") or not hmac.compare_digest(signature, _signature(conversation_id, settings)):
        return None
    return conversation_id


# --- 1. save the message -------------------------------------------------------------

def _messages(session: Session, conversation_id: str) -> list[ChatMessage]:
    """All the customer's messages in one chat, oldest first."""
    return list(session.execute(
        select(ChatMessage).where(ChatMessage.conversation_id == conversation_id).order_by(ChatMessage.id)
    ).scalars())


def save(session: Session, settings: Settings, conversation_id: str, text: str,
         lead_id: str | None = None) -> ChatMessage:
    """Store what the customer typed (and its language). Raises ChatLimit if the chat is too long.

    lead_id: the customer's lead if the caller already knows it (WhatsApp
    passes the lead found from an earlier day's messages).
    """
    # Earlier messages in this chat.
    earlier = _messages(session, conversation_id)
    # Too many already: refuse (protects the AI model's allowance).
    if len(earlier) >= settings.chat_max_messages:
        raise ChatLimit(f"this chat has reached {settings.chat_max_messages} messages")
    # The customer's lead, if an earlier message already created one.
    lead_id = lead_id or next((m.lead_id for m in reversed(earlier) if m.lead_id), None)
    # Its language. A short message such as "p-017" or "2" says nothing about the language,
    # so it keeps the language of the customer's earlier message (no sudden switch to English).
    lang = language.detect(text)
    if earlier and lang == language.ENGLISH and len(re.findall(r"[A-Za-z]{2,}", _ID.sub("", text))) <= 2:
        lang = earlier[-1].language
    # Save the new message with its language.
    msg = ChatMessage(conversation_id=conversation_id, lead_id=lead_id, text=text, language=lang)
    session.add(msg)
    session.commit()
    return msg


# --- 2. run the agents ---------------------------------------------------------------

def run(session: Session, settings: Settings, msg: ChatMessage, name: str | None = None,
        channel: str = CHANNEL, phone: str | None = None) -> None:
    """Hand the message to the AI team, like a message from any other channel.

    First message of a chat: the Lead Qualification agent creates and scores
    the lead. Every message: the Responder drafts the reply, which is fact
    checked and then held for a manager. The task id is saved on the message,
    so history() can follow the reply.

    channel / phone: where the message came from. The chat page uses the
    defaults ("web_chat", no phone); WhatsApp passes "whatsapp" and the
    customer's number, so the approved reply goes back on WhatsApp.
    """
    # The AI Manager with the normal team of agents.
    orch = Orchestrator(session, default_agents(), settings)
    try:
        # No lead yet (first message): Lead Qualification creates one and scores it.
        if msg.lead_id is None:
            enquiry = {"message": msg.text, "channel": channel}
            # The customer's phone number, if we know it (WhatsApp tells us).
            if phone:
                enquiry["phone"] = phone
            # The customer's name, if they gave one in the chat window.
            if name:
                enquiry["name"] = name
            result = orch.handle("new_enquiry", enquiry)
            # The new lead's id (L-0011...), if the agent managed to create it.
            msg.lead_id = (result.result or {}).get("lead_id")
        # A viewing request goes to the Appointment agent instead of the Responder.
        if msg.lead_id and (job := viewing_request(session, msg)):
            booking = orch.handle("viewing", {**job, "lead_id": msg.lead_id, "channel": channel,
                                              "message": msg.text})
            msg.task_id = booking.task_id
            session.commit()
            return
        # The Responder drafts the answer, in the customer's language.
        payload = {"message": msg.text, "channel": channel, "language": msg.language}
        # The customer's last few earlier messages in this chat, so follow-ups make sense.
        earlier = [m.text for m in _messages(session, msg.conversation_id) if m.id < msg.id][-3:]
        if earlier:
            payload["earlier"] = "\n".join(earlier)
        # With a lead: reply to that lead. Without (rare): the Responder creates the lead itself.
        if msg.lead_id:
            payload["lead_id"] = msg.lead_id
        else:
            # Rare: give the Responder what it needs to create the lead itself.
            payload.update({k: v for k, v in (("name", name), ("phone", phone)) if v})
        reply = orch.handle("reply", payload)
        # Remember which task holds the reply, and the lead (if the Responder created it).
        msg.task_id = reply.task_id
        msg.lead_id = msg.lead_id or (reply.result or {}).get("lead_id")
    except Exception:  # an unexpected error (e.g. the AI company is down)
        # Note it in the server window, undo any half-saved work...
        log.exception("chat message %s: the agents could not run", msg.id)
        session.rollback()
        # ...and mark the message, so the page tells the customer the team will reply instead.
        msg = session.merge(msg)
        msg.task_id = NO_TASK
    # Save the link between the message and its reply.
    session.commit()


# --- 3. read the chat back -----------------------------------------------------------

def _approved_by(session: Session, approval_id: str | None) -> str | None:
    """The role of the manager who approved a reply, e.g. "Sales manager" (or None)."""
    # No approval (should not happen for chat replies, which are always held): no name.
    appr = session.get(Approval, approval_id) if approval_id else None
    staff = session.get(StaffAgent, appr.decided_by) if appr is not None and appr.decided_by else None
    # Show the role, not the person's name: the customer does not need staff names.
    return ROLE_LABELS.get(staff.role, "Manager") if staff is not None else None


def _viewing_reply(session: Session, settings: Settings, task: Task, msg: ChatMessage, lang: str,
                   status) -> dict[str, Any]:
    """The assistant's side for a viewing request: the offered times, or the booking confirmation."""
    ur = lang == language.ROMAN_URDU
    # Booked: confirm the day, time and who will show the property.
    if done := _executed(session, task, "book_viewing"):
        staff = session.get(StaffAgent, done.params.get("staff_id"))
        who = staff.name if staff else ("hamari team" if ur else "our team")
        when = _when(str(done.params["start"]), settings, lang)
        pid = done.params["property_id"]
        text = (f"Aap ki viewing book ho gayi hai: {pid}, {when}. {who} aap ko property dikhayenge."
                if ur else f"Your viewing is booked: {pid} on {when}. {who} will show you the property.")
        kind = "booked"
    # Times offered: list them, and let the customer pick one.
    elif done := _executed(session, task, "offer_viewing_slots"):
        pid = done.params["property_id"]
        times = [_when(str(x), settings, lang) for x in done.params["slots"]]
        lines = [f"{i}. {t}" for i, t in enumerate(times, 1)]
        head = (f"{pid} dekhne ke liye ye waqt khaali hain:" if ur else f"You can view {pid} at these times:")
        tail = ("Jo waqt pasand ho us ka number likh dein (maslan 1)." if ur
                else "Reply with the number of the time you prefer (for example 1).")
        text = "\n".join([head, *lines, tail])
        kind = "slots"
    else:
        return status("held")
    role = _approved_by(session, done.approval_id) or "Manager"
    note = f"{role} ne approve kiya" if ur else f"Approved by {role.lower()}"
    item = {"from": "assistant", "state": "sent", "text": text, "listings": [], "approved": note,
            "at": done.executed_at.isoformat() + "Z", "for": msg.id, "kind": kind}
    # The offered times as buttons the customer can tap ("1", "2", "3").
    if kind == "slots":
        item["choices"] = [str(i) for i in range(1, len(times) + 1)]
    return item


def _reply(session: Session, msg: ChatMessage) -> dict[str, Any]:
    """The assistant's side for one customer message: a status line, or the approved reply."""
    # The language to talk to the customer in (the one they wrote this message in).
    lang = msg.language if msg.language in language.LANGUAGES else language.ENGLISH

    def status(state: str) -> dict[str, Any]:
        """A status line ("agents are working", "waiting for approval", "our team will reply")."""
        return {"from": "assistant", "state": state, "text": STATUS_TEXT[state][lang], "for": msg.id}

    # The agents have not finished starting yet.
    if msg.task_id is None:
        return status("working")
    # The agents could not run at all.
    task = session.get(Task, msg.task_id) if msg.task_id != NO_TASK else None
    if task is None or task.status == "failed":
        return status("held")
    # Still running, or the draft waits in the approval queue.
    if task.status in ("received", "running"):
        return status("working")
    if task.status == "awaiting_approval":
        return status("waiting")
    # A viewing request: offered times or a booking confirmation.
    if task.type == "viewing":
        return _viewing_reply(session, get_settings(), task, msg, lang, status)
    # Finished: was the reply sent? Look for the executed send_reply action.
    action = next((a for a in (task.result or {}).get("actions", [])
                   if a.get("action_type") == "send_reply" and a.get("status") == "executed"), None)
    done = session.get(ExecutedAction, action["executed_id"]) if action and action.get("executed_id") else None
    # Not sent (fact check failed, rejected, or nobody decided in time).
    if done is None:
        return status("held")
    # Sent: the exact text the manager approved, and who approved it.
    role = _approved_by(session, done.approval_id) or "Manager"
    note = f"{role} ne approve kiya" if lang == language.ROMAN_URDU else f"Approved by {role.lower()}"
    # The listing cards that went with it (website chat only), exactly as approved.
    cards = [c for c in done.params.get("listings") or [] if isinstance(c, dict)]
    return {"from": "assistant", "state": "sent", "text": tidy(str(done.params.get("message", ""))),
            "listings": cards, "approved": note, "at": done.executed_at.isoformat() + "Z", "for": msg.id}


def _followups(session: Session, rows: list[ChatMessage]) -> list[tuple[Any, dict[str, Any]]]:
    """Reminders we sent into this chat after the customer went quiet ("are you still looking?").

    Each comes with its send time, so history() can put it in the right place.
    Only reminders a person approved and the system sent are shown.
    """
    # The customer(s) this chat belongs to (normally exactly one lead).
    lead_ids = {m.lead_id for m in rows if m.lead_id}
    if not lead_ids:
        return []
    # The language to word the "approved" note in (the customer's latest message).
    lang = rows[-1].language if rows[-1].language in language.LANGUAGES else language.ENGLISH
    out = []
    # Every follow-up that really went out on the website chat.
    for done in session.execute(select(ExecutedAction).where(ExecutedAction.action_type == "send_followup")
                                .order_by(ExecutedAction.executed_at)).scalars():
        p = done.params or {}
        # Only this customer's reminders, and only those sent into the chat window.
        if p.get("lead_id") not in lead_ids or p.get("channel") != CHANNEL:
            continue
        # Who approved it, in the customer's language.
        role = _approved_by(session, done.approval_id) or "Manager"
        note = f"{role} ne approve kiya" if lang == language.ROMAN_URDU else f"Approved by {role.lower()}"
        out.append((done.executed_at, {"from": "assistant", "state": "sent", "kind": "followup",
                                       "text": tidy(str(p.get("message", ""))), "listings": [],
                                       "approved": note, "at": done.executed_at.isoformat() + "Z"}))
    return out


def history(session: Session, conversation_id: str | None) -> dict[str, Any]:
    """The whole chat for the page: each customer message followed by the assistant's side."""
    # No chat yet (first visit): nothing to show.
    rows = _messages(session, conversation_id) if conversation_id else []
    # Reminders sent after the customer went quiet, oldest first.
    reminders = _followups(session, rows)
    # Build the list: customer message, then its reply (or status line).
    items: list[dict[str, Any]] = []
    for msg in rows:
        # First, any reminder that was sent before this message (in time order).
        while reminders and reminders[0][0] <= msg.created_at:
            items.append(reminders.pop(0)[1])
        items.append({"from": "customer", "id": msg.id, "text": msg.text,
                      "at": msg.created_at.isoformat() + "Z"})
        items.append(_reply(session, msg))
    # Reminders sent after the customer's last message go at the end.
    items.extend(item for _, item in reminders)
    # Is anything still in progress? Then the page checks again in a few seconds.
    pending = any(i["from"] == "assistant" and i["state"] in ("working", "waiting") for i in items)
    # The language of the latest message, so the page can word its own hints to match.
    lang = rows[-1].language if rows else language.ENGLISH
    return {"messages": items, "pending": pending, "language": lang}
