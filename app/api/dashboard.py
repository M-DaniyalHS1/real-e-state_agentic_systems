"""The dashboard's web addresses: the two pages and the data behind them.

What it does: a sales manager signs in (the same sign-in as the approval
queue) and opens http://localhost:8000/dashboard. They see:

    GET /dashboard                 the Overview page (business + AI numbers)
    GET /dashboard/live            the Live activity page (each AI step as it happens)
    GET /dashboard/api/overview    the Overview numbers as JSON (the page reads this)
    GET /dashboard/api/live        the live steps as JSON (the page reads this every 3 seconds)
    GET /dashboard/static/<file>   the page's look (CSS) and behaviour (JavaScript)

Safety points:
  * only signed-in staff whose role is in GAT_DASHBOARD_ROLES (admin and
    sales manager by default) can see it, because it shows money totals;
  * customer messages are shown as plain text by the JavaScript, never as
    HTML, so a customer cannot inject anything into the page;
  * the dashboard only reads: approving or rejecting still happens on the
    approval queue page (/queue), with all its checks.

(Route functions here use # comments rather than docstrings, because
FastAPI would show docstrings on the /docs page.)
"""
# html.escape makes text safe to put inside a web page.
import html
# re checks that a colour looks like "#0D7A57".
import re
# Path finds files on disk (our HTML, CSS and JavaScript).
from pathlib import Path
# Any = any type.
from typing import Any

# FastAPI pieces: a group of routes, "give me this" (Depends), web errors, the incoming request.
from fastapi import APIRouter, Depends, HTTPException, Request
# Kinds of answers: a file, a web page, or "go to another page".
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The sign-in cookie, "who is signed in?", the settings helper and the role names, shared with the queue page.
from app.api.queue import COOKIE, ROLE_LABELS, _staff_from, settings_dep
# The settings.
from app.config import Settings
# The numbers and live steps.
from app.dashboard import data
# Gives each request a database session.
from app.db import get_session
# A staff member (the person signed in).
from app.models import StaffAgent

router = APIRouter()  # main.py adds these pages to the web app

# The folder with the page files (HTML, CSS, JavaScript).
STATIC = Path(__file__).resolve().parent.parent / "dashboard" / "static"
# The only files /dashboard/static/ will hand out, with their kind (so nothing else on disk can be read).
FILES = {"dashboard.css": "text/css", "common.js": "text/javascript",
         "overview.js": "text/javascript", "live.js": "text/javascript"}
# The two pages: their title, which menu item is lit, their middle part and their script.
PAGES = {"overview": ("Overview", "overview.html", "overview.js"),
         "live": ("Live activity", "live.html", "live.js")}
# A colour must look like "#0D7A57" (anything else could break the page, so it is ignored).
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _colour(value: str, fallback: str) -> str:
    """The colour from the settings if it is a proper hex code, otherwise the default."""
    return value if HEX.match(value or "") else fallback


def viewer(request: Request, session: Session, settings: Settings) -> StaffAgent | None:
    """The signed-in staff member (from the sign-in cookie), or None."""
    return _staff_from(request.cookies.get(COOKIE), session, settings)


def _render(page: str, staff: StaffAgent, settings: Settings) -> HTMLResponse:
    """Build one dashboard page: the shared frame (menu, header) plus the page's middle part."""
    # Which page: its title, its middle part and its script.
    title, body_file, script = PAGES[page]
    # Read the shared frame and the middle part from disk.
    frame = (STATIC / "page.html").read_text(encoding="utf-8")
    body = (STATIC / body_file).read_text(encoding="utf-8")
    # The values to fill in. Every text is escaped, so a name cannot inject HTML.
    values = {
        "{{TITLE}}": html.escape(title),
        "{{AGENCY}}": html.escape(settings.dashboard_agency_name),
        "{{STAFF}}": html.escape(staff.name),
        "{{ROLE}}": html.escape(ROLE_LABELS.get(staff.role, staff.role)),
        "{{ACCENT}}": _colour(settings.dashboard_accent, "#0D7A57"),
        "{{ACCENT_DARK}}": _colour(settings.dashboard_accent_dark, "#3CCF95"),
        "{{SCRIPT}}": script,
        # Light up the menu item for this page.
        "{{OVERVIEW_ACTIVE}}": 'aria-current="page"' if page == "overview" else "",
        "{{LIVE_ACTIVE}}": 'aria-current="page"' if page == "live" else "",
    }
    # Put the middle part into the frame first, then fill in every value.
    out = frame.replace("{{BODY}}", body)
    for key, value in values.items():
        out = out.replace(key, value)
    return HTMLResponse(out)


def _no_access(staff: StaffAgent, settings: Settings) -> HTMLResponse:
    """A short page for staff whose role may not see the dashboard."""
    # Which roles are allowed, in words.
    allowed = data.roles_text(settings.dashboard_roles)
    return HTMLResponse(
        f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>No access</title>
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:system-ui,sans-serif;max-width:560px;margin:64px auto;padding:0 16px">
<h1>The dashboard is for {html.escape(allowed)}</h1>
<p>You are signed in as {html.escape(staff.name)} ({html.escape(ROLE_LABELS.get(staff.role, staff.role))}).
You can still decide the actions waiting for you in the <a href="/queue">approval queue</a>.</p>
</body></html>""", status_code=403)


def _page(page: str, request: Request, session: Session, settings: Settings):
    """Shared steps for both pages: check who is signed in, then build the page."""
    # Not signed in: go to the sign-in page, and come back here afterwards.
    staff = viewer(request, session, settings)
    if staff is None:
        back = "/dashboard" if page == "overview" else "/dashboard/live"
        return RedirectResponse(f"/queue/login?next={back}", status_code=303)
    # Signed in, but this role may not see money totals.
    if staff.role not in settings.dashboard_roles:
        return _no_access(staff, settings)
    return _render(page, staff, settings)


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
