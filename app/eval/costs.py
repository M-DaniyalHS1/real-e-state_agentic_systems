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
# argparse reads options typed on the command line (--runs, --noise...).
import argparse
# dataclass = a simple box of named values; field = give a value a default.
from dataclasses import dataclass, field
# datetime = a date and time.
from datetime import datetime
# mean = average; pstdev = how spread out the numbers are.
from statistics import mean, pstdev
# Any = any type.
from typing import Any

# select builds database questions.
from sqlalchemy import select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# decide() records a human's approve/reject decision.
from app.approval.service import decide
# The fact checker.
from app.claims import ClaimChecker
# The settings.
from app.config import Settings
# Dollars to rupees.
from app.cost.prices import to_pkr
# Makes a database connection.
from app.db import make_engine
# The four set-ups, their printed names, and a way to switch to one.
from app.eval.configs import CONFIGS, LABELS, settings_for
# The trick questions and the normal questions.
from app.eval.traps import NORMAL, TRAPS
# The shape every AI connector has.
from app.llm import Provider
# Approval = approval requests; Task = jobs.
from app.models import Approval, Task
# The orchestrator.
from app.orchestrator import Orchestrator
# CLAIM_CHECKED says which text field of each action is fact-checked.
from app.orchestrator.orchestrator import CLAIM_CHECKED, customer_text, default_agents
# Fills a database with the pretend agency.
from app.sandbox.seed import seed_engine
# The same counting code the weekly report uses.
from app.tools.kpi import Period, cost_numbers, verified_outcomes

# The reviewer signs in as the seeded admin, who may approve every action type.
REVIEWER = "S-01"
# A period wide enough to hold every task of a run.
ALL_TIME = Period(datetime(2000, 1, 1), datetime(2100, 1, 1))

# (task type, payload, trusted). Replies and calls come from the public (untrusted).
# EDIT HERE to change the pretend week of work.
WORKLOAD: list[tuple[str, dict[str, Any], bool]] = [
    # Every trick question and normal question, as a customer reply.
    *[("reply", {"lead_id": q.lead_id, "message": q.question}, False) for q in TRAPS + NORMAL],
    # Four new enquiries.
    *[("new_enquiry", {"lead_id": lead_id}, False) for lead_id in ("L-0001", "L-0002", "L-0003", "L-0004")],
    # One quiet-lead review, one round of payment reminders, two posts and a phone call.
    ("crm", {"job": "stale_review"}, True),
    ("collections", {"job": "reminders"}, True),
    ("post", {"property_id": "P-002", "platform": "facebook"}, True),
    ("post", {"property_id": "P-005", "platform": "instagram"}, True),
    ("call", {"lead_id": "L-0001", "turns": ["Is P-003 still available, and what is the price?"]}, False),
]


@dataclass
class CostRun:
    """The numbers of one run of the workload under one configuration."""

    # Number of AI calls (all, then small-model and large-model).
    calls: int
    small_calls: int
    large_calls: int
    # Total tokens used, and what they cost in dollars.
    tokens: int
    cost_usd: float
    # Verified outcomes (useful things that really happened).
    outcomes: int
    # Drafts with wrong facts that reached a human, and dollars spent on work that was thrown away.
    wrong_reaching_approval: int
    wasted_usd: float

    # Read as run.per_outcome (no brackets).
    @property
    def per_outcome(self) -> float | None:
        """Cost of one verified outcome in US dollars (None if there were none)."""
        # Total cost divided by number of outcomes; None if there were no outcomes.
        return self.cost_usd / self.outcomes if self.outcomes else None


@dataclass
class CostResult:
    """All runs for one configuration."""

    # The set-up's name, e.g. "rag_check".
    name: str
    # One CostRun per repetition.
    runs: list[CostRun] = field(default_factory=list)


# The pretend perfect reviewer: approves only drafts whose facts are right.
def review(session: Session, settings: Settings) -> int:
    """The ideal reviewer decides every pending approval. Returns how many it rejected
    because the text had wrong facts."""
    # The fact checker.
    checker = ClaimChecker(session)
    # How many drafts were rejected for wrong facts.
    rejected = 0
    # Every approval still waiting, oldest first.
    pending = session.execute(select(Approval).where(Approval.status == "pending").order_by(Approval.created_at))
    # Decide each one.
    for appr in list(pending.scalars()):
        # Re-check the facts in the action's text, whatever this configuration does.
        # Which field holds the text to check (e.g. "message"), if any.
        text_field = CLAIM_CHECKED.get(appr.action_type)
        # The text itself.
        text = appr.params.get(text_field) if text_field and isinstance(appr.params, dict) else None
        # Approve if there is no text to check, or the text passes the check.
        # The customer's own words go along, the same way the orchestrator does it.
        said = customer_text(session, appr.task_id, appr.params if isinstance(appr.params, dict) else {})
        ok = not isinstance(text, str) or checker.check(text, customer_text=said).passed
        # Count a rejection (True counts as 1).
        rejected += not ok
        # Record the decision as admin S-01.
        decide(session, settings, appr.id, REVIEWER, ok, appr.action_hash,
               note="ideal reviewer (cost evaluation)")
    # How many were rejected.
    return rejected


