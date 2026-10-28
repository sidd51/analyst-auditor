"""All runtime settings in one typed object, loaded from env and `.env`.

Keys are optional at load time so offline work (tests, replay, `--help`)
never needs secrets. A stage that needs a key asks for it with `require_*`,
which fails with a clear message at the point of use.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]

# live: real web. record: real web, and save every response to snapshots.
# replay: serve only from snapshots and fail on a miss (CI, evals).
ToolMode = Literal["live", "record", "replay"]


class Features(BaseModel):
    """Toggles, so each defence or feature can be measured on and off.

    Override from env with a double underscore, e.g. FEATURES__QUOTE_LOCK=false.
    """

    quote_lock: bool = True
    sanitize: bool = True
    isolation: bool = True
    code_gate: bool = True
    routing: bool = False
    synthesizer: bool = True
    langfuse: bool = False


class Budgets(BaseModel):
    """Python-owned limits. The LLM never chooses these numbers."""

    initial_pages: int = Field(default=5, ge=1)
    wave_size: int = Field(default=4, ge=0)
    page_ceiling: int = Field(default=15, ge=1)
    max_planner_queries: int = Field(default=4, ge=1)
    search_results_per_query: int = Field(default=5, ge=1)
    max_model_input_tokens: int = Field(default=12_000, gt=0)
    max_model_output_tokens: int = Field(default=2_000, gt=0)
    reserved_non_evidence_tokens: int = Field(default=4_000, ge=0)

    @model_validator(mode="after")
    def check_page_limits(self) -> Budgets:
        if self.initial_pages > self.page_ceiling:
            raise ValueError("initial_pages cannot exceed page_ceiling")
        return self

    @property
    def evidence_token_budget(self) -> int:
        """Leave room for instructions, the spec and the output schema."""
        return max(
            1_000, self.max_model_input_tokens - self.reserved_non_evidence_tokens
        )


class FetchSettings(BaseModel):
    timeout_seconds: float = Field(default=15.0, gt=0)
    max_download_bytes: int = Field(default=20_000_000, gt=0)
    max_redirects: int = Field(default=5, ge=0)
    workers: int = Field(default=5, ge=1)
    # Only the local injection fixture server (P17) and tests turn this on.
    # Live runs never fetch loopback, private or link-local addresses.
    allow_private_hosts: bool = False


class RetrievalSettings(BaseModel):
    chunk_size: int = Field(default=1_200, ge=200)
    chunk_overlap: int = Field(default=200, ge=0)
    max_passages_per_source: int = Field(default=3, ge=1)
    max_selected_passages: int = Field(default=12, ge=1)

    @model_validator(mode="after")
    def check_overlap(self) -> RetrievalSettings:
        if self.chunk_overlap >= self.chunk_size // 2:
            raise ValueError("chunk_overlap must be under half of chunk_size")
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_nested_delimiter="__",
        extra="ignore",
        populate_by_name=True,
    )

    openrouter_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    # OPENROUTER_MODEL is the v1 name, accepted so one .env serves both.
    default_model: str = Field(
        default="google/gemini-2.5-flash",
        validation_alias=AliasChoices("DEFAULT_MODEL", "OPENROUTER_MODEL"),
    )

    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_max_attempts: int = Field(default=3, ge=1)
    # Used only when OpenRouter's response doesn't include the billed cost.
    # Same env names as v1.
    input_usd_per_million: float = Field(default=0.30, ge=0)
    output_usd_per_million: float = Field(default=2.50, ge=0)

    tool_mode: ToolMode = "live"
    # None means "today". Evals pin a date so "last two years" replays the same.
    as_of_date: date | None = None

    snapshot_dir: Path = ROOT / "evals" / "snapshots"
    trace_dir: Path = ROOT / "logs" / "v2"

    features: Features = Features()
    budgets: Budgets = Budgets()
    fetch: FetchSettings = FetchSettings()
    retrieval: RetrievalSettings = RetrievalSettings()

    @property
    def effective_as_of(self) -> date:
        return self.as_of_date or date.today()

    @property
    def langfuse_enabled(self) -> bool:
        """Flag on and both keys present. Otherwise tracing stays JSONL-only."""
        return bool(
            self.features.langfuse
            and self.langfuse_public_key
            and self.langfuse_secret_key
        )

    def require_openrouter_key(self) -> str:
        if self.openrouter_api_key is None or not self.openrouter_api_key.get_secret_value().strip():
            raise RuntimeError("OPENROUTER_API_KEY is missing. Add it to .env.")
        return self.openrouter_api_key.get_secret_value().strip()


def load_settings(**overrides: object) -> Settings:
    """Env and `.env`, with keyword overrides taking priority (tests, CLI flags)."""
    return Settings(**overrides)
