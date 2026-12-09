"""Request and response models. Response models mirror the SQL views in db/views.sql."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

Lever = Literal["model_routing", "caching", "context_size", "batch", "limits_loops", "duplicate_tools"]
FindingStatus = Literal["open", "accepted", "fixed", "dismissed"]


class Project(BaseModel):
    id: UUID
    name: str
    client: str
    created_at: datetime


class ProjectSummary(BaseModel):
    project_id: UUID
    name: str
    client: str
    spend_30d_gbp: Decimal
    tasks_30d: int
    calls_30d: int
    cost_per_task_gbp: Decimal | None
    baseline_cost_per_task_gbp: Decimal | None
    saving_30d_gbp: Decimal | None
    latest_run_id: UUID | None
    latest_pass_rate_pct: Decimal | None
    latest_avg_quality: Decimal | None
    open_findings_saving_gbp: Decimal


class SpendDaily(BaseModel):
    day: date
    spend_gbp: Decimal
    calls: int
    tasks: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    retries: int
    errors: int


class SpendByStep(BaseModel):
    step: str
    spend_gbp: Decimal
    calls: int
    input_tokens: int
    output_tokens: int
    retries: int
    share_pct: Decimal


class SpendByModel(BaseModel):
    provider: str
    model: str
    spend_gbp: Decimal
    calls: int
    input_tokens: int
    output_tokens: int


class Finding(BaseModel):
    finding_id: int
    lever: Lever
    title: str
    est_monthly_saving_gbp: Decimal
    status: FindingStatus
    created_at: datetime
    evidence_calls: int
    evidence: dict[str, Any]


class FindingStatusUpdate(BaseModel):
    status: FindingStatus


class LlmCall(BaseModel):
    id: int
    trace_id: str
    task_id: str | None
    step: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_gbp: Decimal
    latency_ms: int | None
    status: str
    is_retry: bool
    created_at: datetime


class TestRunSummary(BaseModel):
    run_id: UUID
    label: Literal["before", "after"]
    variant: str
    started_at: datetime
    finished_at: datetime | None
    tasks: int
    cost_per_task_gbp: Decimal | None
    avg_quality: Decimal | None
    pass_rate_pct: Decimal | None
    tokens_per_task: Decimal | None


class RunComparison(BaseModel):
    before: TestRunSummary
    after: TestRunSummary
    cost_change_pct: Decimal | None
    quality_change: Decimal | None


class CallIn(BaseModel):
    """One LLM call, as posted by the proxy callback. No prompt or response text."""

    project_id: UUID
    trace_id: str = Field(min_length=1, max_length=200)
    task_id: str | None = Field(default=None, max_length=200)
    step: str = Field(default="unknown", max_length=100)
    provider: str = Field(max_length=50)
    model: str = Field(max_length=100)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    cost_gbp: Decimal = Field(ge=0)
    latency_ms: int | None = Field(default=None, ge=0)
    status: Literal["ok", "error"] = "ok"
    is_retry: bool = False
    prompt_prefix_hash: str | None = Field(default=None, max_length=128)
    created_at: datetime | None = None


class CallInResult(BaseModel):
    id: int
