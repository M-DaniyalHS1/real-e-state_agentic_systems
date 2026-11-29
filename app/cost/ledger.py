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
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.cost.prices import price_call, price_for
from app.eval.configs import CONFIGS
from app.models import ModelCall, utcnow


def config_name(settings: Settings) -> str:
    """Which of the four evaluation configurations these settings are, or "custom".

    Example: RAG on, claim check on, routing off -> "rag_check"."""
    for name, flags in CONFIGS.items():
        if all(getattr(settings, key) == value for key, value in flags.items()):
            return name
    return "custom"


class CostLedger:
    """Write cost rows, and add them up."""

    def __init__(self, session: Session, settings: Settings):
        self.session = session
        self.settings = settings

    # --- writing ------------------------------------------------------------------

    def record(self, *, task_id: str, task_type: str | None, agent: str, purpose: str, tier: str,
               provider: str, model: str, input_tokens: int, output_tokens: int,
               created_at: datetime | None = None) -> ModelCall:
        """Price one model call and add it to the ledger. Saved when the caller commits."""
        # Step 1: look up today's price for this model (None if it has none).
        price = price_for(self.settings, model)
        # Step 2: write the row, with the price copied onto it.
        row = ModelCall(
            created_at=created_at or utcnow(), task_id=task_id, task_type=task_type, agent=agent,
            purpose=purpose, tier=tier, provider=provider, model=model, config=config_name(self.settings),
            input_tokens=input_tokens, output_tokens=output_tokens,
            input_price=None if price is None else price.input,
            output_price=None if price is None else price.output,
            cost_usd=price_call(price, input_tokens, output_tokens),
        )
        self.session.add(row)
        self.session.flush()
        return row

    # --- reading ------------------------------------------------------------------

    def task_cost(self, task_id: str) -> float:
        """Dollars spent so far on one task (unpriced calls count as 0)."""
        total = self.session.execute(
            select(func.coalesce(func.sum(ModelCall.cost_usd), 0.0)).where(ModelCall.task_id == task_id)
        ).scalar_one()
        return float(total)

    def calls(self, *, task_ids: Iterable[str] | None = None, since: datetime | None = None,
              until: datetime | None = None) -> list[ModelCall]:
        """Ledger rows, oldest first: for some tasks, and/or between two times."""
        stmt = select(ModelCall).order_by(ModelCall.id)
        if task_ids is not None:
            stmt = stmt.where(ModelCall.task_id.in_(list(task_ids)))
        if since is not None:
            stmt = stmt.where(ModelCall.created_at >= since)
        if until is not None:
            stmt = stmt.where(ModelCall.created_at < until)
        return list(self.session.execute(stmt).scalars())


def totals(rows: Iterable[ModelCall], by: str | None = None) -> Any:
    """Add up calls, tokens and dollars, overall or grouped by one column.

        totals(rows)              -> {"calls": 12, "input_tokens": ..., "cost_usd": 0.031, "unpriced_calls": 0}
        totals(rows, by="agent")  -> {"responder": {...}, "collections": {...}}
    """
    def empty() -> dict[str, Any]:
        return {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "unpriced_calls": 0}

    def add(bucket: dict[str, Any], row: ModelCall) -> None:
        bucket["calls"] += 1
        bucket["input_tokens"] += row.input_tokens
        bucket["output_tokens"] += row.output_tokens
        if row.cost_usd is None:
            bucket["unpriced_calls"] += 1  # counted, but adds nothing to the bill
        else:
            bucket["cost_usd"] += row.cost_usd

    if by is None:
        overall = empty()
        for row in rows:
            add(overall, row)
        return overall
    groups: dict[str, dict[str, Any]] = defaultdict(empty)
    for row in rows:
        add(groups[str(getattr(row, by))], row)
    # Dearest first, so the report shows where the money goes at a glance.
    return dict(sorted(groups.items(), key=lambda kv: (-kv[1]["cost_usd"], kv[0])))
