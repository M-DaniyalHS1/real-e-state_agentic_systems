"""The approval queue: the web page where staff say yes or no to the AI's actions.

What it does: a sales manager signs in at http://localhost:8000/queue and
sees every action waiting for their role, for example "send_reply to lead
L-0001: Assalam o Alaikum Kamran, P-003 is available at ...". Each card
shows what will be sent, why it was held, and whether the facts passed the
Claim Checker. They click Approve or Reject. The page uses the same design
as the dashboard (side menu, light and dark themes); its look lives in
app/dashboard/approvals_view.py. The same things can be done through a
JSON API (for apps rather than people).

Safety points:
  * people only see actions their role is allowed to decide;
  * each form carries the action's fingerprint, so the decision applies
    only to the exact text that was on screen;
  * a CSRF code stops other websites from clicking Approve on someone's behalf.

(Route functions here use # comments rather than docstrings, because
FastAPI would show docstrings on the /docs page.)

Approval queue: a simple web page with role login, plus a JSON API.

    GET  /queue                     the queue for the signed-in role
    GET  /queue/login, POST         sign in (staff member + password)
    POST /queue/logout
    POST /queue/{approval_id}       approve or reject (form)

    POST /auth/login                JSON {staff_id, password} -> {token}
    GET  /approvals                 JSON queue for the token's role
    GET  /approvals/{approval_id}
    POST /approvals/{approval_id}/decision   JSON {approve, action_hash, note}

A staff member only sees, and may only decide, approvals that list their
role. Each form carries the action hash it displayed, so a decision applies
only to the exact action shown. Cookie sessions also need a CSRF token.
"""
# hmac.compare_digest compares two secret codes safely.
import hmac
# Any = any type.
from typing import Any
# parse_qs reads a submitted form; quote makes text safe inside a web address.
from urllib.parse import parse_qs, quote

# FastAPI pieces: a group of routes, "give me this" (Depends), web errors, the incoming request.
from fastapi import APIRouter, Depends, HTTPException, Request
# Kinds of answers: a web page, or "go to another page".
from fastapi.responses import HTMLResponse, RedirectResponse
# BaseModel describes the shape of a JSON body.
from pydantic import BaseModel
# select builds database questions.
from sqlalchemy import select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# Passwords, login passes (tokens) and CSRF codes.
from app.approval import auth
# The error raised when a decision is refused.
from app.approval.gate import GateRefusal
# decide() records a yes/no and, on yes, carries out the action.
from app.approval.service import decide
# The settings.
from app.config import Settings, get_settings
# How the Approvals and sign-in pages look (cards, table, sign-in form).
from app.dashboard import approvals_view as view
# Plain-English action names, e.g. "send_reply" -> "reply to the customer".
from app.dashboard.data import action_name
# The shared dashboard frame (side menu, top bar, light/dark switch).
from app.dashboard.frame import render_frame
# Gives each request a database session.
from app.db import get_session
# The tables used here, and the clock.
from app.models import Approval, StaffAgent, StaffLogin, Task, utcnow

router = APIRouter()  # main.py adds these pages to the web app
COOKIE = "gat_session"  # name of the browser cookie that holds the login pass
# Friendly role names for the page.
ROLE_LABELS = {"admin": "Admin", "sales_manager": "Sales manager",
               "property_agent": "Property agent", "accountant": "Accountant"}
# Which web error code to send back for each kind of refused decision (anything else: 409).
REFUSAL_STATUS = {"wrong_role": 403, "not_found": 404, "unknown_approver": 403}


# Gives each route the settings (tests swap this for their own settings).
def settings_dep() -> Settings:
    return get_settings()


# --- who is signed in ----------------------------------------------------------

def _staff_from(token: str | None, session: Session, settings: Settings) -> StaffAgent | None:
    """The signed-in staff member for a login pass, or None if the pass is bad, expired or disabled."""
    # Check the login pass and read who it belongs to.
    staff_id = auth.read_token(token, settings)
    if staff_id is None:
        return None
    # Their login must exist and be switched on.
    login = session.get(StaffLogin, staff_id)
    if login is None or not login.active:
        return None
    return session.get(StaffAgent, staff_id)


# For the JSON API: read the "Authorization: Bearer <token>" header and find who is signed in.
def api_staff(request: Request, session: Session = Depends(get_session),
              settings: Settings = Depends(settings_dep)) -> StaffAgent:
    # Take the token out of "Bearer <token>".
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else None
    # Not signed in: answer 401.
    staff = _staff_from(token, session, settings)
    if staff is None:
        raise HTTPException(401, "sign in first: POST /auth/login")
    return staff


def queue_for(session: Session, role: str) -> list[Approval]:
    """Pending approvals this role may decide, soonest deadline first."""
    # Every pending approval, soonest deadline first...
    rows = session.execute(select(Approval).where(Approval.status == "pending")
                           .order_by(Approval.expires_at)).scalars()
    # ...keeping only those this role may decide and that have not expired.
    now = utcnow()
    return [a for a in rows if role in a.required_roles and a.expires_at > now]


