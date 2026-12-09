"""Import Deck V4 OpenAI usage into the dashboard's llm_calls table.

Deck V4 already records its provider usage, so no proxy is needed:

* ``instant_deck_provider_attempts`` (Core DB): one row per OpenAI request made by an
  Instant Deck operation, with model, tokens, cost in US cents, retry number and
  request kind (``generation``, ``deterministic_validation_retry``, ``render_repair``).
* ``agent_telemetry_events`` (AI DB, or Core DB when ``CORE_ONLY_RUNTIME=true``):
  ``ai.smart_deck_generation.completed`` events carry token totals per Smart Deck run.

``ai.instant_deck_generation.completed`` telemetry is deliberately skipped because it
repeats the totals of the provider attempts above and would double count.

Mapping:
    task   = one Deck V4 operation / run (one deck generation)
    step   = request kind, e.g. generation, render_repair
    retry  = attempt_number > 1, or a deterministic validation retry

The import is read-only on Deck V4 and idempotent on the dashboard side
(``UNIQUE (source, source_id)``), so it can run on a schedule.

Usage:
    export DATABASE_URL=postgresql://.../ai_impact              # dashboard
    export DECK_V4_CORE_DATABASE_URL=postgresql://.../deck_core  # read-only user
    export DECK_V4_AI_DATABASE_URL=postgresql://.../deck_ai      # optional, defaults to Core
    export USD_TO_GBP=0.79                                       # set to the rate you report in
    python -m importers.deck_v4 --project-id <uuid> --since 2026-11-01
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Iterable
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

SOURCE_ATTEMPTS = "deck_v4_attempts"
SOURCE_TELEMETRY = "deck_v4_telemetry"

SUCCESS_STATES = {"response_checkpointed", "provider_processed_with_artifact"}

ATTEMPTS_SQL = """
SELECT a.id,
       a.operation_id,
       o.deck_id,
       a.attempt_number,
       a.request_kind,
       a.provider,
       a.model,
       a.http_status,
       a.response_state,
       a.actual_input_tokens,
       a.actual_output_tokens,
       a.actual_cost_cents,
       a.cost_source,
       a.request_started_at,
       a.response_received_at
FROM instant_deck_provider_attempts a
JOIN instant_deck_operations o ON o.id = a.operation_id
WHERE a.outcome_known
  AND a.request_started_at >= %(since)s
ORDER BY a.request_started_at
"""

TELEMETRY_SQL = """
SELECT id,
       run_id,
       deck_id,
       run_type,
       provider,
       model,
       status,
       input_tokens,
       output_tokens,
       estimated_cost_cents,
       latency_ms,
       trace_id,
       created_at
FROM agent_telemetry_events
WHERE event_name = 'ai.smart_deck_generation.completed'
  AND (input_tokens IS NOT NULL OR output_tokens IS NOT NULL)
  AND created_at >= %(since)s
ORDER BY created_at
"""

UPSERT_SQL = """
INSERT INTO llm_calls (project_id, trace_id, task_id, step, provider, model,
                       input_tokens, output_tokens, cached_tokens, cost_gbp, cost_usd,
                       latency_ms, status, is_retry, source, source_id, created_at)
VALUES (%(project_id)s, %(trace_id)s, %(task_id)s, %(step)s, %(provider)s, %(model)s,
        %(input_tokens)s, %(output_tokens)s, 0, %(cost_gbp)s, %(cost_usd)s,
        %(latency_ms)s, %(status)s, %(is_retry)s, %(source)s, %(source_id)s, %(created_at)s)
ON CONFLICT (source, source_id) DO UPDATE SET
    input_tokens  = EXCLUDED.input_tokens,
    output_tokens = EXCLUDED.output_tokens,
    cost_gbp      = EXCLUDED.cost_gbp,
    cost_usd      = EXCLUDED.cost_usd,
    latency_ms    = EXCLUDED.latency_ms,
    status        = EXCLUDED.status
"""


def _utc(value: datetime | None) -> datetime | None:
    """Deck V4 stores naive UTC timestamps."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _money(cents_usd: Any, usd_to_gbp: Decimal) -> tuple[Decimal, Decimal]:
    usd = (Decimal(str(cents_usd or 0)) / 100).quantize(Decimal("0.000001"))
    return (usd * usd_to_gbp).quantize(Decimal("0.000001")), usd


