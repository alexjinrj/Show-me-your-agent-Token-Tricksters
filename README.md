# HomeNest Business Coordinator

A demo "operations cockpit" for a small business. You load the company's data (orders,
purchases, stock, customers, suppliers, staff, opening balances), and the app lets you:

1. **See it** — KPI dashboard and editable tables.
2. **See where work is stuck** — every order is placed on a step of its business process
   (order-to-cash, procure-to-pay), so you can see queues and bottlenecks per step.
3. **Try changes safely** — run "what if we add one warehouse worker?" simulations on a copy of
   the data and compare against a baseline.
4. **Ask questions** — an AI assistant answers using the same numbers, through four tools.

## How it fits together

```text
 CSV files ──► ingest/ (validate) ──► db/ (SQLite) ──► frozen DataSnapshot
                                                            │
             ┌──────────────────────┬───────────────────────┼─────────────────────────┐
             ▼                      ▼                       ▼                         ▼
   domain/snapshot_tables   domain/operation_model   domain/simulation/       agent/ (LLM + 4 tools)
   domain/business_metrics  (orders on YAML steps)   (SimPy what-if runs)     reads the same tables,
   (rows + KPIs)                                                              metrics and simulator
             │                      │                       │                         │
             └──────────────────────┴───────────┬───────────┴─────────────────────────┘
                                                ▼
                                api/ (FastAPI) ──► frontend/ (4 tabs)
```

The one rule everything follows: **the database is the company's state; everyone else reads a
snapshot of it.**

- Only two things write the business tables: CSV import (`StateStore.import_csv`) and row edits
  in the UI (`TableManager`). Each write publishes a new frozen `DataSnapshot`.
- Pages, simulations and AI tools only ever get a `DataSnapshot` (AI tools get a
  `load_snapshot(id)` function, not the store). They cannot change real data, and
  `tests/unit/test_architecture_boundaries.py` fails if `agent/` imports the write side.
- Simulations and the AI do write their *own* records (scenario sessions, run results, agent
  runs, tool audit), in separate tables. They never touch the business tables.

## The four tabs

| Tab | What you see | Backed by |
| :--- | :--- | :--- |
| 01 Data & BI | KPIs, charts, the 8 tables (edit rows, replace CSVs, add custom tables) | `api/views/dashboard.py`, `api/views/data_explorer.py`, `db/table_manager.py` |
| 02 Process Model | Each process step with its queue, blocked orders, staff load, stock gates | `domain/operation_model.py` + `domain/process_definitions/*.yaml` |
| 03 Scenario Lab | Baseline vs. changed scenario, step-by-step trace with accounting entries | `domain/simulation/`, `db/simulation_store.py` |
| 04 AI Insights | Chat with streamed answers and clickable evidence | `agent/`, `api/routes/agent.py` |

## Source layout

```text
src/
├── domain/      Pure business logic, no database, no web, no LLM
│   ├── snapshot_models.py      DataSnapshot (the frozen view everything reads)
│   ├── snapshot_tables.py      snapshot → the 8 canonical tables (single source of rows)
│   ├── business_metrics.py     KPI definitions (sales summary, stock risk, balances)
│   ├── order_status.py         CSV order status → process step
│   ├── process_definitions/    order_to_cash.yaml, procure_to_pay.yaml
│   ├── operation_model.py      orders placed on process steps → queues and bottlenecks
│   └── simulation/             SimPy engine that replays the YAML processes
├── ingest/      CSV inspection and row validation
├── db/          SQLite tables, StateStore (import + snapshots), TableManager (UI edits),
│                SimulationService, SQLRuntimeStore (agent run history + tool audit)
├── agent/       The AI assistant (see "The AI assistant" below)
├── api/         FastAPI app: context.py (wiring), routes/, views/ (read-only page payloads)
└── cli/         `app serve | seed | migrate`
frontend/        Plain HTML/CSS/JS, no build step
datasets/        Three demo datasets + generators
```

Layer rules (checked by `tests/unit/test_architecture_boundaries.py`): `domain/` imports nothing
from the other packages; the agent framework imports no business code (only
`agent/tools/reference/` does); `api/views/` and `api/context.py` never import `agent`.

## The AI assistant

One turn is a small loop, implemented as a LangGraph state machine in `agent/core/graph.py`:

```text
input_guard → prepare_context → call_model ⇄ execute_tools → guard_tool_outputs → … → finalize
```

- **Tools** (`agent/tools/reference/`):
  - `inspect_snapshot`: headline KPIs and bottlenecks.
  - `describe_tables`: the data catalog (`domain/data_catalog.py`). It covers the 8 imported
    tables plus 4 views computed by the operation model (`process_orders`, `process_steps`,
    `resource_pools`, `stock_positions`), with column meanings, value ranges and relations.
  - `query_snapshot_records`: one structured query (`domain/dataset_query.py`) over one
    dataset. It can filter, follow a relation (`expand`), group (optionally by day/week/month),
    aggregate (count/sum/avg/min/max), sort and page. It is a JSON query, not SQL, so it can
    only read the snapshot.
  - `run_what_if_simulation`: baseline vs. changed simulation run.

  All of these use the same rows and KPI definitions as the dashboard.
- **Skills** (`agent/skills/*/SKILL.md`): the base prompt lists specialist skills; the model calls
  `activate_skill("scenario-simulation")` to load that playbook and unlock the simulation tool.
- **Guardrails** (`agent/guardrails/`): block prompt-injection input; mark tool data as untrusted;
  check simulation evidence *before* the model can describe it; audit that numbers in the reply
  appear in the evidence.
- **Memory** (`agent/memory/`): each finished turn keeps a short digest of IDs and key numbers,
  so a follow-up like "now add two workers" can reuse the previous simulation.

## Run it

Requires Python 3.12, [uv](https://docs.astral.sh/uv/), and Node.js (frontend tests only).

```bash
uv sync --locked --all-groups
cp .env.example .env        # optional: set OPENAI_API_KEY to enable the assistant
uv run app serve            # http://127.0.0.1:8000
```

Tabs 01–03 work without an LLM key.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` | unset / OpenAI / `gpt-4o-mini` | Any OpenAI-compatible chat endpoint |
| `OPENAI_FALLBACK_MODEL`, `OPENAI_FALLBACK_BASE_URL`, `OPENAI_FALLBACK_API_KEY` | unset | Used automatically if the primary fails |
| `BC_VALIDATE_LLM_ON_STARTUP` | `1` | Probe `/models` once at startup |
| `BC_DB_PATH`, `BC_DEMO_DATA_DIR` | `.local/state.db`, `datasets/adventureworks_demo` | Database file and initial dataset |
| `BC_UPLOAD_TOKEN` | unset | If set, table edits require an `X-Upload-Token` header |

## Checks

```bash
uv run ruff check src tests datasets/generators
uv run mypy src
uv run pytest -q
node --test tests/frontend/*.test.cjs
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (request flow, API list, agent
internals) and [docs/DATA_IMPORT.md](docs/DATA_IMPORT.md) (CSV contract).
