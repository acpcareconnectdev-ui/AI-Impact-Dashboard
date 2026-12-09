-- AI Impact Dashboard: core tables.
-- Privacy by default: token counts, costs and prompt-prefix hashes only, no prompt or response text.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS projects (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL,
    client      text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- One row per LLM call, written by the proxy callback (POST /ingest/call).
CREATE TABLE IF NOT EXISTS llm_calls (
    id                  bigserial PRIMARY KEY,
    project_id          uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    trace_id            text NOT NULL,              -- one agent run / user request
    task_id             text,                       -- business task, if the agent sends one
    step                text NOT NULL DEFAULT 'unknown',  -- agent step, e.g. research, summarise
    provider            text NOT NULL,
    model               text NOT NULL,
    input_tokens        integer NOT NULL CHECK (input_tokens >= 0),
    output_tokens       integer NOT NULL CHECK (output_tokens >= 0),
    cached_tokens       integer NOT NULL DEFAULT 0 CHECK (cached_tokens >= 0),
    cost_gbp            numeric(12, 6) NOT NULL CHECK (cost_gbp >= 0),
    cost_usd            numeric(12, 6) CHECK (cost_usd >= 0),     -- original provider currency, when known
    latency_ms          integer,
    status              text NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'error')),
    is_retry            boolean NOT NULL DEFAULT false,
    prompt_prefix_hash  text,                       -- hash of the first N tokens, for the caching detector
    source              text NOT NULL DEFAULT 'proxy',  -- where the row came from: proxy, deck_v4_attempts, deck_v4_telemetry
    source_id           text,                       -- id in the source system, so imports can be re-run safely
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);

CREATE INDEX IF NOT EXISTS llm_calls_project_time_idx ON llm_calls (project_id, created_at);
CREATE INDEX IF NOT EXISTS llm_calls_project_step_idx ON llm_calls (project_id, step);
CREATE INDEX IF NOT EXISTS llm_calls_trace_idx       ON llm_calls (trace_id);

-- Baseline agreed with the client before any change (from past invoices and manual task times).
CREATE TABLE IF NOT EXISTS baselines (
    id                        bigserial PRIMARY KEY,
    project_id                uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    period_start              date NOT NULL,
    period_end                date NOT NULL CHECK (period_end >= period_start),
    total_spend_gbp           numeric(12, 2) NOT NULL CHECK (total_spend_gbp >= 0),
    task_count                integer NOT NULL CHECK (task_count > 0),
    manual_minutes_per_task   numeric(8, 2),          -- how long the work took before AI
    agreed_at                 timestamptz NOT NULL DEFAULT now(),
    agreed_by                 text NOT NULL
);

-- Test environment: a run of the task suite, before or after a fix.
CREATE TABLE IF NOT EXISTS test_runs (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id   uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    label        text NOT NULL CHECK (label IN ('before', 'after')),
    variant      text NOT NULL DEFAULT 'baseline',  -- e.g. 'route-classify-small-model'
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    notes        text
);

CREATE TABLE IF NOT EXISTS task_results (
    id             bigserial PRIMARY KEY,
    run_id         uuid NOT NULL REFERENCES test_runs(id) ON DELETE CASCADE,
    task_id        text NOT NULL,
    cost_gbp       numeric(12, 6) NOT NULL CHECK (cost_gbp >= 0),
    input_tokens   integer NOT NULL DEFAULT 0,
    output_tokens  integer NOT NULL DEFAULT 0,
    latency_ms     integer,
    quality_score  numeric(4, 3) CHECK (quality_score BETWEEN 0 AND 1),
    passed         boolean NOT NULL,
    UNIQUE (run_id, task_id)
);

-- Written by the detectors. evidence holds the proof, e.g. {"call_ids": [1, 2, 3], "note": "..."}.
CREATE TABLE IF NOT EXISTS findings (
    id                       bigserial PRIMARY KEY,
    project_id               uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    lever                    text NOT NULL CHECK (lever IN
                               ('model_routing', 'caching', 'context_size', 'batch', 'limits_loops', 'duplicate_tools')),
    title                    text NOT NULL,
    evidence                 jsonb NOT NULL DEFAULT '{}'::jsonb,
    est_monthly_saving_gbp   numeric(12, 2) NOT NULL DEFAULT 0,
    status                   text NOT NULL DEFAULT 'open'
                               CHECK (status IN ('open', 'accepted', 'fixed', 'dismissed')),
    created_at               timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS findings_project_idx ON findings (project_id, status);
