"""Runtime configuration, read from environment variables (or a .env file)."""
from __future__ import annotations

from datetime import date, datetime, timezone
from functools import lru_cache
from typing import Literal, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Operations day -------------------------------------------------
    # The schedule is generated for this date (UTC). Defaults to today so that
    # live weather events line up with the simulated schedule.
    ops_date: Optional[date] = None
    seed: int = 42

    # --- LLM provider ---------------------------------------------------
    # "none"   -> rule-based reasoning only (no key needed, always works)
    # "gemini" -> Google AI Studio key (GEMINI_API_KEY)
    # "openai_compat" -> any OpenAI-compatible endpoint: Groq, OpenRouter,
    #                    Cerebras, local Ollama (/v1), etc.
    llm_provider: Literal["none", "gemini", "openai_compat"] = "none"
    llm_timeout_s: float = 25.0
    llm_max_retries: int = 1
    # Circuit breaker: after N consecutive failures, skip the LLM for a cool-down.
    llm_breaker_threshold: int = 3
    llm_breaker_cooldown_s: float = 60.0

    gemini_api_key: Optional[str] = None
    gemini_model: str = "gemini-2.5-flash"

    openai_compat_base_url: str = "https://api.groq.com/openai/v1"
    openai_compat_api_key: Optional[str] = None
    openai_compat_model: str = "llama-3.3-70b-versatile"

    # --- Live feeds -----------------------------------------------------
    enable_live_weather: bool = False
    weather_poll_interval_s: int = 600

    # --- Orchestration policy -------------------------------------------
    genuine_threshold: float = 0.60       # detection confidence needed to open an incident
    watch_timeout_s: int = 90             # uncorroborated WATCH incidents are dismissed after this
    approval_escalation_s: int = 120      # escalate P1/P2 incidents awaiting approval after this
    task_ack_timeout_s: int = 180         # escalate unacknowledged staff tasks after this

    db_path: str = "orchestrator.db"

    def resolved_ops_date(self) -> date:
        return self.ops_date or datetime.now(timezone.utc).date()


@lru_cache
def get_settings() -> Settings:
    return Settings()
