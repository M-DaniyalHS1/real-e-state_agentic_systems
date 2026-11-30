"""The cost ledger: one row for every AI model call, and sums over the rows.

What it does:
  * record() writes one ModelCall row (see app/models.py): which task and
    agent made the call, what for, which model, how many tokens, and what it
    cost at today's price.
  * task_cost() tells the model client how much a task has spent so far,
    for the optional per-task budget cap.
  * calls() and totals() read the rows back and add them up by agent, by
    model, by purpose... for the weekly report and the evaluation.

Why a separate table, when the audit log already has a "model_call" line
for each call? The audit log is the tamper-proof record; this table is
built for adding up money quickly. The weekly report checks that the two
agree (same number of calls), so a missing row would show up.
"""
# defaultdict = a dictionary that creates a starting value for new keys automatically.
from collections import defaultdict
# Iterable = anything we can loop over (a list, a query result...).
from collections.abc import Iterable
# datetime = a date and time.
from datetime import datetime
# Any = any type.
from typing import Any

# func gives SQL functions like SUM; select builds database questions.
from sqlalchemy import func, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The settings (price table and switches).
from app.config import Settings
# Price helpers.
from app.cost.prices import price_call, price_for
# The four evaluation set-ups.
from app.eval.configs import CONFIGS
# ModelCall = one row per AI call; utcnow = the current time.
from app.models import ModelCall, utcnow


# Name the current set-up, so each cost row says which experiment it belongs to.
def config_name(settings: Settings) -> str:
    """Which of the four evaluation configurations these settings are, or "custom".

    Example: RAG on, claim check on, routing off -> "rag_check"."""
    # Try each set-up...
    for name, flags in CONFIGS.items():
        # ...if all its switches match the current settings...
        if all(getattr(settings, key) == value for key, value in flags.items()):
            # ...that is the one.
            return name
    # None matched exactly.
    return "custom"


# The ledger: writes cost rows and reads them back.
class CostLedger:
    """Write cost rows, and add them up."""

    # Remember the database and the settings.
    def __init__(self, session: Session, settings: Settings):
        self.session = session
        self.settings = settings

    # --- writing ------------------------------------------------------------------

    # Record one AI call. The "*" means every value must be given by name.
    def record(self, *, task_id: str, task_type: str | None, agent: str, purpose: str, tier: str,
               provider: str, model: str, input_tokens: int, output_tokens: int,
               created_at: datetime | None = None) -> ModelCall:
        """Price one model call and add it to the ledger. Saved when the caller commits."""
        # Step 1: look up today's price for this model (None if it has none).
        price = price_for(self.settings, model)
        # Step 2: write the row, with the price copied onto it.
        # (Copying the price means later price changes do not rewrite history.)
        row = ModelCall(
            created_at=created_at or utcnow(), task_id=task_id, task_type=task_type, agent=agent,
            purpose=purpose, tier=tier, provider=provider, model=model, config=config_name(self.settings),
            input_tokens=input_tokens, output_tokens=output_tokens,
            input_price=None if price is None else price.input,
            output_price=None if price is None else price.output,
            cost_usd=price_call(price, input_tokens, output_tokens),
        )
        # Queue the row and send it to the database.
        self.session.add(row)
        self.session.flush()
        # Return the new row.
        return row

    # --- reading ------------------------------------------------------------------

    # How much has one task cost so far?
    def task_cost(self, task_id: str) -> float:
        """Dollars spent so far on one task (unpriced calls count as 0)."""
        # SUM of cost for this task. "coalesce(..., 0.0)" gives 0 when there are no rows.
        total = self.session.execute(
            select(func.coalesce(func.sum(ModelCall.cost_usd), 0.0)).where(ModelCall.task_id == task_id)
        ).scalar_one()
        # Return it as a decimal number.
        return float(total)

    # Read rows back, optionally filtered by tasks and/or a time window.
    def calls(self, *, task_ids: Iterable[str] | None = None, since: datetime | None = None,
              until: datetime | None = None) -> list[ModelCall]:
        """Ledger rows, oldest first: for some tasks, and/or between two times."""
        # Start with "all rows, in order".
        stmt = select(ModelCall).order_by(ModelCall.id)
        # Only these tasks, if given.
        if task_ids is not None:
            stmt = stmt.where(ModelCall.task_id.in_(list(task_ids)))
        # Only from this time on, if given.
        if since is not None:
            stmt = stmt.where(ModelCall.created_at >= since)
        # Only before this time, if given.
        if until is not None:
            stmt = stmt.where(ModelCall.created_at < until)
        # Run the question and return a list.
        return list(self.session.execute(stmt).scalars())


# Add up a set of rows, overall or in groups (by agent, by model...).
def totals(rows: Iterable[ModelCall], by: str | None = None) -> Any:
    """Add up calls, tokens and dollars, overall or grouped by one column.

        totals(rows)              -> {"calls": 12, "input_tokens": ..., "cost_usd": 0.031, "unpriced_calls": 0}
        totals(rows, by="agent")  -> {"responder": {...}, "collections": {...}}
    """
    # A fresh, all-zero running total.
    def empty() -> dict[str, Any]:
        return {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "unpriced_calls": 0}

    # Add one row into a running total.
    def add(bucket: dict[str, Any], row: ModelCall) -> None:
        # One more call.
        bucket["calls"] += 1
        # Add its tokens.
        bucket["input_tokens"] += row.input_tokens
        bucket["output_tokens"] += row.output_tokens
        # No price known?
        if row.cost_usd is None:
            bucket["unpriced_calls"] += 1  # counted, but adds nothing to the bill
        else:
            # Add its cost.
            bucket["cost_usd"] += row.cost_usd

    # No grouping: one overall total.
    if by is None:
        overall = empty()
        for row in rows:
            add(overall, row)
        return overall
    # Grouping: one total per value of the chosen column (e.g. per agent).
    groups: dict[str, dict[str, Any]] = defaultdict(empty)
    for row in rows:
        add(groups[str(getattr(row, by))], row)
    # Dearest first, so the report shows where the money goes at a glance.
    return dict(sorted(groups.items(), key=lambda kv: (-kv[1]["cost_usd"], kv[0])))
