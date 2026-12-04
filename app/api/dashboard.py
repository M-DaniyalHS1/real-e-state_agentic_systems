"""The dashboard's web addresses: the two pages and the data behind them.

What it does: a sales manager signs in (the same sign-in as the approval
queue) and opens http://localhost:8000/dashboard. They see:

    GET /dashboard                 the Overview page (business + AI numbers)
    GET /dashboard/leads           the Leads page (who is a serious buyer, who to call first)
    GET /dashboard/followups       the Follow-ups page (customers who stopped replying)
    GET /dashboard/report          the Monthly report page
    GET /dashboard/live            the Live activity page (each AI step as it happens)
    GET /dashboard/api/overview    the Overview numbers as JSON (the page reads this)
    GET /dashboard/api/leads       the ranked leads as JSON
    GET /dashboard/api/followups   the quiet customers and sent reminders as JSON
    GET /dashboard/api/report      one month's numbers as JSON (?month=2026-11)
    GET /dashboard/api/live        the live steps as JSON (the page reads this every 3 seconds)
    POST /dashboard/api/followups/run        "Draft follow-ups now" button
    POST /dashboard/api/leads/{id}/stage     "Deal won" / "Lost" buttons
    GET /dashboard/static/<file>   the page's look (CSS) and behaviour (JavaScript)

Safety points:
  * only signed-in staff whose role is in GAT_DASHBOARD_ROLES (admin and
    sales manager by default) can see it, because it shows money totals;
  * customer messages are shown as plain text by the JavaScript, never as
    HTML, so a customer cannot inject anything into the page;
  * the dashboard mostly reads. Its two buttons do not change anything
    directly: they start a task for the AI team, which goes through the
    approval gate like everything else (a drafted reminder still waits in
    Approvals; a "Deal won" is a normal, recorded CRM update). Both buttons
    need the page's secret code (CSRF), so another website cannot press them.

(Route functions here use # comments rather than docstrings, because
FastAPI would show docstrings on the /docs page.)
"""
# html.escape makes text safe to put inside a web page.
import html
# hmac.compare_digest compares secret codes safely.
import hmac
# Any = any type.
from typing import Any

# FastAPI pieces: a group of routes, "give me this" (Depends), web errors, the incoming request.
from fastapi import APIRouter, Depends, HTTPException, Request
# Kinds of answers: a file, a web page, or "go to another page".
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
# BaseModel describes the shape of JSON a button sends.
from pydantic import BaseModel
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The sign-in cookie, "who is signed in?", the settings helper and the approvals list, shared with the queue page.
from app.api.queue import COOKIE, _staff_from, queue_for, settings_dep
# The background follow-up job (the button runs the same code).
from app import autofollowup
# The CSRF code (the same one the approval queue uses).
from app.approval import auth
# The settings.
from app.config import Settings
# The numbers and live steps.
from app.dashboard import data, monthly, pipeline
# The shared frame (side menu, top bar) and the folder with the page files.
from app.dashboard.frame import STATIC, render_frame
# Gives each request a database session.
from app.db import get_session
# A staff member (the person signed in).
from app.models import Lead, StaffAgent
# The AI Manager and the normal team of agents (for the "Deal won" button).
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents

router = APIRouter()  # main.py adds these pages to the web app

# The only files /dashboard/static/ will hand out, with their kind (so nothing else on disk can be read).
FILES = {"dashboard.css": "text/css", "common.js": "text/javascript",
         "overview.js": "text/javascript", "live.js": "text/javascript",
         "leads.js": "text/javascript", "followups.js": "text/javascript", "report.js": "text/javascript"}
# The pages: their web address, title, middle part and script.
PAGES = {"overview": ("/dashboard", "Overview", "overview.html", "overview.js"),
         "leads": ("/dashboard/leads", "Who to call first", "leads.html", "leads.js"),
         "followups": ("/dashboard/followups", "Follow-ups", "followups.html", "followups.js"),
         "report": ("/dashboard/report", "Monthly report", "report.html", "report.js"),
         "live": ("/dashboard/live", "Live activity", "live.html", "live.js")}


