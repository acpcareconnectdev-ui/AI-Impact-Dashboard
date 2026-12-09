# AI Impact Dashboard

**Find out what your AI agents really cost, cut the waste, and prove the savings.**

AI Impact Dashboard is an open-source toolkit for auditing LLM and AI-agent spend. Point an agent at it, run a set of realistic test tasks, and it shows where the tokens go, which of six common cost problems are present, and how much each fix saves, with quality checked before and after.

> **Status:** early design / MVP in progress. This README is the build plan. Contributions and feedback are welcome.

---

## Why

Teams pay for ChatGPT, Copilot, Claude and API usage, but usually cannot answer:

- Who is spending what, on which work?
- Which step of an agent costs the most?
- Is the spend paying off, compared with how the work was done before?

Most LLM bills grow quietly through long prompts, repeated context, retries, agent loops and expensive models doing simple jobs. This project makes that visible and measurable.

## The six cost levers it checks

| Lever | What it looks for | Typical fix |
|---|---|---|
| **Model routing** | Top-tier models used on short or simple prompts (summaries, sorting, extraction) | Route simple tasks to a smaller, cheaper model |
| **Prompt caching** | The same long instructions or documents sent again and again | Turn on provider prompt caching |
| **Context size** | Very large inputs per call, whole documents pasted into prompts | Retrieve only the relevant parts (RAG), trim context |
| **Batch processing** | Non-urgent calls made in real time | Use the provider's batch API |
| **Limits and loops** | Agent loops, endless retries, sudden spend spikes | Spend caps per project, retry limits, alerts |
| **Duplicate tools** | Unused seats, several tools doing the same job | Cancel or consolidate (from invoices and seat data) |

## How it works

```
 Agent / app ──► LLM proxy (LiteLLM) ──► OpenAI / Anthropic / others
                     │
                     ▼ logs every call (tokens, cost, step, latency)
                 PostgreSQL ◄── usage / invoice import (optional)
                     │
          ┌──────────┼──────────────┐
          ▼          ▼              ▼
     Detectors   Test harness    FastAPI
     (6 levers)  (replay A/B)       │
                                    ▼
                          SvelteKit dashboard + reports
```

1. **Capture.** Either the agent sends its LLM calls through the proxy (usually a one-line change of base URL), or, when the app already logs its own usage like Deck V4 does, an importer reads those logs. Every call is stored with model, tokens, cost, latency and which agent step made it.
2. **Test environment.** A set of 20-50 realistic tasks is run through the agent to get a repeatable baseline: cost per task and quality per task.
3. **Detect.** Each of the six levers is an automatic check over the logged calls, producing findings with an estimated monthly saving.
4. **Replay.** The same tasks are re-run with fixes applied (cheaper model, caching, smaller context). Cost and quality are compared before vs after, so cheaper never silently means worse.
5. **Report.** A dashboard and monthly report: spend by model, step and day; cost per task; findings; verified savings.

## Stack

