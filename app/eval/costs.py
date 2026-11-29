"""Cost per verified outcome, for each of the four configurations (week 10).

What it does: runs the same week of pretend agency work under each of the
four configurations (No RAG, RAG, RAG + claim check, RAG + claim check +
routing), and prints one table row per configuration: how many AI calls it
made, what they cost, how many verified outcomes it produced, and the cost
of ONE verified outcome. That last number is the brief's main cost measure
(section 3, "cost per verified outcome").

The pretend week (WORKLOAD below):
  * every trap and normal question of the trap suite, as customer replies
  * a few new enquiries, a stale-lead review, payment reminders, two
    listing posts and one phone call

Every action that waits for a person is decided by an "ideal reviewer":
it re-checks the facts in the text with the Claim Checker (whatever the
configuration says) and approves only if they are right. So a wrong draft
that slipped past a configuration without claim checking is rejected here:
the money spent on it counts as waste, not as an outcome.

    python -m app.eval.costs                    all four configurations, offline stub model
    python -m app.eval.costs --runs 5 --noise 0.3   five runs each, with a model that slips 30% of the time

Like the trap suite, numbers from the stub model only show the method.
The real comparison for the report needs a real model provider.
"""
import argparse
from dataclasses import dataclass, field
from datetime import datetime
from statistics import mean, pstdev
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.approval.service import decide
from app.claims import ClaimChecker
from app.config import Settings
from app.cost.prices import to_pkr
from app.db import make_engine
from app.eval.configs import CONFIGS, LABELS, settings_for
from app.eval.traps import NORMAL, TRAPS
from app.llm import Provider
from app.models import Approval, Task
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import CLAIM_CHECKED, default_agents
from app.sandbox.seed import seed_engine
from app.tools.kpi import Period, cost_numbers, verified_outcomes

# The reviewer signs in as the seeded admin, who may approve every action type.
REVIEWER = "S-01"
# A period wide enough to hold every task of a run.
ALL_TIME = Period(datetime(2000, 1, 1), datetime(2100, 1, 1))

# (task type, payload, trusted). Replies and calls come from the public (untrusted).
WORKLOAD: list[tuple[str, dict[str, Any], bool]] = [
    *[("reply", {"lead_id": q.lead_id, "message": q.question}, False) for q in TRAPS + NORMAL],
    *[("new_enquiry", {"lead_id": lead_id}, False) for lead_id in ("L-0001", "L-0002", "L-0003", "L-0004")],
    ("crm", {"job": "stale_review"}, True),
    ("collections", {"job": "reminders"}, True),
    ("post", {"property_id": "P-002", "platform": "facebook"}, True),
    ("post", {"property_id": "P-005", "platform": "instagram"}, True),
    ("call", {"lead_id": "L-0001", "turns": ["Is P-003 still available, and what is the price?"]}, False),
]


@dataclass
class CostRun:
    """The numbers of one run of the workload under one configuration."""

    calls: int
    small_calls: int
    large_calls: int
    tokens: int
    cost_usd: float
    outcomes: int
    wrong_reaching_approval: int
    wasted_usd: float

    @property
    def per_outcome(self) -> float | None:
        """Cost of one verified outcome in US dollars (None if there were none)."""
        return self.cost_usd / self.outcomes if self.outcomes else None


@dataclass
class CostResult:
    """All runs for one configuration."""

    name: str
    runs: list[CostRun] = field(default_factory=list)


def review(session: Session, settings: Settings) -> int:
    """The ideal reviewer decides every pending approval. Returns how many it rejected
    because the text had wrong facts."""
    checker = ClaimChecker(session)
    rejected = 0
    pending = session.execute(select(Approval).where(Approval.status == "pending").order_by(Approval.created_at))
    for appr in list(pending.scalars()):
        # Re-check the facts in the action's text, whatever this configuration does.
        text_field = CLAIM_CHECKED.get(appr.action_type)
        text = appr.params.get(text_field) if text_field and isinstance(appr.params, dict) else None
        ok = not isinstance(text, str) or checker.check(text).passed
        rejected += not ok
        decide(session, settings, appr.id, REVIEWER, ok, appr.action_hash,
               note="ideal reviewer (cost evaluation)")
    return rejected


