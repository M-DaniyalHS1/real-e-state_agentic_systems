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


@lru_cache
def get_settings() -> Settings:
    return Settings()
