-- AI Impact Dashboard: data contracts.
-- The dashboard, the API and any BI tool read these views only, never the raw tables.
-- Column names and types here are the contract: change tables underneath freely, keep these stable.

-- A "task" is the business unit of work: task_id when the agent sends one, otherwise the trace.
CREATE OR REPLACE VIEW v_calls AS
SELECT
    c.*,
    COALESCE(c.task_id, c.trace_id) AS task_key,
    (c.created_at AT TIME ZONE 'UTC')::date AS day
FROM llm_calls c;

-- Spend per project per day.
CREATE OR REPLACE VIEW v_spend_daily AS
SELECT
    project_id,
    day,
    SUM(cost_gbp)::numeric(12, 2)             AS spend_gbp,
    COUNT(*)                                  AS calls,
    COUNT(DISTINCT task_key)                  AS tasks,
    SUM(input_tokens)                         AS input_tokens,
    SUM(output_tokens)                        AS output_tokens,
    SUM(cached_tokens)                        AS cached_tokens,
    COUNT(*) FILTER (WHERE is_retry)          AS retries,
    COUNT(*) FILTER (WHERE status = 'error')  AS errors
FROM v_calls
GROUP BY project_id, day;

-- Spend per project, agent step and day (the "spend by agent step" panel).
CREATE OR REPLACE VIEW v_spend_by_step AS
SELECT
    project_id,
    day,
    step,
    SUM(cost_gbp)::numeric(12, 2)     AS spend_gbp,
    COUNT(*)                          AS calls,
    SUM(input_tokens)                 AS input_tokens,
    SUM(output_tokens)                AS output_tokens,
    COUNT(*) FILTER (WHERE is_retry)  AS retries
FROM v_calls
GROUP BY project_id, day, step;

-- Spend per project, model and day.
CREATE OR REPLACE VIEW v_spend_by_model AS
SELECT
    project_id,
    day,
    provider,
    model,
    SUM(cost_gbp)::numeric(12, 2)  AS spend_gbp,
    COUNT(*)                       AS calls,
    SUM(input_tokens)              AS input_tokens,
    SUM(output_tokens)             AS output_tokens
FROM v_calls
GROUP BY project_id, day, provider, model;

-- The baseline currently in force: the most recently agreed one per project.
CREATE OR REPLACE VIEW v_current_baseline AS
SELECT DISTINCT ON (project_id)
    project_id,
    id                                                   AS baseline_id,
    period_start,
    period_end,
    total_spend_gbp,
    task_count,
    (total_spend_gbp / task_count)::numeric(12, 4)       AS cost_per_task_gbp,
    manual_minutes_per_task,
    agreed_at,
    agreed_by
FROM baselines
ORDER BY project_id, agreed_at DESC;

-- Summary of each test run (one card per run in the "before vs after" panel).
CREATE OR REPLACE VIEW v_test_run_summary AS
SELECT
    r.id                                                          AS run_id,
    r.project_id,
    r.label,
    r.variant,
    r.started_at,
    r.finished_at,
    COUNT(t.id)                                                   AS tasks,
    AVG(t.cost_gbp)::numeric(12, 4)                               AS cost_per_task_gbp,
    AVG(t.quality_score)::numeric(4, 3)                           AS avg_quality,
    (AVG(t.passed::int) * 100)::numeric(5, 1)                     AS pass_rate_pct,
    AVG(t.input_tokens + t.output_tokens)::numeric(12, 1)         AS tokens_per_task
FROM test_runs r
LEFT JOIN task_results t ON t.run_id = r.id
GROUP BY r.id;

-- Headline cards for the last 30 days.
-- saving_gbp = (baseline cost per task - current cost per task) x tasks in the window.
-- It is negative when cost per task went up, which the dashboard should show honestly.
CREATE OR REPLACE VIEW v_project_summary AS
WITH window_calls AS (
    SELECT project_id,
           SUM(cost_gbp)            AS spend_gbp,
           COUNT(DISTINCT task_key) AS tasks,
           COUNT(*)                 AS calls
    FROM v_calls
    WHERE created_at >= now() - interval '30 days'
    GROUP BY project_id
),
latest_run AS (
    SELECT DISTINCT ON (project_id) project_id, run_id, pass_rate_pct, avg_quality
    FROM v_test_run_summary
    WHERE finished_at IS NOT NULL
    ORDER BY project_id, finished_at DESC
)
SELECT
    p.id                                                            AS project_id,
    p.name,
    p.client,
    COALESCE(w.spend_gbp, 0)::numeric(12, 2)                        AS spend_30d_gbp,
    COALESCE(w.tasks, 0)                                            AS tasks_30d,
    COALESCE(w.calls, 0)                                            AS calls_30d,
    (w.spend_gbp / NULLIF(w.tasks, 0))::numeric(12, 4)              AS cost_per_task_gbp,
    b.cost_per_task_gbp                                             AS baseline_cost_per_task_gbp,
    ((b.cost_per_task_gbp - w.spend_gbp / NULLIF(w.tasks, 0))
        * w.tasks)::numeric(12, 2)                                  AS saving_30d_gbp,
    lr.run_id                                                       AS latest_run_id,
    lr.pass_rate_pct                                                AS latest_pass_rate_pct,
    lr.avg_quality                                                  AS latest_avg_quality,
    (SELECT COALESCE(SUM(f.est_monthly_saving_gbp), 0)
       FROM findings f
      WHERE f.project_id = p.id AND f.status IN ('open', 'accepted'))::numeric(12, 2)
                                                                    AS open_findings_saving_gbp
FROM projects p
LEFT JOIN window_calls w        ON w.project_id = p.id
LEFT JOIN v_current_baseline b  ON b.project_id = p.id
LEFT JOIN latest_run lr         ON lr.project_id = p.id;

-- Findings with the number of calls backing each one (for drill-down).
CREATE OR REPLACE VIEW v_findings AS
SELECT
    f.id                       AS finding_id,
    f.project_id,
    f.lever,
    f.title,
    f.est_monthly_saving_gbp,
    f.status,
    f.created_at,
    COALESCE(jsonb_array_length(f.evidence -> 'call_ids'), 0) AS evidence_calls,
    f.evidence
FROM findings f;
