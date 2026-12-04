"""The shared frame around every staff page: side menu, top bar, light/dark switch.

What it does: the Overview, Live activity and Approvals pages all look the
same around the edges (the dark green menu on the left, the page title, the
sun/moon button). This file builds that frame once, from
app/dashboard/static/page.html, and puts each page's own content inside it.

Why it lives here (and not in app/api/dashboard.py): the approval queue
(app/api/queue.py) needs the frame too, and the dashboard code already
imports the queue code. Keeping the frame here means neither file has to
import the other in a circle.

Safety: every text that comes from the database or the settings (a staff
name, the agency name) is escaped before it goes into the page, so it shows
as plain text and can never add HTML or scripts. A page's own body is HTML
that the calling code has already made safe.
"""
# html.escape makes text safe to put inside a web page.
import html
# re checks that a colour looks like "#0D7A57".
import re
# Path finds files on disk (our HTML templates).
from pathlib import Path

# A finished web page to send back.
from fastapi.responses import HTMLResponse

# The settings (agency name, brand colours, who may see the dashboard).
from app.config import Settings
# Staff roles in plain words ("sales_manager" -> "Sales manager").
from app.dashboard.data import ROLE_LABELS
# A staff member (the person signed in).
from app.models import StaffAgent

# The folder with the page files (HTML, CSS, JavaScript).
STATIC = Path(__file__).resolve().parent / "static"
# A colour must look like "#0D7A57" (anything else could break the page, so it is ignored).
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
# The default brand colours for the light and dark themes.
DEFAULT_ACCENT, DEFAULT_ACCENT_DARK = "#0D7A57", "#3CCF95"


def colour(value: str, fallback: str) -> str:
    """The colour from the settings if it is a proper hex code, otherwise the default."""
    return value if HEX.match(value or "") else fallback


def safe(text: str) -> str:
    """Make text safe for the page: escape HTML, and curly brackets too, so a name
    like "{{BODY}}" can never be mistaken for one of our fill-in spots."""
    return html.escape(str(text)).replace("{", "&#123;").replace("}", "&#125;")


def template(name: str) -> str:
    """Read one HTML file from the static folder."""
    return (STATIC / name).read_text(encoding="utf-8")


def fill(text: str, values: dict[str, str]) -> str:
    """Swap every {{NAME}} in the text for its value (values must already be safe HTML)."""
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def brand_values(settings: Settings) -> dict[str, str]:
    """The agency name and brand colours, ready to put into a page."""
    return {
        # The name is escaped, so "<script>" in a setting shows as text.
        "AGENCY": safe(settings.dashboard_agency_name),
        # Bad colour settings fall back to the defaults.
        "ACCENT": colour(settings.dashboard_accent, DEFAULT_ACCENT),
        "ACCENT_DARK": colour(settings.dashboard_accent_dark, DEFAULT_ACCENT_DARK),
    }


def render_frame(*, title: str, body: str, staff: StaffAgent, settings: Settings, active: str,
                 eyebrow: str = "Loading…", script: str | None = None, pending: int | None = None,
                 status: int = 200) -> HTMLResponse:
    """Build a full page: the shared frame plus this page's body.

    title    the big heading, e.g. "Approvals" (plain text, escaped here)
    body     the page's own HTML (already safe)
    active   which menu item to light up: "overview", "leads", "followups", "report", "live" or "queue"
    eyebrow  the small grey line above the title (plain text, escaped here)
    script   this page's own JavaScript file, if it has one
    pending  how many approvals wait for this person (shown on the menu), if known
    """
    # Can this person see the money pages (Overview and Live)? If not, hide those menu items.
    manager = staff.role in settings.dashboard_roles
    # The values to fill in. Every text is escaped, so a name cannot inject HTML.
    values = {
        **brand_values(settings),
        "TITLE": safe(title),
        "EYEBROW": safe(eyebrow),
        "STAFF": safe(staff.name),
        "ROLE": safe(ROLE_LABELS.get(staff.role, staff.role)),
        # Overview, Leads, Follow-ups, Report and Live links are hidden for staff who may not open them.
        "MANAGER_ONLY": "" if manager else "hidden",
        # Light up the menu item for this page.
        "OVERVIEW_ACTIVE": 'aria-current="page"' if active == "overview" else "",
        "LEADS_ACTIVE": 'aria-current="page"' if active == "leads" else "",
        "FOLLOWUPS_ACTIVE": 'aria-current="page"' if active == "followups" else "",
        "REPORT_ACTIVE": 'aria-current="page"' if active == "report" else "",
        "LIVE_ACTIVE": 'aria-current="page"' if active == "live" else "",
        "QUEUE_ACTIVE": 'aria-current="page"' if active == "queue" else "",
        # The orange number next to "Approvals" (hidden when zero or not known yet).
        "PENDING": str(pending) if pending else "",
        "PENDING_HIDDEN": "" if pending else "hidden",
        # This page's own script, if any (the name comes from our code, never from a user).
        "SCRIPT": f'<script src="/dashboard/static/{script}"></script>' if script else "",
    }
    # Fill in the frame's values first, and only then put the body in. That way a customer
    # message that happens to contain "{{TITLE}}" is shown as it is, never swapped.
    page = fill(template("page.html"), values).replace("{{BODY}}", body)
    return HTMLResponse(page, status_code=status)