def recent_for(session: Session, role: str, limit: int = 15) -> list[Approval]:
    """Recently decided or expired approvals for this role, newest first."""
    # The last 200 finished approvals, then this role's newest few.
    rows = session.execute(select(Approval).where(Approval.status != "pending")
                           .order_by(Approval.created_at.desc()).limit(200)).scalars()
    return [a for a in rows if role in a.required_roles][:limit]


def _approval_json(a: Approval) -> dict[str, Any]:
    """One approval as plain JSON data."""
    return {"id": a.id, "task_id": a.task_id, "agent": a.agent, "action_type": a.action_type,
            "params": a.params, "untrusted": a.untrusted, "action_hash": a.action_hash, "rule": a.rule,
            "reason": a.reason, "required_roles": a.required_roles, "status": a.status,
            "created_at": a.created_at.isoformat(), "expires_at": a.expires_at.isoformat(),
            "decided_by": a.decided_by, "decided_role": a.decided_role,
            "decided_at": a.decided_at.isoformat() if a.decided_at else None,
            "use_by": a.use_by.isoformat() if a.use_by else None,
            "consumed_at": a.consumed_at.isoformat() if a.consumed_at else None}


# --- JSON API ----------------------------------------------------------------------

# JSON body for logging in through the API.
class LoginIn(BaseModel):
    staff_id: str
    password: str


# JSON body for a decision: approve or not, the fingerprint you saw, and an optional note.
class DecisionIn(BaseModel):
    approve: bool
    action_hash: str
    note: str | None = None


# API login: returns a token to send as "Authorization: Bearer <token>".
@router.post("/auth/login")
def api_login(body: LoginIn, session: Session = Depends(get_session),
              settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    # Check the password.
    staff = auth.authenticate(session, body.staff_id, body.password)
    if staff is None:
        raise HTTPException(401, "wrong staff id or password")
    return {"token": auth.make_token(staff.id, settings), "staff_id": staff.id, "role": staff.role}


# API: the list of approvals waiting for your role.
@router.get("/approvals")
def api_queue(staff: StaffAgent = Depends(api_staff), session: Session = Depends(get_session)) -> dict[str, Any]:
    return {"role": staff.role, "pending": [_approval_json(a) for a in queue_for(session, staff.role)]}


# API: one approval (only if your role may decide it).
@router.get("/approvals/{approval_id}")
def api_get(approval_id: str, staff: StaffAgent = Depends(api_staff),
            session: Session = Depends(get_session)) -> dict[str, Any]:
    # Missing, or not for your role: answer 404 (so others' approvals stay hidden).
    a = session.get(Approval, approval_id)
    if a is None or staff.role not in a.required_roles:
        raise HTTPException(404, "approval not found")
    return _approval_json(a)


# API: approve or reject. If approved, the task carries on and the action is carried out.
@router.post("/approvals/{approval_id}/decision")
def api_decide(approval_id: str, body: DecisionIn, staff: StaffAgent = Depends(api_staff),
               session: Session = Depends(get_session), settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    # Record the decision. A refusal (wrong role, wrong fingerprint, expired...) becomes a web error.
    try:
        appr, result = decide(session, settings, approval_id, staff.id, body.approve, body.action_hash, body.note)
    except GateRefusal as r:
        raise HTTPException(REFUSAL_STATUS.get(r.code, 409), {"code": r.code, "reason": r.reason})
    return {"approval": _approval_json(appr),
            "task": {"id": result.task_id, "status": result.status, "actions": result.actions} if result else None}


# --- web page ----------------------------------------------------------------------

def _form(raw: bytes) -> dict[str, str]:
    """Read the fields of a submitted web form."""
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True).items()}


# Pages that may be opened straight after signing in. Anything else goes to the queue,
# so a link from another website cannot send people somewhere unexpected.
NEXT_PAGES = ("/queue", "/dashboard", "/dashboard/live", "/dashboard/leads", "/dashboard/followups",
              "/dashboard/report")


def _safe_next(next_page: str | None) -> str:
    """Where to go after signing in: one of NEXT_PAGES, otherwise the queue."""
    return next_page if next_page in NEXT_PAGES else "/queue"


# The sign-in page: pick a staff member and type the password (in the dashboard's design).
@router.get("/queue/login", response_class=HTMLResponse)
def login_page(error: str | None = None, session: Session = Depends(get_session),
               next: str | None = None, settings: Settings = Depends(settings_dep)) -> HTMLResponse:
    # Where to go after signing in (only our own pages are allowed, see _safe_next).
    after = _safe_next(next)
    # Every staff member, for the drop-down list.
    staff = list(session.execute(select(StaffAgent).order_by(StaffAgent.id)).scalars())
    # Build the page; after a wrong password the answer is 401 ("not signed in").
    return HTMLResponse(view.login_html(settings, staff, after, error), status_code=401 if error else 200)


