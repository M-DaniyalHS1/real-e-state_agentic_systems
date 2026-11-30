"""A background timer that closes approvals nobody answered in time.

Example: a reply to a lead waits 30 minutes for approval. If no manager
clicks Approve or Reject by then, this job marks it "expired" (a "no"),
and the task is finished without sending anything.

Scheduled job that expires approvals nobody decided in time.

The API starts it in the background (GAT_APPROVAL_SWEEPER_ENABLED, every
GAT_APPROVAL_SWEEP_INTERVAL_SECONDS). It can also run on its own:

    python -m app.approval.sweeper          # loop forever
    python -m app.approval.sweeper --once   # one pass, e.g. from cron

The gate also checks expiry itself on every decision and use, so an expired
approval cannot be used even if this job is down.
"""
# argparse reads options typed on the command line, like "--once".
import argparse
# asyncio lets the web app run this timer in the background while serving pages.
import asyncio
# logging writes messages to the console/log file.
import logging
# time lets us pause ("sleep") for a few seconds.
import time

# Engine = the database "engine" that opens connections.
from sqlalchemy import Engine
# Session = one open conversation with the database.
from sqlalchemy.orm import Session

# sweep() does the real work: expire overdue approvals and close their tasks.
from app.approval.service import sweep
# Settings and the function that loads them.
from app.config import Settings, get_settings

# A logger named after this file, for writing messages.
log = logging.getLogger(__name__)


# One single check.
def run_once(engine: Engine, settings: Settings) -> list[str]:
    """Do one check and return the IDs of approvals that were expired."""
    # Open a database session; "with" closes it automatically at the end.
    with Session(engine, expire_on_commit=False) as session:
        # Run the sweep and collect just the ids of what expired.
        return [a.id for a in sweep(session, settings)]


# Runs forever in the background of the web app.
async def run_forever(engine: Engine, settings: Settings) -> None:
    """Check every few seconds, forever (started by the web app in the background)."""
    # "while True" = repeat forever.
    while True:
        try:
            # Do one check in a separate thread so the website does not freeze meanwhile.
            expired = await asyncio.to_thread(run_once, engine, settings)
            # If anything expired, write it in the log.
            if expired:
                log.info("expired approvals: %s", ", ".join(expired))
        except Exception:  # keep the job alive; the gate still checks expiry itself
            # Write the error in the log, then carry on.
            log.exception("approval sweep failed")
        # Wait N seconds (from the settings) before the next check.
        await asyncio.sleep(settings.approval_sweep_interval_seconds)


# Used when you run "python -m app.approval.sweeper" yourself.
def main() -> None:
    """Run the job from the command line, once or in a loop."""
    from app.db import get_engine, init_db

    # Set up the command-line options.
    parser = argparse.ArgumentParser()
    # "--once" means: check one time and stop.
    parser.add_argument("--once", action="store_true")
    # Read what the user typed.
    args = parser.parse_args()
    # Load the settings.
    settings = get_settings()
    # Connect to the database.
    engine = get_engine()
    # Make sure all tables exist.
    init_db(engine)
    # Repeat...
    while True:
        # ...one check...
        expired = run_once(engine, settings)
        # ...print how many expired (and which ones, if any)...
        print(f"expired {len(expired)} approval(s)" + (f": {', '.join(expired)}" if expired else ""))
        # ...stop here if "--once" was given...
        if args.once:
            return
        # ...otherwise wait and go round again.
        time.sleep(settings.approval_sweep_interval_seconds)


# This line means: only run main() when this file is started directly.
if __name__ == "__main__":
    main()
