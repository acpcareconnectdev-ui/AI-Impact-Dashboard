"""AI Impact Dashboard API.

Read endpoints serve the dashboard from the SQL views (db/views.sql) only.
POST /ingest/call receives one logged LLM call from the proxy callback.

Run locally:
    export DATABASE_URL=postgresql://postgres@localhost:5432/ai_impact
    export DASHBOARD_TOKEN=change-me INGEST_TOKEN=change-me-too
    uvicorn api.main:app --reload
"""

import hmac
import os
from contextlib import asynccontextmanager
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status

from .db import connection, fetch_all, fetch_one, pool
from .models import (
    CallIn,
    CallInResult,
    Finding,
    FindingStatus,
    FindingStatusUpdate,
    LlmCall,
    Project,
    ProjectSummary,
    RunComparison,
    SpendByModel,
    SpendByStep,
    SpendDaily,
    TestRunSummary,
)

MAX_RANGE_DAYS = 366
MAX_EVIDENCE_CALLS = 500


@asynccontextmanager
async def lifespan(_: FastAPI):
    pool.open()
    yield
    pool.close()


app = FastAPI(title="AI Impact Dashboard API", version="0.1.0", lifespan=lifespan)


# --- auth -----------------------------------------------------------------

def _check_token(authorization: str | None, env_name: str) -> None:
    expected = os.environ.get(env_name)
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"{env_name} is not configured")
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(token, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing token")


def require_dashboard(authorization: str | None = Header(default=None)) -> None:
    _check_token(authorization, "DASHBOARD_TOKEN")


def require_ingest(authorization: str | None = Header(default=None)) -> None:
    _check_token(authorization, "INGEST_TOKEN")


# --- helpers ----------------------------------------------------------------

def date_range(
    date_from: date | None = Query(default=None, alias="from"),
    date_to: date | None = Query(default=None, alias="to"),
) -> tuple[date, date]:
    """Defaults to the last 30 days, inclusive."""
    end = date_to or date.today()
    start = date_from or end - timedelta(days=29)
    if start > end:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "'from' must be on or before 'to'")
    if (end - start).days > MAX_RANGE_DAYS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Range is limited to {MAX_RANGE_DAYS} days")
    return start, end


def ensure_project(project_id: UUID) -> None:
    if not fetch_one("SELECT 1 FROM projects WHERE id = %(id)s", {"id": project_id}):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")


def pct_change(old: Decimal | None, new: Decimal | None) -> Decimal | None:
    if old is None or new is None or old == 0:
        return None
    return ((new - old) / old * 100).quantize(Decimal("0.1"))


# --- read endpoints (dashboard) ---------------------------------------------

@app.get("/health")
def health() -> dict[str, str]:
    fetch_one("SELECT 1 AS ok")
    return {"status": "ok"}


@app.get("/projects", response_model=list[Project], dependencies=[Depends(require_dashboard)])
def list_projects():
    return fetch_all("SELECT id, name, client, created_at FROM projects ORDER BY name")


@app.get("/projects/{project_id}/summary", response_model=ProjectSummary, dependencies=[Depends(require_dashboard)])
def project_summary(project_id: UUID):
    row = fetch_one("SELECT * FROM v_project_summary WHERE project_id = %(id)s", {"id": project_id})
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return row


@app.get("/projects/{project_id}/spend/daily", response_model=list[SpendDaily], dependencies=[Depends(require_dashboard)])
def spend_daily(project_id: UUID, rng: tuple[date, date] = Depends(date_range)):
    ensure_project(project_id)
    return fetch_all(
        """
        SELECT day, spend_gbp, calls, tasks, input_tokens, output_tokens, cached_tokens, retries, errors
        FROM v_spend_daily
        WHERE project_id = %(id)s AND day BETWEEN %(start)s AND %(end)s
        ORDER BY day
        """,
        {"id": project_id, "start": rng[0], "end": rng[1]},
    )


@app.get("/projects/{project_id}/spend/by-step", response_model=list[SpendByStep], dependencies=[Depends(require_dashboard)])
def spend_by_step(project_id: UUID, rng: tuple[date, date] = Depends(date_range)):
    ensure_project(project_id)
    return fetch_all(
        """
        SELECT step,
               SUM(spend_gbp)::numeric(12, 2)  AS spend_gbp,
               SUM(calls)::int                 AS calls,
               SUM(input_tokens)::bigint       AS input_tokens,
               SUM(output_tokens)::bigint      AS output_tokens,
               SUM(retries)::int               AS retries,
               COALESCE(SUM(spend_gbp) * 100 / NULLIF(SUM(SUM(spend_gbp)) OVER (), 0), 0)::numeric(5, 1)
                                               AS share_pct
        FROM v_spend_by_step
        WHERE project_id = %(id)s AND day BETWEEN %(start)s AND %(end)s
        GROUP BY step
        ORDER BY spend_gbp DESC
        """,
        {"id": project_id, "start": rng[0], "end": rng[1]},
    )


@app.get("/projects/{project_id}/spend/by-model", response_model=list[SpendByModel], dependencies=[Depends(require_dashboard)])
def spend_by_model(project_id: UUID, rng: tuple[date, date] = Depends(date_range)):
    ensure_project(project_id)
    return fetch_all(
        """
        SELECT provider, model,
               SUM(spend_gbp)::numeric(12, 2)  AS spend_gbp,
               SUM(calls)::int                 AS calls,
               SUM(input_tokens)::bigint       AS input_tokens,
               SUM(output_tokens)::bigint      AS output_tokens
        FROM v_spend_by_model
        WHERE project_id = %(id)s AND day BETWEEN %(start)s AND %(end)s
        GROUP BY provider, model
        ORDER BY spend_gbp DESC
        """,
        {"id": project_id, "start": rng[0], "end": rng[1]},
    )


