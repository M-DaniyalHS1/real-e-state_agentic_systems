"""All the project's settings (the "control panel") in one place.

What it does: lists every setting the app uses, with a sensible default, for
example the database address, the lead score needed to count as "hot", or how
long a manager has to approve a WhatsApp reply.

Why: so nothing is hard-coded in the other files. To change a setting without
touching code, set an environment variable that starts with GAT_. For example
GAT_HOT_THRESHOLD=80 makes it harder for a lead to be called "hot". A .env
file in the project folder works too.
"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Every setting, with its default. Each one can be replaced by a GAT_ variable."""

    model_config = SettingsConfigDict(env_prefix="GAT_", env_file=".env", extra="ignore")

    # Where the database lives. Tests swap this for a throwaway SQLite database.
    database_url: str = "postgresql+psycopg://gat:gat@localhost:5432/gat"

    # Model client. "stub" is deterministic and needs no API key.
    model_provider: str = "stub"
    model_small: str = "stub-small"  # routing / extraction tier
    model_large: str = "stub-large"  # drafting tier

    # Lead scoring thresholds (0-100). A lead scoring 70 or more is "hot"
    # (call them today), 40-69 is "warm", below 40 is "cold".
    hot_threshold: int = 70
    warm_threshold: int = 40

    # --- Approval gate (weeks 3-4) -------------------------------------------
    # Secret for the HMAC that binds an approval to the exact action, and for
    # signing approval-queue login sessions. Change it outside development.
    secret_key: str = "dev-insecure-change-me"

    # Minutes a held action waits for a human before it expires (and is
    # therefore denied). Keys are action types; anything missing falls back to
    # approval_default_timeout_minutes. Override as JSON, e.g.
    #   GAT_APPROVAL_TIMEOUTS='{"send_reply": 15}'
    approval_timeouts: dict[str, int] = {}
    approval_default_timeout_minutes: int = 60
    # Roles that may approve each action type. Overrides the catalogue
    # defaults in app/approval/catalog.py, e.g.
    #   GAT_APPROVAL_ROLES='{"publish_post": ["admin"]}'
    approval_roles: dict[str, list[str]] = {}
    # After approval, the action must be carried out within this window.
    approval_use_window_minutes: int = 15
    # Runs that read untrusted content: only these roles may approve them.
    untrusted_approver_roles: list[str] = ["admin", "sales_manager"]

    # Money rules (PKR). Refunds above the admin threshold need an admin;
    # refunds above the hard cap are refused outright.
    refund_admin_threshold_pkr: int = 100_000
    refund_hard_cap_pkr: int = 1_000_000

    # Viewings inside these hours are booked without a human. Days are
    # 0=Monday .. 6=Sunday, hours are local to agency_timezone, [start, end).
    agency_timezone: str = "Asia/Karachi"
    business_days: list[int] = [0, 1, 2, 3, 4, 5]
    business_hour_start: int = 10
    business_hour_end: int = 19

    # Scheduled job that expires approvals nobody decided.
    approval_sweeper_enabled: bool = True
    approval_sweep_interval_seconds: int = 30

    # Approval queue web page. Every seeded staff member gets this password
    # in the sandbox. Sessions last this many hours.
    demo_password: str = "demo1234"
    session_hours: int = 8

    # --- Grounded replies (weeks 5-6) ----------------------------------------
    # The four evaluation configurations of the brief are combinations of
    # these flags (see app/eval/configs.py):
    #   no_rag            rag_enabled=false claim_check_enabled=false model_routing_enabled=false
    #   rag               rag_enabled=true  claim_check_enabled=false model_routing_enabled=false
    #   rag_check         rag_enabled=true  claim_check_enabled=true  model_routing_enabled=false
    #   rag_check_routing rag_enabled=true  claim_check_enabled=true  model_routing_enabled=true
    # The last one is the default.
    # RAG: the Responder drafts from listing data tools and the knowledge base.
    # Off, the model gets only the customer's message.
    rag_enabled: bool = True
    # Claim Checker: prices, sizes, availability and amenities in every
    # outgoing draft are compared by exact match with the data tools before
    # the draft may reach the approval gate. A failed check blocks the draft.
    claim_check_enabled: bool = True
    # Model routing: the small tier classifies the question and drafts
    # FAQ-only replies; the large tier drafts replies about listings. Off,
    # every Responder call uses the large tier.
    model_routing_enabled: bool = True

    # Embeddings for FAQ and policy retrieval. "local" is a deterministic
    # hashing embedder that needs no API key (tests, CI, offline demos).
    embedding_provider: str = "local"
    embedding_dim: int = 512
    # Knowledge chunks below this cosine similarity are not used. A message
    # about listings only gets agency knowledge it clearly asks about, so it
    # has a higher bar.
    retrieval_min_score: float = 0.25
    retrieval_min_score_listing: float = 0.45
    retrieval_top_k: int = 2


    # --- Core agents (weeks 7-9) ---------------------------------------------
    # Appointment: a viewing lasts this long. The agent offers this many free
    # slots, looking this many days ahead, and never a slot starting sooner
    # than viewing_min_notice_hours from now. Reminders go out for viewings
    # starting within reminder_window_hours.
    viewing_minutes: int = 60
    viewing_slots_offered: int = 3
    viewing_search_days: int = 5
    viewing_min_notice_hours: int = 2
    reminder_window_hours: int = 24

    # CRM: a lead nobody has contacted for this many days is "stale". One
    # review drafts at most followup_batch_limit reactivation messages, so a
    # bug can never spam the whole lead list.
    stale_after_days: int = 14
    followup_batch_limit: int = 5

    # Content: the platforms the agency posts on.
    post_platforms: list[str] = ["facebook", "instagram", "zameen", "olx"]

    # Collections: payment reminders go out for amounts due within this many
    # days, and for anything already overdue.
    collections_window_days: int = 7

    # Voice: longest hand-over note the agent may leave for a staff member.
    handover_summary_max_chars: int = 500

    # --- Cost and reporting (week 10) ----------------------------------------
    # Price of each model, in US dollars per ONE MILLION tokens, separately
    # for what we send ("input") and what comes back ("output"). Every model
    # call is priced with this table and written to the cost ledger.
    #
    # The two stub models are offline and really cost nothing. They are
    # given PLACEHOLDER prices shaped like a typical cheap model and a typical
    # strong model (the strong one about 12 times dearer), so the report and
    # the four-way comparison show realistic differences. When a real
    # provider is chosen, add its model names and published prices, e.g.
    #   GAT_MODEL_PRICES='{"my-small-model": {"input": 0.8, "output": 4}, "my-large-model": {"input": 3, "output": 15}}'
    # (Setting the variable replaces the whole table.) A model missing from
    # the table is still logged, but its cost shows as "unpriced".
    model_prices: dict[str, dict[str, float]] = {
        "stub-small": {"input": 0.25, "output": 1.25},
        "stub-large": {"input": 3.00, "output": 15.00},
    }
    # Exchange rate used to show costs in Pakistani rupees as well.
    usd_to_pkr: float = 280.0
    # Optional spending cap for ONE task, in US dollars. Once a task has
    # spent this much, its next model call is refused and the task fails,
    # so a stuck agent cannot run up a bill. Empty (None) means no cap.
    task_budget_usd: float | None = None
    # Human time: roughly how many minutes a member of staff spends on one
    # approval decision, and on one hand-over call back. Used only to
    # estimate "human time" in the weekly report.
    review_minutes_per_approval: float = 2.0
    minutes_per_callback: float = 5.0


@lru_cache  # read the settings once, then reuse the same copy everywhere
def get_settings() -> Settings:
    """Return the app's settings (built the first time, then remembered)."""
    return Settings()
