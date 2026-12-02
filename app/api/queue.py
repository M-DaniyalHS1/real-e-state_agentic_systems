"""The approval queue: the web page where staff say yes or no to the AI's actions.

What it does: a sales manager signs in at http://localhost:8000/queue and
sees every action waiting for their role, for example "send_reply to lead
L-0001: Assalam o Alaikum Kamran, P-003 is available at ...". Each card
shows what will be sent, why it was held, and whether the facts passed the
Claim Checker. They click Approve or Reject. The same things can be done
through a JSON API (for apps rather than people).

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
# html.escape makes text safe to show on a web page.
import html
# json turns data into text (to show an action's details).
import json
# timedelta = a length of time.
from datetime import timedelta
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

# The page's look (colours, spacing), with a dark mode.
_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1b1f24;--muted:#5d6670;--line:#dde1e6;--accent:#1f5fbf;
--ok:#1d7a46;--bad:#b42318;--warn:#9a6700}
@media (prefers-color-scheme:dark){:root{--bg:#121417;--card:#1b1e23;--ink:#e8eaed;--muted:#a0a7b0;
--line:#2d3239;--accent:#7aa7ff;--ok:#5cc98a;--bad:#ff8a80;--warn:#e3b341}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:880px;margin:0 auto;padding:24px 16px}
header{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
h1{font-size:20px;margin:0}h2{font-size:16px;margin:28px 0 8px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:16px;margin:12px 0}
.meta{color:var(--muted);font-size:13px}.tag{display:inline-block;font-size:12px;padding:1px 8px;
border-radius:999px;border:1px solid var(--line);margin-right:6px}.tag.warn{color:var(--warn);border-color:var(--warn)}
pre{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:10px;overflow:auto;
white-space:pre-wrap;word-break:break-word;font-size:13px}
form.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}input,select{font:inherit;padding:8px;
border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--ink)}
input[name=note]{flex:1;min-width:160px}button{font:inherit;padding:8px 14px;border-radius:6px;
border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
button.approve{background:var(--ok);border-color:var(--ok);color:#fff}button.reject{color:var(--bad);border-color:var(--bad)}
.msg{padding:10px 12px;border-radius:6px;border:1px solid var(--line);background:var(--card)}
.msg.err{border-color:var(--bad);color:var(--bad)}label{display:block;margin:12px 0 4px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{text-align:left;padding:6px;border-bottom:1px solid var(--line)}
.scroll{overflow-x:auto}
"""


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    """Wrap some HTML in a full web page."""
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>{_CSS}</style></head><body><main>{body}</main></body></html>""", status_code=status)


def _form(raw: bytes) -> dict[str, str]:
    """Read the fields of a submitted web form."""
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True).items()}


def _e(v: Any) -> str:
    """Make text safe to put in a web page (so a message cannot inject HTML or scripts)."""
    return html.escape(str(v), quote=True)


def _minutes_left(a: Approval) -> str:
    """Time left to decide, e.g. "25 min left" or "2 h 5 min left"."""
    # Time left until it expires.
    left = a.expires_at - utcnow()
    if left <= timedelta(0):
        return "expired"
    # Whole minutes left.
    mins = int(left.total_seconds() // 60)
    return f"{mins // 60} h {mins % 60} min left" if mins >= 60 else f"{mins} min left"


# Pages that may be opened straight after signing in. Anything else goes to the queue,
# so a link from another website cannot send people somewhere unexpected.
NEXT_PAGES = ("/queue", "/dashboard", "/dashboard/live")


def _safe_next(next_page: str | None) -> str:
    """Where to go after signing in: one of NEXT_PAGES, otherwise the queue."""
    return next_page if next_page in NEXT_PAGES else "/queue"


# The sign-in page: pick a staff member and type the password.
@router.get("/queue/login", response_class=HTMLResponse)
def login_page(error: str | None = None, session: Session = Depends(get_session),
               next: str | None = None) -> HTMLResponse:
    # Where to go after signing in (only our own pages are allowed, see _safe_next).
    after = _safe_next(next)
    # Every staff member, for the drop-down list.
    staff = session.execute(select(StaffAgent).order_by(StaffAgent.id)).scalars()
    options = "".join(f'<option value="{_e(s.id)}">{_e(s.name)}, {_e(ROLE_LABELS.get(s.role, s.role))}'
                      f' ({_e(s.city)})</option>' for s in staff)
    # An error message to show, if any.
    err = f'<p class="msg err">{_e(error)}</p>' if error else ""
    return _page("Approval queue sign in", f"""
