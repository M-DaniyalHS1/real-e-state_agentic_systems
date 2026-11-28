"""Approval queue: a simple web page with role login, plus a JSON API.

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
import hmac
import html
import json
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.approval import auth
from app.approval.gate import GateRefusal
from app.approval.service import decide
from app.config import Settings, get_settings
from app.db import get_session
from app.models import Approval, StaffAgent, StaffLogin, Task, utcnow

router = APIRouter()
COOKIE = "gat_session"
ROLE_LABELS = {"admin": "Admin", "sales_manager": "Sales manager",
               "property_agent": "Property agent", "accountant": "Accountant"}
REFUSAL_STATUS = {"wrong_role": 403, "not_found": 404, "unknown_approver": 403}


def settings_dep() -> Settings:
    return get_settings()


# --- who is signed in ----------------------------------------------------------

def _staff_from(token: str | None, session: Session, settings: Settings) -> StaffAgent | None:
    staff_id = auth.read_token(token, settings)
    if staff_id is None:
        return None
    login = session.get(StaffLogin, staff_id)
    if login is None or not login.active:
        return None
    return session.get(StaffAgent, staff_id)


def api_staff(request: Request, session: Session = Depends(get_session),
              settings: Settings = Depends(settings_dep)) -> StaffAgent:
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else None
    staff = _staff_from(token, session, settings)
    if staff is None:
        raise HTTPException(401, "sign in first: POST /auth/login")
    return staff


def queue_for(session: Session, role: str) -> list[Approval]:
    rows = session.execute(select(Approval).where(Approval.status == "pending")
                           .order_by(Approval.expires_at)).scalars()
    now = utcnow()
    return [a for a in rows if role in a.required_roles and a.expires_at > now]


def recent_for(session: Session, role: str, limit: int = 15) -> list[Approval]:
    rows = session.execute(select(Approval).where(Approval.status != "pending")
                           .order_by(Approval.created_at.desc()).limit(200)).scalars()
    return [a for a in rows if role in a.required_roles][:limit]


def _approval_json(a: Approval) -> dict[str, Any]:
    return {"id": a.id, "task_id": a.task_id, "agent": a.agent, "action_type": a.action_type,
            "params": a.params, "untrusted": a.untrusted, "action_hash": a.action_hash, "rule": a.rule,
            "reason": a.reason, "required_roles": a.required_roles, "status": a.status,
            "created_at": a.created_at.isoformat(), "expires_at": a.expires_at.isoformat(),
            "decided_by": a.decided_by, "decided_role": a.decided_role,
            "decided_at": a.decided_at.isoformat() if a.decided_at else None,
            "use_by": a.use_by.isoformat() if a.use_by else None,
            "consumed_at": a.consumed_at.isoformat() if a.consumed_at else None}


# --- JSON API ----------------------------------------------------------------------

class LoginIn(BaseModel):
    staff_id: str
    password: str


class DecisionIn(BaseModel):
    approve: bool
    action_hash: str
    note: str | None = None


@router.post("/auth/login")
def api_login(body: LoginIn, session: Session = Depends(get_session),
              settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    staff = auth.authenticate(session, body.staff_id, body.password)
    if staff is None:
        raise HTTPException(401, "wrong staff id or password")
    return {"token": auth.make_token(staff.id, settings), "staff_id": staff.id, "role": staff.role}


@router.get("/approvals")
def api_queue(staff: StaffAgent = Depends(api_staff), session: Session = Depends(get_session)) -> dict[str, Any]:
    return {"role": staff.role, "pending": [_approval_json(a) for a in queue_for(session, staff.role)]}


@router.get("/approvals/{approval_id}")
def api_get(approval_id: str, staff: StaffAgent = Depends(api_staff),
            session: Session = Depends(get_session)) -> dict[str, Any]:
    a = session.get(Approval, approval_id)
    if a is None or staff.role not in a.required_roles:
        raise HTTPException(404, "approval not found")
    return _approval_json(a)


@router.post("/approvals/{approval_id}/decision")
def api_decide(approval_id: str, body: DecisionIn, staff: StaffAgent = Depends(api_staff),
               session: Session = Depends(get_session), settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    try:
        appr, result = decide(session, settings, approval_id, staff.id, body.approve, body.action_hash, body.note)
    except GateRefusal as r:
        raise HTTPException(REFUSAL_STATUS.get(r.code, 409), {"code": r.code, "reason": r.reason})
    return {"approval": _approval_json(appr),
            "task": {"id": result.task_id, "status": result.status, "actions": result.actions} if result else None}


# --- web page ----------------------------------------------------------------------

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
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>{_CSS}</style></head><body><main>{body}</main></body></html>""", status_code=status)


def _form(raw: bytes) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True).items()}


def _e(v: Any) -> str:
    return html.escape(str(v), quote=True)


