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
    openai_compat_model: str = "openai/gpt-oss-120b"
    # Optional: "low" makes reasoning models (e.g. gpt-oss on Groq) answer faster. Dropped automatically
    # if the provider rejects it.
    openai_compat_reasoning_effort: Optional[str] = None
    # More models on the same provider, tried in order before the backup provider. Free tiers limit
    # tokens per minute per model, so this multiplies capacity. Comma-separated.
    openai_compat_extra_models: Optional[str] = None
    # Model (same provider) that writes traveller message templates first: the heaviest AI work,
    # kept off the reasoning model's rate limit.
    comms_model: Optional[str] = None

    # Optional backup provider (any OpenAI-compatible endpoint), used on rate limits / timeouts / 5xx.
    backup_base_url: Optional[str] = None
    backup_api_key: Optional[str] = None
    backup_model: Optional[str] = None

    llm_max_concurrency: int = 3          # parallel LLM calls (keeps free tiers under their rate limits)
    llm_enrich_budget_s: float = 30.0     # max time the background AI review may take per plan

    # --- Live feeds -----------------------------------------------------
    enable_live_weather: bool = False
    weather_poll_interval_s: int = 600

    # --- Orchestration policy -------------------------------------------
    genuine_threshold: float = 0.60       # detection confidence needed to open an incident
    watch_timeout_s: int = 90             # uncorroborated WATCH incidents are dismissed after this
    approval_escalation_s: int = 120      # escalate P1/P2 incidents awaiting approval after this
    task_ack_timeout_s: int = 180         # escalate unacknowledged staff tasks after this

    # --- Persistence ----------------------------------------------------
    # PostgreSQL (e.g. Supabase): operational data is written through to the schema in db/schema.sql and
    # reloaded on restart. Use Supabase's *Session pooler* URL (IPv4); the direct db.<ref>.supabase.co host
    # is IPv6-only. If unset or unreachable, the app falls back to the local SQLite file below.
    database_url: Optional[str] = None
    db_connect_timeout_s: int = 8
    # "supabase": the network, people and all operational data live in the Supabase `public` schema.
    # "generated": the built-in demo world (offline development and unit tests).
    data_source: Literal["supabase", "generated"] = "generated"
    # How the engines treat each operator in the database: own airline, partner airline(s), rail.
    own_airline: str = "SkyLink"
    partner_airlines: str = "NorthStar Air"
    rail_operators: str = "Pennine Rail"

    def operator_map(self) -> dict[str, str]:
        m = {self.own_airline: "AX"}
        m.update({p.strip(): "PZ" for p in self.partner_airlines.split(",") if p.strip()})
        m.update({p.strip(): "RL" for p in self.rail_operators.split(",") if p.strip()})
        return m
    db_path: str = "orchestrator.db"

    # --- Authentication -------------------------------------------------
    auth_required: bool = True            # tests turn this off; the API then acts as a controller
    session_secret: Optional[str] = None  # HMAC key for session cookies; random per start if unset
    session_hours: int = 12
    cookie_secure: bool = False           # set true behind HTTPS
    demo_accounts: bool = True            # seed demo users and list them on the login screen
    demo_password: str = "demo1234"

    def resolved_ops_date(self) -> date:
        return self.ops_date or datetime.now(timezone.utc).date()


@lru_cache
def get_settings() -> Settings:
    return Settings()