def viewer(request: Request, session: Session, settings: Settings) -> StaffAgent | None:
    """The signed-in staff member (from the sign-in cookie), or None."""
    return _staff_from(request.cookies.get(COOKIE), session, settings)


def _render(page: str, staff: StaffAgent, session: Session, settings: Settings, token: str = "") -> HTMLResponse:
    """Build one dashboard page: the shared frame (menu, header) plus the page's middle part."""
    # Which page: its title, its middle part and its script.
    _, title, body_file, script = PAGES[page]
    # The middle part is our own HTML file (the numbers are filled in later by its script).
    body = (STATIC / body_file).read_text(encoding="utf-8")
    # The page's secret code for its buttons (letters and digits only, so safe to put in the page).
    body = body.replace("{{CSRF}}", auth.csrf_token(token, settings))
    # How many approvals wait for this person, for the orange number on the menu.
    pending = len(queue_for(session, staff.role))
    return render_frame(title=title, body=body, staff=staff, settings=settings, active=page,
                        script=script, pending=pending)


def _no_access(staff: StaffAgent, session: Session, settings: Settings) -> HTMLResponse:
    """A short page, in the same design, for staff whose role may not see the dashboard."""
    # Which roles are allowed, in words.
    allowed = data.roles_text(settings.dashboard_roles)
    # A friendly card that points to the approval queue instead.
    body = (f'<section class="card"><h2>The dashboard is for {html.escape(allowed)}</h2>'
            f'<p class="muted">It shows money totals, so only some roles can open it. You can still '
            f'decide the actions waiting for you in the <a href="/queue">approval queue</a>.</p></section>')
    return render_frame(title="No access", body=body, staff=staff, settings=settings, active="",
                        eyebrow=data.ROLE_LABELS.get(staff.role, staff.role),
                        pending=len(queue_for(session, staff.role)), status=403)


def _page(page: str, request: Request, session: Session, settings: Settings):
    """Shared steps for both pages: check who is signed in, then build the page."""
    # Not signed in: go to the sign-in page, and come back here afterwards.
    staff = viewer(request, session, settings)
    if staff is None:
        back = PAGES[page][0]
        return RedirectResponse(f"/queue/login?next={back}", status_code=303)
    # Signed in, but this role may not see money totals.
    if staff.role not in settings.dashboard_roles:
        return _no_access(staff, session, settings)
    # The sign-in pass goes along, to make the page's secret code for its buttons.
    return _render(page, staff, session, settings, request.cookies.get(COOKIE) or "")


# For the JSON data: the signed-in staff member, or a 401/403 error.
def api_viewer(request: Request, session: Session = Depends(get_session),
               settings: Settings = Depends(settings_dep)) -> StaffAgent:
    # Not signed in: 401.
    staff = viewer(request, session, settings)
    if staff is None:
        raise HTTPException(401, "sign in first at /queue/login")
    # Wrong role: 403.
    if staff.role not in settings.dashboard_roles:
        raise HTTPException(403, "the dashboard is for " + data.roles_text(settings.dashboard_roles))
    return staff


# The Overview page.
@router.get("/dashboard", response_class=HTMLResponse)
def overview_page(request: Request, session: Session = Depends(get_session),
                  settings: Settings = Depends(settings_dep)):
    return _page("overview", request, session, settings)


# The Leads page ("who to call first").
@router.get("/dashboard/leads", response_class=HTMLResponse)
def leads_page(request: Request, session: Session = Depends(get_session),
               settings: Settings = Depends(settings_dep)):
    return _page("leads", request, session, settings)


# The Follow-ups page.
@router.get("/dashboard/followups", response_class=HTMLResponse)
def followups_page(request: Request, session: Session = Depends(get_session),
                   settings: Settings = Depends(settings_dep)):
    return _page("followups", request, session, settings)


# The Monthly report page.
@router.get("/dashboard/report", response_class=HTMLResponse)
def report_page(request: Request, session: Session = Depends(get_session),
                settings: Settings = Depends(settings_dep)):
    return _page("report", request, session, settings)


