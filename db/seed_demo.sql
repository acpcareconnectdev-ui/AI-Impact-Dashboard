-- SYNTHETIC demo data for local development. Not real client data.

INSERT INTO projects (id, name, client)
VALUES ('00000000-0000-0000-0000-000000000001', 'demo-agent', 'Demo Ltd')
ON CONFLICT (id) DO NOTHING;

-- 30 days of calls: about 60 tasks a day, 4 agent steps per task, some retries.
INSERT INTO llm_calls (project_id, trace_id, task_id, step, provider, model,
                       input_tokens, output_tokens, cached_tokens, cost_gbp,
                       latency_ms, status, is_retry, prompt_prefix_hash, created_at)
SELECT
    '00000000-0000-0000-0000-000000000001',
    'trace-' || d || '-' || t,
    'task-' || d || '-' || t,
    s.step,
    s.provider,
    s.model,
    s.input_tokens,
    s.output_tokens,
    0,
    s.cost_gbp,
    800 + (t * 37 % 900),
    'ok',
    s.step = 'research' AND t % 9 = 0,
    s.prefix_hash,
    now() - (d || ' days')::interval - (t || ' minutes')::interval
FROM generate_series(0, 29) AS d
CROSS JOIN generate_series(1, 60) AS t
CROSS JOIN (VALUES
    ('research',  'openai', 'gpt-large', 9000, 900, 0.240, 'h-research'),
    ('summarise', 'openai', 'gpt-large', 6000, 400, 0.130, 'h-summarise'),
    ('classify',  'openai', 'gpt-large',  800,  10, 0.020, 'h-classify'),
    ('respond',   'openai', 'gpt-small', 1500, 300, 0.008, 'h-respond')
) AS s(step, provider, model, input_tokens, output_tokens, cost_gbp, prefix_hash);

INSERT INTO baselines (project_id, period_start, period_end, total_spend_gbp, task_count,
                       manual_minutes_per_task, agreed_by)
VALUES ('00000000-0000-0000-0000-000000000001', current_date - 120, current_date - 31,
        1100.00, 1800, 25, 'Demo Ltd ops lead');

WITH before_run AS (
    INSERT INTO test_runs (project_id, label, variant, started_at, finished_at)
    VALUES ('00000000-0000-0000-0000-000000000001', 'before', 'baseline',
            now() - interval '2 days', now() - interval '2 days' + interval '20 minutes')
    RETURNING id
), after_run AS (
    INSERT INTO test_runs (project_id, label, variant, started_at, finished_at)
    VALUES ('00000000-0000-0000-0000-000000000001', 'after', 'route-classify-cache-research',
            now() - interval '1 day', now() - interval '1 day' + interval '20 minutes')
    RETURNING id
)
INSERT INTO task_results (run_id, task_id, cost_gbp, input_tokens, output_tokens, quality_score, passed)
SELECT (SELECT id FROM before_run), 'suite-' || i, 0.398, 17300, 1610, 0.97, i % 30 <> 0
FROM generate_series(1, 30) AS i
UNION ALL
SELECT (SELECT id FROM after_run),  'suite-' || i, 0.281, 9800, 1600, 0.96, i % 25 <> 0
FROM generate_series(1, 30) AS i;

INSERT INTO findings (project_id, lever, title, evidence, est_monthly_saving_gbp)
SELECT '00000000-0000-0000-0000-000000000001', lever, title,
       jsonb_build_object('call_ids', (SELECT jsonb_agg(id) FROM (
            SELECT id FROM llm_calls WHERE step = f.step ORDER BY id LIMIT 5) x),
            'note', note),
       saving
FROM (VALUES
    ('model_routing', 'Route classify to a small model', 'classify', 'Short prompts and 10-token outputs on gpt-large', 30.00),
    ('caching',       'Cache research instructions',     'research', 'Same 6k-token prefix sent on every call',       210.00),
    ('limits_loops',  'Cap retry loops in research',     'research', '1 in 9 research calls is a retry',               48.00),
    ('context_size',  'Trim context in summarise',       'summarise','Input is 15x the output on every call',          90.00)
) AS f(lever, title, step, note, saving);