def map_attempt(row: dict[str, Any], project_id: UUID, usd_to_gbp: Decimal) -> dict[str, Any]:
    started = _utc(row["request_started_at"])
    received = _utc(row["response_received_at"])
    latency = int((received - started).total_seconds() * 1000) if started and received else None
    ok = row["response_state"] in SUCCESS_STATES and (row["http_status"] is None or row["http_status"] < 400)
    cost_gbp, cost_usd = _money(row["actual_cost_cents"], usd_to_gbp)
    kind = row["request_kind"] or "generation"
    return {
        "project_id": project_id,
        "trace_id": row["operation_id"],
        "task_id": row["operation_id"],
        "step": kind,
        "provider": row["provider"] or "openai",
        "model": row["model"] or "unknown",
        "input_tokens": int(row["actual_input_tokens"] or 0),
        "output_tokens": int(row["actual_output_tokens"] or 0),
        "cost_gbp": cost_gbp,
        "cost_usd": cost_usd,
        "latency_ms": latency,
        "status": "ok" if ok else "error",
        "is_retry": (row["attempt_number"] or 1) > 1 or kind == "deterministic_validation_retry",
        "source": SOURCE_ATTEMPTS,
        "source_id": row["id"],
        "created_at": started,
    }


def map_telemetry(row: dict[str, Any], project_id: UUID, usd_to_gbp: Decimal) -> dict[str, Any]:
    cost_gbp, cost_usd = _money(row["estimated_cost_cents"], usd_to_gbp)
    run = row["run_id"] or row["id"]
    return {
        "project_id": project_id,
        "trace_id": row["trace_id"] or run,
        "task_id": run,
        "step": row["run_type"] or "smart_deck_generation",
        "provider": row["provider"] or "openai",
        "model": row["model"] or "unknown",
        "input_tokens": int(row["input_tokens"] or 0),
        "output_tokens": int(row["output_tokens"] or 0),
        "cost_gbp": cost_gbp,
        "cost_usd": cost_usd,
        "latency_ms": row["latency_ms"],
        "status": "ok" if (row["status"] or "completed") == "completed" else "error",
        "is_retry": False,
        "source": SOURCE_TELEMETRY,
        "source_id": row["id"],
        "created_at": _utc(row["created_at"]),
    }


def _read(url: str, sql: str, since: date) -> list[dict[str, Any]]:
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.read_only = True
        return conn.execute(sql, {"since": since}).fetchall()


def _write(url: str, rows: Iterable[dict[str, Any]]) -> int:
    rows = list(rows)
    if not rows:
        return 0
    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            cur.executemany(UPSERT_SQL, rows)
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import Deck V4 OpenAI usage into the AI Impact Dashboard.")
    parser.add_argument("--project-id", required=True, type=UUID, help="Dashboard project id for Deck V4")
    parser.add_argument("--since", required=True, type=date.fromisoformat, help="Import usage from this date (YYYY-MM-DD)")
    parser.add_argument("--dry-run", action="store_true", help="Read and map, but do not write")
    args = parser.parse_args(argv)

    dashboard_url = os.environ.get("DATABASE_URL")
    core_url = os.environ.get("DECK_V4_CORE_DATABASE_URL")
    ai_url = os.environ.get("DECK_V4_AI_DATABASE_URL") or core_url
    rate = os.environ.get("USD_TO_GBP")
    missing = [n for n, v in [("DATABASE_URL", dashboard_url), ("DECK_V4_CORE_DATABASE_URL", core_url), ("USD_TO_GBP", rate)] if not v]
    if missing:
        print(f"Missing environment variables: {', '.join(missing)}", file=sys.stderr)
        return 2
    usd_to_gbp = Decimal(rate)

    calls = [map_attempt(r, args.project_id, usd_to_gbp) for r in _read(core_url, ATTEMPTS_SQL, args.since)]
    calls += [map_telemetry(r, args.project_id, usd_to_gbp) for r in _read(ai_url, TELEMETRY_SQL, args.since)]

    total_gbp = sum((c["cost_gbp"] for c in calls), Decimal(0))
    print(f"Mapped {len(calls)} calls since {args.since}, total £{total_gbp:.2f} at {usd_to_gbp} GBP/USD")
    if args.dry_run:
        return 0
    written = _write(dashboard_url, calls)
    print(f"Upserted {written} rows into llm_calls")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
