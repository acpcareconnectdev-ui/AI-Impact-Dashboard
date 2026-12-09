-- SYNTHETIC demo data shaped like Deck V4 usage, for local development.
-- Step names match Deck V4's provider attempt request kinds. Numbers are invented, not real usage.

INSERT INTO projects (id, name, client)
VALUES ('00000000-0000-0000-0000-000000000004', 'Deck V4 (Instant Deck)', 'Demo VC')
ON CONFLICT (id) DO NOTHING;

-- 30 days: 20 Instant Deck operations a day. Every operation makes a generation request;
-- 1 in 5 needs a deterministic validation retry; 1 in 4 needs a render repair.
INSERT INTO llm_calls (project_id, trace_id, task_id, step, provider, model,
                       input_tokens, output_tokens, cost_gbp, cost_usd, latency_ms,
                       status, is_retry, prompt_prefix_hash, source, source_id, created_at)
SELECT
    '00000000-0000-0000-0000-000000000004',
    'op-' || d || '-' || n,
    'op-' || d || '-' || n,
    k.step,
    'openai',
    'gpt-5',
    k.input_tokens,
    k.output_tokens,
    k.cost_gbp,
    round(k.cost_gbp / 0.79, 6),
    k.latency_ms,
    'ok',
    k.step = 'deterministic_validation_retry',
    'h-' || k.step,
    'demo',
    'att-' || d || '-' || n || '-' || k.step,
    now() - (d || ' days')::interval - (n * 7 || ' minutes')::interval
FROM generate_series(0, 29) AS d
CROSS JOIN generate_series(1, 20) AS n
CROSS JOIN (VALUES
    ('generation',                     48000, 14000, 0.170, 95000, 1),
    ('deterministic_validation_retry', 52000, 14000, 0.175, 97000, 5),
    ('render_repair',                  30000,  6000, 0.090, 41000, 4)
) AS k(step, input_tokens, output_tokens, cost_gbp, latency_ms, every)
WHERE n % k.every = 0;

-- Smart Deck generations: 8 a day, run-level totals from telemetry.
INSERT INTO llm_calls (project_id, trace_id, task_id, step, provider, model,
                       input_tokens, output_tokens, cost_gbp, cost_usd, latency_ms,
                       status, is_retry, source, source_id, created_at)
SELECT
    '00000000-0000-0000-0000-000000000004',
    'run-' || d || '-' || n, 'run-' || d || '-' || n,
    'smart_deck_generation', 'openai', 'gpt-5',
    22000, 9000, 0.095, round(0.095 / 0.79, 6), 60000, 'ok', false,
    'demo', 'tel-' || d || '-' || n,
    now() - (d || ' days')::interval - (n * 11 || ' minutes')::interval
FROM generate_series(0, 29) AS d
CROSS JOIN generate_series(1, 8) AS n;

INSERT INTO baselines (project_id, period_start, period_end, total_spend_gbp, task_count,
                       manual_minutes_per_task, agreed_by)
VALUES ('00000000-0000-0000-0000-000000000004', current_date - 120, current_date - 31,
        235.00, 840, 180, 'Demo VC platform lead');

WITH before_run AS (
    INSERT INTO test_runs (project_id, label, variant, started_at, finished_at)
    VALUES ('00000000-0000-0000-0000-000000000004', 'before', 'baseline',
            now() - interval '2 days', now() - interval '2 days' + interval '90 minutes')
    RETURNING id
), after_run AS (
    INSERT INTO test_runs (project_id, label, variant, started_at, finished_at)
    VALUES ('00000000-0000-0000-0000-000000000004', 'after', 'trim-source-context-and-fix-validation',
            now() - interval '1 day', now() - interval '1 day' + interval '80 minutes')
    RETURNING id
)
INSERT INTO task_results (run_id, task_id, cost_gbp, input_tokens, output_tokens, quality_score, passed)
SELECT (SELECT id FROM before_run), 'deck-suite-' || i, 0.228, 62000, 16500, 0.93, i % 15 <> 0
FROM generate_series(1, 15) AS i
UNION ALL
SELECT (SELECT id FROM after_run),  'deck-suite-' || i, 0.171, 41000, 15000, 0.93, i % 15 <> 0
FROM generate_series(1, 15) AS i;

INSERT INTO findings (project_id, lever, title, evidence, est_monthly_saving_gbp)
SELECT '00000000-0000-0000-0000-000000000004', f.lever, f.title,
       jsonb_build_object('call_ids', (SELECT jsonb_agg(id) FROM (
            SELECT id FROM llm_calls
            WHERE project_id = '00000000-0000-0000-0000-000000000004' AND step = f.step
            ORDER BY id LIMIT 5) x),
            'note', f.note),
       f.saving
FROM (VALUES
    ('context_size',  'Trim source context sent to generation',        'generation',
        'Generation input averages 48k tokens per deck',                          30.00),
    ('limits_loops',  'Reduce deterministic validation retries',        'deterministic_validation_retry',
        '1 in 5 decks pays for a second full generation request',                 21.00),
    ('limits_loops',  'Reduce render repairs',                          'render_repair',
        '1 in 4 decks needs a render repair request',                             11.00),
    ('caching',       'Check prompt caching on shared deck instructions','generation',
        'Same design instructions prefix on every request; cached tokens not recorded', 9.00)
) AS f(lever, title, step, note, saving);