@app.get("/projects/{project_id}/findings", response_model=list[Finding], dependencies=[Depends(require_dashboard)])
def list_findings(project_id: UUID, finding_status: FindingStatus | None = Query(default=None, alias="status")):
    ensure_project(project_id)
    return fetch_all(
        """
        SELECT finding_id, lever, title, est_monthly_saving_gbp, status, created_at, evidence_calls, evidence
        FROM v_findings
        WHERE project_id = %(id)s AND (%(status)s::text IS NULL OR status = %(status)s)
        ORDER BY est_monthly_saving_gbp DESC, finding_id
        """,
        {"id": project_id, "status": finding_status},
    )


@app.patch("/findings/{finding_id}", response_model=Finding, dependencies=[Depends(require_dashboard)])
def update_finding(finding_id: int, body: FindingStatusUpdate):
    with connection() as conn:
        updated = conn.execute(
            "UPDATE findings SET status = %(status)s WHERE id = %(id)s RETURNING id",
            {"status": body.status, "id": finding_id},
        ).fetchone()
        if not updated:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Finding not found")
        return conn.execute(
            """
            SELECT finding_id, lever, title, est_monthly_saving_gbp, status, created_at, evidence_calls, evidence
            FROM v_findings WHERE finding_id = %(id)s
            """,
            {"id": finding_id},
        ).fetchone()


@app.get("/findings/{finding_id}/calls", response_model=list[LlmCall], dependencies=[Depends(require_dashboard)])
def finding_calls(finding_id: int):
    """Drill-down: the logged calls that prove a finding."""
    finding = fetch_one("SELECT project_id, evidence FROM findings WHERE id = %(id)s", {"id": finding_id})
    if not finding:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Finding not found")
    call_ids = finding["evidence"].get("call_ids") or []
    if not isinstance(call_ids, list) or not all(isinstance(i, int) for i in call_ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Finding evidence has invalid call_ids")
    if not call_ids:
        return []
    return fetch_all(
        """
        SELECT id, trace_id, task_id, step, provider, model, input_tokens, output_tokens, cached_tokens,
               cost_gbp, latency_ms, status, is_retry, created_at
        FROM llm_calls
        WHERE project_id = %(project_id)s AND id = ANY(%(ids)s)
        ORDER BY created_at
        """,
        {"project_id": finding["project_id"], "ids": call_ids[:MAX_EVIDENCE_CALLS]},
    )


@app.get("/projects/{project_id}/runs", response_model=list[TestRunSummary], dependencies=[Depends(require_dashboard)])
def list_runs(project_id: UUID):
    ensure_project(project_id)
    return fetch_all(
        """
        SELECT run_id, label, variant, started_at, finished_at, tasks,
               cost_per_task_gbp, avg_quality, pass_rate_pct, tokens_per_task
        FROM v_test_run_summary
        WHERE project_id = %(id)s
        ORDER BY started_at DESC
        """,
        {"id": project_id},
    )


@app.get("/projects/{project_id}/runs/compare", response_model=RunComparison, dependencies=[Depends(require_dashboard)])
def compare_runs(project_id: UUID, before: UUID, after: UUID):
    rows = fetch_all(
        """
        SELECT run_id, label, variant, started_at, finished_at, tasks,
               cost_per_task_gbp, avg_quality, pass_rate_pct, tokens_per_task
        FROM v_test_run_summary
        WHERE project_id = %(id)s AND run_id IN (%(before)s, %(after)s)
        """,
        {"id": project_id, "before": before, "after": after},
    )
    by_id = {r["run_id"]: r for r in rows}
    if before not in by_id or after not in by_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found for this project")
    b, a = by_id[before], by_id[after]
    quality_change = (
        a["avg_quality"] - b["avg_quality"]
        if a["avg_quality"] is not None and b["avg_quality"] is not None
        else None
    )
    return {
        "before": b,
        "after": a,
        "cost_change_pct": pct_change(b["cost_per_task_gbp"], a["cost_per_task_gbp"]),
        "quality_change": quality_change,
    }


# --- ingest (proxy callback) ---------------------------------------------------

@app.post("/ingest/call", response_model=CallInResult, status_code=status.HTTP_201_CREATED,
          dependencies=[Depends(require_ingest)])
def ingest_call(call: CallIn):
    params = call.model_dump()
    try:
        with connection() as conn:
            row = conn.execute(
                """
                INSERT INTO llm_calls (project_id, trace_id, task_id, step, provider, model,
                                       input_tokens, output_tokens, cached_tokens, cost_gbp,
                                       latency_ms, status, is_retry, prompt_prefix_hash, created_at)
                VALUES (%(project_id)s, %(trace_id)s, %(task_id)s, %(step)s, %(provider)s, %(model)s,
                        %(input_tokens)s, %(output_tokens)s, %(cached_tokens)s, %(cost_gbp)s,
                        %(latency_ms)s, %(status)s, %(is_retry)s, %(prompt_prefix_hash)s,
                        COALESCE(%(created_at)s, now()))
                RETURNING id
                """,
                params,
            ).fetchone()
    except psycopg.errors.ForeignKeyViolation:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return row
