"""Application settings, read from environment variables prefixed with GAT_."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GAT_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://gat:gat@localhost:5432/gat"

    # Model client. "stub" is deterministic and needs no API key.
    model_provider: str = "stub"
    model_small: str = "stub-small"  # routing / extraction tier
    model_large: str = "stub-large"  # drafting tier

    # Lead scoring thresholds (0-100).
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


@lru_cache
def get_settings() -> Settings:
    return Settings()
