from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    """Runtime configuration. Secrets live only here — never in the web app
    and never in the browser (spec: security boundaries)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str | None = None
    runtime_token_public_key: str | None = None

    nvidia_api_key: str | None = None
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_model: str = "nvidia/nemotron-3-ultra-550b-a55b"
    fallback_model: str | None = None
    model_request_budget_seconds: float = Field(default=300, gt=0, le=600)
    max_active_runs: int = Field(default=8, ge=1, le=100)
    max_active_runs_per_workspace: int = Field(default=2, ge=1)
    hosted_model_rates: dict[str, dict[str, int]] = Field(default_factory=dict)
    hosted_run_budget_microusd: int = Field(default=0, ge=0)
    hosted_workspace_month_budget_microusd: int = Field(default=0, ge=0)
    hosted_global_month_budget_microusd: int = Field(default=0, ge=0)
    provider_routes: list[dict] = Field(default_factory=list)
    hosted_provider_keys: dict[str, str] = Field(default_factory=dict, repr=False)
    legacy_inference_enabled: bool = False
    byok_enabled: bool = False
    byok_daily_limit: int = Field(default=30, ge=1, le=300)
    byok_keyring: dict[str, str] = Field(default_factory=dict, repr=False)
    byok_key_version: str = "v1"

    redis_url: str | None = None
    allowed_origin: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