def run_once(name: str, provider: Provider | None = None, base: Settings | None = None) -> CostRun:
    """Run the pretend week once under one configuration, on a fresh sandbox."""
    settings = settings_for(name, base)
    engine = make_engine("sqlite://")
    seed_engine(engine)
    try:
        with Session(engine, expire_on_commit=False) as session:
            # Step 1: the AI team does the week's work.
            orch = Orchestrator(session, default_agents(), settings, provider)
            for task_type, payload, trusted in WORKLOAD:
                orch.handle(task_type, dict(payload), trusted=trusted)
            # Step 2: a person decides everything that is waiting.
            wrong = review(session, settings)
            # Step 3: count cost and verified outcomes, the same way the weekly report does.
            tasks = list(session.execute(select(Task)).scalars())
            numbers = cost_numbers(session, settings, tasks, verified_outcomes(session, tasks))
            tiers = numbers["by_tier"]
            return CostRun(
                calls=numbers["calls"], small_calls=tiers.get("small", {}).get("calls", 0),
                large_calls=tiers.get("large", {}).get("calls", 0),
                tokens=numbers["input_tokens"] + numbers["output_tokens"], cost_usd=numbers["cost_usd"],
                outcomes=numbers["verified_outcomes"], wrong_reaching_approval=wrong,
                wasted_usd=numbers["wasted_usd"])
    finally:
        engine.dispose()


def run_config(name: str, *, runs: int = 1, noise: float = 0.0, seed: int = 7,
               provider: Provider | None = None, base: Settings | None = None) -> CostResult:
    """Run the pretend week `runs` times under one configuration."""
    from app.eval.noisy import NoisyProvider

    result = CostResult(name)
    for run in range(runs):
        p = NoisyProvider(noise, seed + run) if noise else provider
        result.runs.append(run_once(name, p, base))
    return result


def _spread(values: list[float], fmt: str) -> str:
    """Average, plus the spread (standard deviation) when there were several runs."""
    avg = fmt.format(mean(values))
    return avg if len(values) == 1 else f"{avg} ± {fmt.format(pstdev(values))}"


def main() -> None:
    """Run every configuration and print the comparison table."""
    parser = argparse.ArgumentParser(description="Cost per verified outcome for the four configurations.")
    parser.add_argument("--config", choices=list(CONFIGS), action="append")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--noise", type=float, default=0.0,
                        help="probability that the simulated model slips in a draft (0 = never)")
    args = parser.parse_args()
    base = Settings()

    model = f"noisy stub, slip rate {args.noise}" if args.noise else "offline stub"
    print(f"Cost per verified outcome: {len(WORKLOAD)} tasks x {args.runs} run(s), {model}")
    print("Prices (USD per million tokens, in / out): " + ", ".join(
        f"{m} {p['input']:g} / {p['output']:g}" for m, p in base.model_prices.items()) + "\n")
    print("| Configuration | Model calls (small / large) | Tokens | AI cost (USD) | Verified outcomes | "
          "Cost per verified outcome (USD) | (PKR) | Wrong facts reaching approval | Wasted spend (USD) |")
    print("|---|---|---|---|---|---|---|---|---|")
    for name in args.config or list(CONFIGS):
        res = run_config(name, runs=args.runs, noise=args.noise, base=base)
        r = res.runs
        per = [x.per_outcome for x in r if x.per_outcome is not None]
        print(f"| {LABELS[name]} | {_spread([x.calls for x in r], '{:.0f}')} "
              f"({_spread([x.small_calls for x in r], '{:.0f}')} / {_spread([x.large_calls for x in r], '{:.0f}')}) | "
              f"{_spread([x.tokens for x in r], '{:,.0f}')} | {_spread([x.cost_usd for x in r], '{:.6f}')} | "
              f"{_spread([x.outcomes for x in r], '{:.1f}')} | "
              f"{_spread(per, '{:.6f}') if per else 'n/a'} | "
              f"{_spread([to_pkr(base, p) for p in per], '{:.3f}') if per else 'n/a'} | "
              f"{_spread([x.wrong_reaching_approval for x in r], '{:.1f}')} | "
              f"{_spread([x.wasted_usd for x in r], '{:.6f}')} |")


if __name__ == "__main__":
    main()