| Layer | Tech |
|---|---|
| LLM proxy | [LiteLLM](https://github.com/BerriAI/litellm) proxy (Docker), one virtual key per project |
| Database | PostgreSQL |
| Backend | Python, FastAPI, background worker |
| Detectors & harness | Python |
| Frontend | SvelteKit |
| Deploy | Railway (proxy, api, worker, web, Postgres as separate services) |

The project builds on existing open-source tooling for capture and focuses on analysis, testing and reporting.

## Components to build

### 1. Proxy (capture)
- LiteLLM proxy deployed with Docker.
- One virtual key per client/project so spend is separated automatically.
- Agents tag each call with a step name via metadata/header (e.g. `step=research`, `step=summarise`) so cost can be broken down per agent step.
- Success callback posts each call's usage to the backend.

### 2. Database (PostgreSQL)
- `projects`: client, agent, keys, settings
- `llm_calls`: timestamp, project, step, model, provider, input / output / cached tokens, cost, latency, status, retry flag, trace id, prompt-prefix hash
- `baselines`: agreed invoice totals and manual (pre-AI) task times
- `tasks`, `test_runs`, `task_results`: the test suite and its results
- `findings`: lever, description, evidence, estimated monthly saving, status

**Privacy by default:** store token counts, costs and hashes of prompt prefixes, not prompt or response text. Full-text logging is opt-in per project.

### 3. Backend (FastAPI)
- `POST /ingest/call`: receives logged calls from the proxy callback
- `POST /ingest/usage`: imports provider usage exports / invoice CSVs for teams that will not use the proxy
- Background worker: runs detectors on a schedule
- `GET /projects/{id}/summary`, `/findings`, `/runs`, `/report`: serves the dashboard and reports
- Auth for the dashboard

### 4. Detectors (Python)
One module per lever, each returning findings with evidence and an estimated saving:
- `model_routing`: expensive model + short prompt + short output
- `caching`: repeated long prompt prefixes (same hash, high token count)
- `context_bloat`: input tokens far above the project median per step
- `batch`: calls with no latency need (offline / scheduled jobs)
- `runaway`: loops, repeated retries in one trace, spend spikes vs rolling average
- `duplicates`: overlapping tools and unused seats (from invoice / seat imports)

### 5. Test harness (the test environment)
- Tasks defined in YAML: input, expected output or grading rubric
- Runner that sends each task through the agent via the proxy, then again with a fix applied
- Quality check: exact / structured match where possible, LLM-as-judge with a rubric otherwise
- Output per run: cost per task, tokens per task, latency, quality score, and the before-vs-after diff

Example task file:

```yaml
project: example-agent
tasks:
  - id: summarise-email-thread-01
    input: fixtures/thread_01.txt
    expected:
      rubric: "Summary names the deadline, the two parties and the open question."
  - id: classify-ticket-07
    input: fixtures/ticket_07.json
    expected:
      label: billing
```

### 6. Frontend (SvelteKit)
- **Overview:** total spend, spend by model / step / day, cost per task
- **Findings:** list of issues with £ saving and evidence
- **Experiments:** before vs after comparison of test runs (cost and quality)
- **Report:** monthly savings report export (PDF) measured as cost per task against the agreed baseline

## Measuring savings fairly

Savings are measured as **cost per task** against a baseline agreed before any change, multiplied by actual volume. A team that uses AI more does not look like it is spending "more" if each task got cheaper.

```
monthly saving = (baseline cost per task - current cost per task) x tasks this month
```

## Roadmap

- [ ] **Week 1:** LiteLLM proxy on Railway, Postgres schema, call logging via callback, first agent connected
- [ ] **Week 2:** detectors for model routing, caching, context size and runaway loops; basic dashboard
- [ ] **Week 3:** test harness, A/B replay, quality checks, savings report
- [ ] Later: usage / invoice importers per provider, batch and duplicate-tool detectors, alerts, multi-tenant auth

## Data contracts (SQL views)

The dashboard, the API and any BI tool (Power BI, Tableau) read **views only**, never the raw tables. The views in [`db/views.sql`](db/views.sql) are the contract: tables can change underneath as long as these columns stay stable.

| View | Feeds | Key columns |
|---|---|---|
| `v_project_summary` | Headline cards (last 30 days) | `spend_30d_gbp`, `cost_per_task_gbp`, `baseline_cost_per_task_gbp`, `saving_30d_gbp`, `latest_pass_rate_pct`, `open_findings_saving_gbp` |
| `v_spend_daily` | Spend over time | `day`, `spend_gbp`, `calls`, `tasks`, tokens, `retries`, `errors` |
| `v_spend_by_step` | Spend by agent step | `day`, `step`, `spend_gbp`, `calls`, `retries` |
| `v_spend_by_model` | Spend by model | `day`, `provider`, `model`, `spend_gbp` |
| `v_current_baseline` | Savings maths | `cost_per_task_gbp` of the latest agreed baseline |
| `v_test_run_summary` | Before vs after panel | `label`, `cost_per_task_gbp`, `avg_quality`, `pass_rate_pct` |
| `v_findings` | Findings list | `lever`, `title`, `est_monthly_saving_gbp`, `status`, `evidence_calls` |

A "task" is `task_id` when the agent sends one, otherwise the `trace_id`.

## API (FastAPI)

Read endpoints need `Authorization: Bearer $DASHBOARD_TOKEN`; ingest needs `Bearer $INGEST_TOKEN`.

| Method | Path | Returns |
|---|---|---|
| `GET` | `/health` | Database check |
| `GET` | `/projects` | Projects |
| `GET` | `/projects/{id}/summary` | Headline cards |
| `GET` | `/projects/{id}/spend/daily?from=&to=` | Daily spend (defaults to last 30 days) |
| `GET` | `/projects/{id}/spend/by-step?from=&to=` | Spend and share per agent step |
| `GET` | `/projects/{id}/spend/by-model?from=&to=` | Spend per model |
| `GET` | `/projects/{id}/findings?status=` | Findings, biggest saving first |
| `PATCH` | `/findings/{id}` | Update finding status (`open`, `accepted`, `fixed`, `dismissed`) |
| `GET` | `/findings/{id}/calls` | Drill-down: the logged calls that prove a finding |
| `GET` | `/projects/{id}/runs` | Test runs |
| `GET` | `/projects/{id}/runs/compare?before=&after=` | Cost and quality change between two runs |
| `POST` | `/ingest/call` | Log one LLM call (from the proxy callback) |

Interactive docs are at `/docs` once the API is running.

## Getting started

```bash
git clone https://github.com/acpcareconnectdev-ui/AI-Impact-Dashboard
cd AI-Impact-Dashboard

createdb ai_impact
psql ai_impact -f db/schema.sql -f db/views.sql
psql ai_impact -f db/seed_demo.sql      # optional: synthetic demo data

python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export DATABASE_URL=postgresql://localhost:5432/ai_impact
export DASHBOARD_TOKEN=change-me INGEST_TOKEN=change-me-too
uvicorn api.main:app --reload
```

The demo project is shaped like Deck V4 (id `00000000-0000-0000-0000-000000000004`). Demo numbers are synthetic.

## First project: Deck V4 (Instant Deck)

The first real project audited is Deck V4, an AI deck generator that calls the OpenAI API. Deck V4 already records its own usage, so it needs **no proxy and no code change**: the importer reads it directly, read-only.

| Deck V4 source | What it holds | Becomes |
|---|---|---|
| `instant_deck_provider_attempts` (Core DB) | One row per OpenAI request: model, tokens, cost in US cents, attempt number, request kind | One `llm_calls` row per request. `step` = request kind (`generation`, `deterministic_validation_retry`, `render_repair`); retries flagged |
| `agent_telemetry_events` (AI DB, or Core in `CORE_ONLY_RUNTIME`) | `ai.smart_deck_generation.completed` token totals per run | One `llm_calls` row per Smart Deck run |

A task is one Deck V4 operation or run, so **cost per task = cost per deck generated**. Instant Deck completion telemetry is skipped on purpose because it repeats the provider-attempt totals. Requests with an unknown outcome are skipped until they are reconciled.

```bash
export DECK_V4_CORE_DATABASE_URL=postgresql://readonly@.../deck_core   # use a read-only database user
export DECK_V4_AI_DATABASE_URL=postgresql://readonly@.../deck_ai       # optional, defaults to Core
export USD_TO_GBP=0.79                                                 # the rate you report savings at

python -m importers.deck_v4 --project-id <dashboard project uuid> --since 2026-11-01 --dry-run
python -m importers.deck_v4 --project-id <dashboard project uuid> --since 2026-11-01
```

The import is idempotent (`UNIQUE (source, source_id)`), so it can run on a schedule. Both the GBP cost and the original USD cost are stored.

What the Deck V4 data lets the detectors find:
- **Retries and repairs:** the share of spend on `deterministic_validation_retry` and `render_repair` requests, which are second payments for the same deck
- **Context size:** input tokens per generation request
- **Model choice:** which requests run on the most expensive model
- **Caching:** Deck V4 does not record cached tokens yet; adding `usage.input_tokens_details.cached_tokens` to the attempt row would make this measurable

## Professional audits

Want this run on your own AI tools, with the fixes implemented and savings verified? See the [AI Cost Audit service](https://andreacapera.com/services/ai-cost-audit) by AIStak.

## Author

Built by [Andrea Capera](https://andreacapera.com/) (AIStak).
