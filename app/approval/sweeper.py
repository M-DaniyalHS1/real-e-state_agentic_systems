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
import argparse
import asyncio
import logging
import time

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.approval.service import sweep
from app.config import Settings, get_settings

log = logging.getLogger(__name__)


def run_once(engine: Engine, settings: Settings) -> list[str]:
    """Do one check and return the IDs of approvals that were expired."""
    with Session(engine, expire_on_commit=False) as session:
        return [a.id for a in sweep(session, settings)]


async def run_forever(engine: Engine, settings: Settings) -> None:
    """Check every few seconds, forever (started by the web app in the background)."""
    while True:
        try:
            expired = await asyncio.to_thread(run_once, engine, settings)
            if expired:
                log.info("expired approvals: %s", ", ".join(expired))
        except Exception:  # keep the job alive; the gate still checks expiry itself
            log.exception("approval sweep failed")
        await asyncio.sleep(settings.approval_sweep_interval_seconds)


def main() -> None:
    """Run the job from the command line, once or in a loop."""
    from app.db import get_engine, init_db

    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    engine = get_engine()
    init_db(engine)
    while True:
        expired = run_once(engine, settings)
        print(f"expired {len(expired)} approval(s)" + (f": {', '.join(expired)}" if expired else ""))
        if args.once:
            return
        time.sleep(settings.approval_sweep_interval_seconds)


if __name__ == "__main__":
    main()