# Sign-in form sent: check the password, then store the login pass in a cookie.
@router.post("/queue/login")
async def login_submit(request: Request, session: Session = Depends(get_session),
                       settings: Settings = Depends(settings_dep)):
    # Read the form and check the password.
    form = _form(await request.body())
    staff = auth.authenticate(session, form.get("staff_id", ""), form.get("password", ""))
    if staff is None:
        return login_page("Wrong staff member or password.", session, form.get("next"), settings)
    # Go to the queue (or the page they came from), storing the login pass in a cookie that scripts cannot read.
    resp = RedirectResponse(_safe_next(form.get("next")), status_code=303)
    resp.set_cookie(COOKIE, auth.make_token(staff.id, settings), httponly=True, samesite="strict",
                    max_age=settings.session_hours * 3600)
    return resp


# Sign out: delete the cookie.
@router.post("/queue/logout")
def logout():
    resp = RedirectResponse("/queue/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


def claim_check_for(session: Session, a: Approval) -> Any:
    """The Claim Checker's result for this held action, from its task."""
    # Look through the task's actions for the one this approval belongs to.
    task = session.get(Task, a.task_id)
    for entry in ((task.result or {}).get("actions", []) if task else []):
        if entry.get("approval_id") == a.id:
            return entry.get("claim_check")
    return None


# The Approvals page: a card for everything waiting for your role, then recent decisions.
@router.get("/queue", response_class=HTMLResponse)
def queue_page(request: Request, msg: str | None = None, err: str | None = None,
               session: Session = Depends(get_session), settings: Settings = Depends(settings_dep)):
    # Who is signed in? If no one, go to the sign-in page.
    token = request.cookies.get(COOKIE)
    staff = _staff_from(token, session, settings)
    if staff is None:
        return RedirectResponse("/queue/login", status_code=303)
    # The CSRF code each form must send back.
    csrf = auth.csrf_token(token, settings)
    # The cards for everything waiting (or an "All clear" box).
    pending = queue_for(session, staff.role)
    cards = "".join(view.card(session, a, csrf, claim_check_for(session, a)) for a in pending) \
        or view.empty_queue(staff.role)
    # The recent decisions table, and the message from the last click.
    history = view.history(session, recent_for(session, staff.role))
    body = view.queue_body(cards, len(pending), history, view.flash(msg, err))
    # The small grey line above the title, e.g. "Sales manager · 2 waiting".
    role = ROLE_LABELS.get(staff.role, staff.role)
    eyebrow = f"{role} · {len(pending)} waiting" if pending else f"{role} · nothing waiting"
    # Put it all inside the dashboard frame (menu, light/dark switch).
    return render_frame(title="Approvals", body=body, staff=staff, settings=settings, active="queue",
                        eyebrow=eyebrow, pending=len(pending))


# A click on Approve or Reject: check the login and CSRF code, record the decision, go back to the queue.
@router.post("/queue/{approval_id}")
async def queue_decide(approval_id: str, request: Request, session: Session = Depends(get_session),
                       settings: Settings = Depends(settings_dep)):
    # Who is signed in? If no one, go to the sign-in page.
    token = request.cookies.get(COOKIE)
    staff = _staff_from(token, session, settings)
    if staff is None:
        return RedirectResponse("/queue/login", status_code=303)
    # The form's CSRF code must match, or the click came from another website.
    form = _form(await request.body())
    if not hmac.compare_digest(form.get("csrf", ""), auth.csrf_token(token, settings)):
        raise HTTPException(403, "missing or bad CSRF token")
    # Which button was clicked.
    choice = form.get("decision")
    if choice not in ("approve", "reject"):
        raise HTTPException(400, "decision must be approve or reject")
    # Record the decision; a refusal goes back to the queue with the reason shown.
    try:
        appr, result = decide(session, settings, approval_id, staff.id, choice == "approve",
                              form.get("action_hash", ""), form.get("note") or None)
    except GateRefusal as r:
        return RedirectResponse(f"/queue?err={quote(f'Your decision was not saved: {r.reason}')}", status_code=303)
    # The message shown at the top of the page, in plain words, e.g.
    # "Approved and done: reply to the customer." or "Rejected: refund. Nothing was sent."
    what = action_name(appr.action_type)
    if appr.status == "rejected":
        text = f"Rejected: {what}. Nothing was sent."
    else:
        # Did the action run straight away?
        entry = next((x for x in (result.actions if result else []) if x.get("approval_id") == appr.id), None)
        ran = entry is not None and entry.get("status") == "executed"
        text = f"Approved and done: {what}." if ran else f"Approved: {what}."
    return RedirectResponse(f"/queue?msg={quote(text)}", status_code=303)