def _minutes_left(a: Approval) -> str:
    left = a.expires_at - utcnow()
    if left <= timedelta(0):
        return "expired"
    mins = int(left.total_seconds() // 60)
    return f"{mins // 60} h {mins % 60} min left" if mins >= 60 else f"{mins} min left"


@router.get("/queue/login", response_class=HTMLResponse)
def login_page(error: str | None = None, session: Session = Depends(get_session)) -> HTMLResponse:
    staff = session.execute(select(StaffAgent).order_by(StaffAgent.id)).scalars()
    options = "".join(f'<option value="{_e(s.id)}">{_e(s.name)}, {_e(ROLE_LABELS.get(s.role, s.role))}'
                      f' ({_e(s.city)})</option>' for s in staff)
    err = f'<p class="msg err">{_e(error)}</p>' if error else ""
    return _page("Approval queue sign in", f"""
<h1>Approval queue</h1><p class="meta">Sign in as a staff member to review held actions.</p>{err}
<form class="card" method="post" action="/queue/login">
<label for="staff_id">Staff member</label><select id="staff_id" name="staff_id">{options}</select>
<label for="password">Password</label><input id="password" name="password" type="password" required>
<p><button class="approve" type="submit">Sign in</button></p></form>""", 401 if error else 200)


@router.post("/queue/login")
async def login_submit(request: Request, session: Session = Depends(get_session),
                       settings: Settings = Depends(settings_dep)):
    form = _form(await request.body())
    staff = auth.authenticate(session, form.get("staff_id", ""), form.get("password", ""))
    if staff is None:
        return login_page("Wrong staff member or password.", session)
    resp = RedirectResponse("/queue", status_code=303)
    resp.set_cookie(COOKIE, auth.make_token(staff.id, settings), httponly=True, samesite="strict",
                    max_age=settings.session_hours * 3600)
    return resp


@router.post("/queue/logout")
def logout():
    resp = RedirectResponse("/queue/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


def claim_check_for(session: Session, a: Approval) -> Any:
    """The Claim Checker's result for this held action, from its task."""
    task = session.get(Task, a.task_id)
    for entry in ((task.result or {}).get("actions", []) if task else []):
        if entry.get("approval_id") == a.id:
            return entry.get("claim_check")
    return None


def _card(a: Approval, csrf: str, claim: Any = None) -> str:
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


@router.get("/queue", response_class=HTMLResponse)
def queue_page(request: Request, msg: str | None = None, err: str | None = None,
               session: Session = Depends(get_session), settings: Settings = Depends(settings_dep)):
    token = request.cookies.get(COOKIE)
    staff = _staff_from(token, session, settings)
    if staff is None:
        return RedirectResponse("/queue/login", status_code=303)
    csrf = auth.csrf_token(token, settings)
    pending = queue_for(session, staff.role)
    cards = "".join(_card(a, csrf, claim_check_for(session, a)) for a in pending) or '<p class="meta">Nothing is waiting for your role.</p>'
    rows = "".join(
        f"<tr><td>{_e(a.id)}</td><td>{_e(a.action_type)}</td><td>{_e(a.status)}</td>"
        f"<td>{_e(a.decided_by or '')}</td><td>{_e(a.created_at.strftime('%Y-%m-%d %H:%M'))}</td></tr>"
        for a in recent_for(session, staff.role))
    history = (f'<div class="scroll"><table><tr><th>Approval</th><th>Action</th><th>Status</th><th>By</th>'
               f'<th>Created (UTC)</th></tr>{rows}</table></div>') if rows else '<p class="meta">None yet.</p>'
    flash = (f'<p class="msg">{_e(msg)}</p>' if msg else "") + (f'<p class="msg err">{_e(err)}</p>' if err else "")
    return _page("Approval queue", f"""
<header><div><h1>Approval queue</h1><div class="meta">{_e(staff.name)} ·
{_e(ROLE_LABELS.get(staff.role, staff.role))} · {len(pending)} waiting</div></div>
<form method="post" action="/queue/logout"><button>Sign out</button></form></header>
{flash}<h2>Waiting for {_e(ROLE_LABELS.get(staff.role, staff.role).lower())}</h2>{cards}
<h2>Recent decisions</h2>{history}""")


@router.post("/queue/{approval_id}")
async def queue_decide(approval_id: str, request: Request, session: Session = Depends(get_session),
                       settings: Settings = Depends(settings_dep)):
    token = request.cookies.get(COOKIE)
    staff = _staff_from(token, session, settings)
    if staff is None:
        return RedirectResponse("/queue/login", status_code=303)
    form = _form(await request.body())
    if not hmac.compare_digest(form.get("csrf", ""), auth.csrf_token(token, settings)):
        raise HTTPException(403, "missing or bad CSRF token")
    choice = form.get("decision")
    if choice not in ("approve", "reject"):
        raise HTTPException(400, "decision must be approve or reject")
    try:
        appr, result = decide(session, settings, approval_id, staff.id, choice == "approve",
                              form.get("action_hash", ""), form.get("note") or None)
    except GateRefusal as r:
        return RedirectResponse(f"/queue?err={quote(f'{approval_id}: {r.reason}')}", status_code=303)
    outcome = appr.status
    if result is not None:
        entry = next((x for x in result.actions if x.get("approval_id") == appr.id), None)
        if entry:
            outcome = f"{appr.status}, action {entry['status']}"
    return RedirectResponse(f"/queue?msg={quote(f'{appr.id} {outcome}.')}", status_code=303)
