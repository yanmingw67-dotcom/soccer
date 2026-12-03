from pathlib import Path
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.app.ingest.contracts import Contract, Namespace


class ResearchBatch(Contract):
    jobs: dict[UUID, str] = Field(min_length=1, max_length=50)
    calls: int = Field(gt=0)
    tokens: int = Field(gt=0)
    cost_micros: int = Field(gt=0)

    @model_validator(mode="after")
    def unique_jobs(self) -> Self:
        if any(not value.strip() for value in self.jobs.values()) or (
            len(set(self.jobs.values())) != len(self.jobs)
        ):
            raise ValueError("Batch requires distinct nonempty job keys")
        return self


class P3Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FRA_P3_", hide_input_in_errors=True, env_ignore_empty=True,
    )

    namespace: Namespace = Namespace.REAL
    web_token: SecretStr | None = Field(default=None, min_length=32)
    origin: str = "http://127.0.0.1:4173"
    queue_limit: int = Field(default=200, ge=1, le=500)
    buffer_minutes: int = Field(default=5, ge=1, le=60)
    lease_seconds: int = Field(default=180, ge=20, le=900)
    receipts: Path = Path("docs/sources/p2-public-push-receipts.json")
    code_commit: str = Field(default="0" * 40, pattern=r"^[a-f0-9]{40}$")
    predictor_url: str = "http://p3-predictor:8001/predict"
    model_enabled: bool = False
    structured_repair_enabled: bool = False
    research_batch: ResearchBatch | None = None
    model_protocol: Literal["openai-compatible", "deepseek"] = "openai-compatible"
    deepseek_thinking: bool = False
    deepseek_input_micros_per_million: int = Field(default=0, ge=0)
    deepseek_output_micros_per_million: int = Field(default=0, ge=0)
    model_id: str = Field(default="", max_length=120)
    model_host: str = ""
    model_url: str = ""
    model_proxy: str | None = None
    model_key: SecretStr | None = None
    model_approval: str = ""
    model_timeout: float = Field(default=12, gt=0, le=30)
    max_input_tokens: int = Field(default=6000, ge=300, le=16000)
    max_output_tokens: int = Field(default=750, ge=50, le=1000)
    daily_tokens: int = Field(default=0, ge=0)
    daily_calls: int = Field(default=0, ge=0)
    daily_cost_micros: int = Field(default=0, ge=0)
    call_cost_micros: int = Field(default=0, ge=0)
    scheduled: bool = False
    scheduled_hour: int = Field(default=20, ge=0, le=23)
    scheduled_minute: int = Field(default=30, ge=0, le=59)
    scheduled_hours_ahead: int = Field(default=24, ge=1, le=48)
    football_data_key: SecretStr | None = None
    football_data_daily_requests: int = Field(default=0, ge=0, le=10000)
    api_football_key: SecretStr | None = None
    api_football_daily_requests: int = Field(default=0, ge=0, le=10000)
    feeds_file: Path | None = None
    live_mappings_file: Path | None = None
    source_key: str = ""
    source_url: str = ""
    source_host: str = ""
    source_token: SecretStr | None = None
    source_min_interval: int = Field(default=300, ge=60, le=86400)
    source_refresh_enabled: bool = False