<h1>Approval queue</h1><p class="meta">Sign in as a staff member to review held actions.</p>{err}
<form class="card" method="post" action="/queue/login">
<input type="hidden" name="next" value="{_e(after)}">
<label for="staff_id">Staff member</label><select id="staff_id" name="staff_id">{options}</select>
<label for="password">Password</label><input id="password" name="password" type="password" required>
<p><button class="approve" type="submit">Sign in</button></p></form>""", 401 if error else 200)


# Sign-in form sent: check the password, then store the login pass in a cookie.
@router.post("/queue/login")
async def login_submit(request: Request, session: Session = Depends(get_session),
                       settings: Settings = Depends(settings_dep)):
    # Read the form and check the password.
    form = _form(await request.body())
    staff = auth.authenticate(session, form.get("staff_id", ""), form.get("password", ""))
    if staff is None:
        return login_page("Wrong staff member or password.", session, form.get("next"))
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


def _card(a: Approval, csrf: str, claim: Any = None) -> str:
    """The HTML card for one held action, with its details and the Approve / Reject buttons."""
    # Small labels at the top of the card: agent, rule, claim check, untrusted.
    badges = f'<span class="tag">{_e(a.agent)}</span><span class="tag">rule: {_e(a.rule)}</span>'
    if isinstance(claim, dict) and claim.get("passed"):
        badges += f'<span class="tag">claim check: {_e(claim.get("checked", 0))} fact(s) match the data</span>'
    elif claim == "skipped":
        badges += '<span class="tag warn">claim check off: facts not verified</span>'
    if a.untrusted:
        badges += '<span class="tag warn">read untrusted content</span>'
    return f"""<div class="card"><div><strong>{_e(a.action_type)}</strong>
<span class="meta"> · {_e(a.id)} · task {_e(a.task_id)} · {_e(_minutes_left(a))}</span></div>
<p>{badges}</p><p class="meta">{_e(a.reason)}</p>
<pre>{_e(json.dumps(a.params, indent=2, ensure_ascii=False))}</pre>
<p class="meta">Action hash {_e(a.action_hash[:16])}… Your decision applies to exactly this action.</p>
<form class="row" method="post" action="/queue/{_e(a.id)}">
<input type="hidden" name="action_hash" value="{_e(a.action_hash)}">
<input type="hidden" name="csrf" value="{_e(csrf)}">
<input name="note" placeholder="Note (optional)" aria-label="Note">
<button class="approve" name="decision" value="approve">Approve</button>
<button class="reject" name="decision" value="reject">Reject</button></form></div>"""


# The queue page: cards for everything waiting for your role, then recent decisions.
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
    # The cards for everything waiting.
    pending = queue_for(session, staff.role)
    cards = "".join(_card(a, csrf, claim_check_for(session, a)) for a in pending) or '<p class="meta">Nothing is waiting for your role.</p>'
    # One table row per recent decision.
    rows = "".join(
        f"<tr><td>{_e(a.id)}</td><td>{_e(a.action_type)}</td><td>{_e(a.status)}</td>"
        f"<td>{_e(a.decided_by or '')}</td><td>{_e(a.created_at.strftime('%Y-%m-%d %H:%M'))}</td></tr>"
        for a in recent_for(session, staff.role))
    history = (f'<div class="scroll"><table><tr><th>Approval</th><th>Action</th><th>Status</th><th>By</th>'
               f'<th>Created (UTC)</th></tr>{rows}</table></div>') if rows else '<p class="meta">None yet.</p>'
    # A success or error message from the last click.
    flash = (f'<p class="msg">{_e(msg)}</p>' if msg else "") + (f'<p class="msg err">{_e(err)}</p>' if err else "")
    return _page("Approval queue", f"""
<header><div><h1>Approval queue</h1><div class="meta">{_e(staff.name)} ·
{_e(ROLE_LABELS.get(staff.role, staff.role))} · {len(pending)} waiting</div></div>
<div style="display:flex;gap:12px;align-items:center"><a href="/dashboard">Dashboard</a>
<form method="post" action="/queue/logout"><button>Sign out</button></form></div></header>
{flash}<h2>Waiting for {_e(ROLE_LABELS.get(staff.role, staff.role).lower())}</h2>{cards}
<h2>Recent decisions</h2>{history}""")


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
        return RedirectResponse(f"/queue?err={quote(f'{approval_id}: {r.reason}')}", status_code=303)
    # Build the message shown at the top of the queue, e.g. "A-12 approved, action executed."
    outcome = appr.status
    if result is not None:
        entry = next((x for x in result.actions if x.get("approval_id") == appr.id), None)
        if entry:
            outcome = f"{appr.status}, action {entry['status']}"
    return RedirectResponse(f"/queue?msg={quote(f'{appr.id} {outcome}.')}", status_code=303)