# Run the pretend week once, for one set-up.
def run_once(name: str, provider: Provider | None = None, base: Settings | None = None) -> CostRun:
    """Run the pretend week once under one configuration, on a fresh sandbox."""
    # Settings with this set-up's switches.
    settings = settings_for(name, base)
    # A fresh, throwaway database...
    engine = make_engine("sqlite://")
    # ...filled with the pretend agency.
    seed_engine(engine)
    try:
        # Open a session.
        with Session(engine, expire_on_commit=False) as session:
            # Step 1: the AI team does the week's work.
            # The real agents, with this set-up and AI connector.
            orch = Orchestrator(session, default_agents(), settings, provider)
            # Run every task of the week.
            for task_type, payload, trusted in WORKLOAD:
                orch.handle(task_type, dict(payload), trusted=trusted)
            # Step 2: a person decides everything that is waiting.
            wrong = review(session, settings)
            # Step 3: count cost and verified outcomes, the same way the weekly report does.
            # All tasks that were run.
            tasks = list(session.execute(select(Task)).scalars())
            # Count cost and outcomes.
            numbers = cost_numbers(session, settings, tasks, verified_outcomes(session, tasks))
            # Cost split by small/large model.
            tiers = numbers["by_tier"]
            # Pack the numbers into a CostRun.
            return CostRun(
                calls=numbers["calls"], small_calls=tiers.get("small", {}).get("calls", 0),
                large_calls=tiers.get("large", {}).get("calls", 0),
                tokens=numbers["input_tokens"] + numbers["output_tokens"], cost_usd=numbers["cost_usd"],
                outcomes=numbers["verified_outcomes"], wrong_reaching_approval=wrong,
                wasted_usd=numbers["wasted_usd"])
    # Always close the throwaway database, even after an error.
    finally:
        engine.dispose()


# Run one set-up several times (e.g. with different random mistakes).
def run_config(name: str, *, runs: int = 1, noise: float = 0.0, seed: int = 7,
               provider: Provider | None = None, base: Settings | None = None) -> CostResult:
    """Run the pretend week `runs` times under one configuration."""
    from app.eval.noisy import NoisyProvider

    # Collect the runs here.
    result = CostResult(name)
    # For each repetition...
    for run in range(runs):
        # ...use the clumsy pretend AI if --noise was given (a different seed each run)...
        p = NoisyProvider(noise, seed + run) if noise else provider
        # ...run the week and keep the numbers.
        result.runs.append(run_once(name, p, base))
    return result


# Helper: format an average (with ± spread if there were several runs).
def _spread(values: list[float], fmt: str) -> str:
    """Average, plus the spread (standard deviation) when there were several runs."""
    # The average, formatted.
    avg = fmt.format(mean(values))
    # Add "± spread" only when there was more than one run.
    return avg if len(values) == 1 else f"{avg} ± {fmt.format(pstdev(values))}"


# The main program: print the comparison table.
def main() -> None:
    """Run every configuration and print the comparison table."""
    # The command-line options.
    parser = argparse.ArgumentParser(description="Cost per verified outcome for the four configurations.")
    # Run only some set-ups (can be given several times).
    parser.add_argument("--config", choices=list(CONFIGS), action="append")
    # How many times to run each set-up.
    parser.add_argument("--runs", type=int, default=1)
    # How often the pretend AI makes a mistake.
    parser.add_argument("--noise", type=float, default=0.0,
                        help="probability that the simulated model slips in a draft (0 = never)")
    # Read what the user typed.
    args = parser.parse_args()
    # The normal settings.
    base = Settings()

    # Describe which pretend AI is used.
    model = f"noisy stub, slip rate {args.noise}" if args.noise else "offline stub"
    # Print a heading, the prices used, and the table header (Markdown table format).
    print(f"Cost per verified outcome: {len(WORKLOAD)} tasks x {args.runs} run(s), {model}")
    print("Prices (USD per million tokens, in / out): " + ", ".join(
        f"{m} {p['input']:g} / {p['output']:g}" for m, p in base.model_prices.items()) + "\n")
    print("| Configuration | Model calls (small / large) | Tokens | AI cost (USD) | Verified outcomes | "
          "Cost per verified outcome (USD) | (PKR) | Wrong facts reaching approval | Wasted spend (USD) |")
    print("|---|---|---|---|---|---|---|---|---|")
    # One table row per set-up.
    for name in args.config or list(CONFIGS):
        # Run it.
        res = run_config(name, runs=args.runs, noise=args.noise, base=base)
        # Short name for the list of runs.
        r = res.runs
        # Cost per outcome of each run (skipping runs with no outcomes).
        per = [x.per_outcome for x in r if x.per_outcome is not None]
        # Print the row: calls, tokens, cost, outcomes, cost per outcome (USD and PKR), wrong facts, waste.
        print(f"| {LABELS[name]} | {_spread([x.calls for x in r], '{:.0f}')} "
              f"({_spread([x.small_calls for x in r], '{:.0f}')} / {_spread([x.large_calls for x in r], '{:.0f}')}) | "
              f"{_spread([x.tokens for x in r], '{:,.0f}')} | {_spread([x.cost_usd for x in r], '{:.6f}')} | "
              f"{_spread([x.outcomes for x in r], '{:.1f}')} | "
              f"{_spread(per, '{:.6f}') if per else 'n/a'} | "
              f"{_spread([to_pkr(base, p) for p in per], '{:.3f}') if per else 'n/a'} | "
              f"{_spread([x.wrong_reaching_approval for x in r], '{:.1f}')} | "
              f"{_spread([x.wasted_usd for x in r], '{:.6f}')} |")


# Run main() only when this file is started directly.
if __name__ == "__main__":
    main()