# The Live activity page.
@router.get("/dashboard/live", response_class=HTMLResponse)
def live_page(request: Request, session: Session = Depends(get_session),
              settings: Settings = Depends(settings_dep)):
    return _page("live", request, session, settings)


# The Overview numbers, as JSON.
@router.get("/dashboard/api/overview")
def overview_data(staff: StaffAgent = Depends(api_viewer), session: Session = Depends(get_session),
                  settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    return data.overview(session, settings)


# The ranked leads, as JSON.
@router.get("/dashboard/api/leads")
def leads_data(staff: StaffAgent = Depends(api_viewer), session: Session = Depends(get_session),
               settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    return pipeline.leads(session, settings)


# The quiet customers and the reminders, as JSON.
@router.get("/dashboard/api/followups")
def followups_data(staff: StaffAgent = Depends(api_viewer), session: Session = Depends(get_session),
                   settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    return pipeline.followups(session, settings)


# One month's report, as JSON (?month=2026-11; empty = this month).
@router.get("/dashboard/api/report")
def report_data(month: str | None = None, staff: StaffAgent = Depends(api_viewer),
                session: Session = Depends(get_session),
                settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    return monthly.monthly(session, settings, month)


# Every button must send the page's secret code in the "X-CSRF-Token" header.
def check_csrf(request: Request, settings: Settings) -> None:
    # The code we expect for this sign-in, and the one the page sent.
    expected = auth.csrf_token(request.cookies.get(COOKIE) or "", settings)
    sent = request.headers.get("x-csrf-token", "")
    # Wrong or missing: refuse (another website may be trying to press our button).
    if not hmac.compare_digest(sent, expected):
        raise HTTPException(403, "this page is out of date; reload it and try again")


# "Draft follow-ups now": drafts a reminder for every customer who is due one.
# Each reminder still waits in Approvals for a person's OK.
@router.post("/dashboard/api/followups/run")
def followups_run(request: Request, staff: StaffAgent = Depends(api_viewer),
                  session: Session = Depends(get_session),
                  settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    check_csrf(request, settings)
    return autofollowup.draft_now(session, settings)


# What the "Deal won" / "Lost" buttons send.
class StageIn(BaseModel):
    stage: str  # "won" or "lost"


# "Deal won" / "Lost": a normal CRM update, run by the AI team and checked by the gate.
@router.post("/dashboard/api/leads/{lead_id}/stage")
def lead_stage(lead_id: str, body: StageIn, request: Request, staff: StaffAgent = Depends(api_viewer),
               session: Session = Depends(get_session),
               settings: Settings = Depends(settings_dep)) -> dict[str, Any]:
    check_csrf(request, settings)
    # Only these two buttons exist.
    if body.stage not in ("won", "lost"):
        raise HTTPException(400, "stage must be won or lost")
    # The lead must exist.
    if session.get(Lead, lead_id) is None:
        raise HTTPException(404, "no such lead")
    # The CRM agent proposes the update; the gate allows plain stage changes (and records them).
    result = Orchestrator(session, default_agents(), settings).handle(
        "crm", {"job": "update", "lead_id": lead_id, "fields": {"stage": body.stage},
                "requested_by": staff.id}, trusted=True)
    # Did it really happen?
    done = any(a.get("status") == "executed" for a in result.actions)
    return {"ok": done, "task_id": result.task_id}


# The live steps, as JSON.
@router.get("/dashboard/api/live")
def live_data(staff: StaffAgent = Depends(api_viewer), session: Session = Depends(get_session)) -> dict[str, Any]:
    return data.live(session)


# The page's CSS and JavaScript files (only the ones listed in FILES).
@router.get("/dashboard/static/{name}")
def static_file(name: str) -> FileResponse:
    # Any other name: 404, so no other file on the computer can be read through here.
    if name not in FILES:
        raise HTTPException(404, "not found")
    return FileResponse(STATIC / name, media_type=FILES[name])
