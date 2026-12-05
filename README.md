# HomeNest Business Coordinator

A demo "operations cockpit" for a small business. You load the company's data (orders,
purchases, stock, customers, suppliers, staff, opening balances), and the app lets you:

1. **See it** — KPI dashboard and the imported tables (read-only).
2. **See where work is stuck** — every order is placed on a step of its business process
   (order-to-cash, procure-to-pay), so you can see queues and bottlenecks per step.
3. **Try changes safely** — run "what if we add one warehouse worker?" simulations on a copy of
   the data and compare against a baseline.
4. **Ask questions** — an AI assistant answers using the same numbers, through read-only tools over the snapshot (plus optional public web search).

## How it fits together

```text
 CSV files ──► db/ingest/ (validate) ──► SQLite ──► db/snapshots ──► frozen DataSnapshot
                                                            │
             ┌──────────────────────┬───────────────────────┼─────────────────────────┐
             ▼                      ▼                       ▼                         ▼
   domain/snapshot/         domain/analytics/        domain/simulation/       agent/ (LLM + 4 tools)
   (8 tables)               (operation model, KPIs,  (SimPy what-if runs)     reads the same tables,
                             AI data catalog)                                 metrics and simulator
             │                      │                       │                         │
             └──────────────────────┴───────────┬───────────┴─────────────────────────┘
                                                ▼
                                api/ (FastAPI) ──► frontend/ (4 tabs)
```

The one rule everything follows: **the database is the company's state; everyone else reads a
snapshot of it.**

- Only one thing writes the business tables: importing a whole dataset (all 8 CSV files,
  `db/ingest/importer.py`). The files are validated together and replace the tables in one
  transaction, or nothing changes. Each import publishes a new frozen `DataSnapshot`.
- There is no row editing. The workflow is **import → analyse**; "what if" changes happen only
  inside a simulation, on a copy.
- Pages, simulations and AI tools only ever get a `DataSnapshot` (AI tools get a
  `load_snapshot(id)` function, not the store). They cannot change real data, and
  `tests/unit/test_architecture_boundaries.py` fails if `agent/` imports the write side.
- Simulations and the AI do write their *own* records (scenario sessions, run results, agent
  runs, tool audit), in separate tables. They never touch the business tables.

## The four tabs

| Tab | What you see | Backed by |
| :--- | :--- | :--- |
| 01 Data & BI | KPIs, charts, the 8 imported tables (read-only); import a dataset or load a demo | `api/views/dashboard.py`, `api/views/data_explorer.py`, `db/ingest/importer.py` |
| 02 Process Model | Each process step with its queue, blocked orders, staff load, stock gates | `domain/analytics/operation_model.py` + `domain/process/yaml/processes/*.yaml` |
| 03 Scenario Lab | Baseline vs. changed scenario, step-by-step trace with accounting entries | `domain/simulation/`, `db/simulation_store.py` |
| 04 AI Insights | Chat with streamed answers and clickable evidence | `agent/`, `api/routes/agent.py` |

## Source layout

```text
src/
├── domain/      Pure business logic, no database, no web, no LLM
│   ├── model_types.py, serialization.py   shared types; canonical JSON / hashing / parsing
│   ├── snapshot/     models.py (DataSnapshot, the frozen view everything reads)
│   │                 tables.py (snapshot → the 8 canonical tables)
│   ├── process/      yaml/processes/ (order_to_cash, procure_to_pay), yaml/objects/,
│   │                 definitions.py (YAML schema), catalog.py (load → RuntimeProcessCatalog),
│   │                 object_schema.py (YAML field checks), order_status.py (CSV status → step)
│   ├── analytics/    operation_model.py (orders on steps → queues, bottlenecks),
│   │                 metrics.py (KPIs), catalog.py + query.py (what the AI can query)
│   └── simulation/   engine.py (SimPy), state.py (working copy), scenarios.py, models.py
├── db/          Everything that touches SQLite
│   ├── engine.py               connection, schema, migrations (+ migrations/, alembic.ini)
│   ├── tables/                 ORM tables by writer: business, snapshots, simulation, agent
│   ├── ingest/                 the only write side: contract.py (the 8 files and their
│   │                           columns), csv_validation.py, importer.py (dataset → tables)
│   ├── snapshots.py            read side: SnapshotStore publishes / loads DataSnapshots
│   ├── simulation_store.py     Scenario Lab sessions and run results
│   └── agent_store.py          AI run history and tool-call audit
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
  - `describe_tables`: the data catalog (`domain/analytics/catalog.py`). It covers the 8 imported
    tables plus 4 views computed by the operation model (`process_orders`, `process_steps`,
    `resource_pools`, `stock_positions`), with column meanings, value ranges and relations.
  - `query_snapshot_records`: one structured query (`domain/analytics/query.py`) over one
    dataset. It can filter, follow a relation (`expand`), group (optionally by day/week/month),
    aggregate (count/sum/avg/min/max), sort and page. It is a JSON query, not SQL, so it can
    only read the snapshot.
  - `diagnose_bottleneck`: why a step is stuck, in one call (`domain/analytics/diagnosis.py`):
    ranked causes with numbers (stock shortage per SKU and whether open purchase orders cover it,
    staff capacity and hours to clear, overdue orders).
  - `list_simulation_levers` / `run_what_if_simulation`: every operation-model parameter a
    scenario can change (`domain/simulation/levers.py`: staff per pool, hours per step, payment
    terms, supplier delivery dates, stock arrivals, extra orders), and a baseline vs. changed run
    with up to 8 changes, reporting metric deltas and which steps end with more or fewer orders.
  - `web_search` (only with `TAVILY_API_KEY`): public web facts, cited, marked as external.

  All of these use the same rows and KPI definitions as the dashboard.
- **Skills** (`agent/skills/*/SKILL.md`): the base prompt lists specialist skills; the model calls
  `activate_skill("scenario-simulation")` to load that playbook and unlock the simulation tools.
- **Guardrails** (`agent/guardrails/`): block prompt-injection input; keep questions on the
  business (`topic_guard.py`: regex first, then embedding similarity when `EMBEDDING_*` is set);
  mark tool data as untrusted;
  check simulation evidence *before* the model can describe it; audit that numbers in the reply
  appear in the evidence.
- **Budgets** never end a turn silently: when rounds, tool calls or time run out, or the model
  returns an empty answer, it gets one more call with no tools and must answer from the evidence
  it has.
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
| `LLM_MAX_OUTPUT_TOKENS` | `8192` | Output budget per model call, including a reasoning model's hidden thinking |
| `EMBEDDING_API_KEY`, `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL` | unset | Semantic check of the off-topic guardrail (any OpenAI-compatible `/embeddings`); regex only when unset |
| `TAVILY_API_KEY` | unset | If set, the assistant gets a `web_search` tool (public web, cited, marked as external; only the query is sent) |
| `BC_UPLOAD_TOKEN` | unset | If set, dataset imports require an `X-Upload-Token` header; if unset, imports work only when serving on localhost |

## Checks

```bash
uv run ruff check src tests datasets/generators
uv run mypy src
uv run pytest -q
node --test tests/frontend/*.test.cjs
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (request flow, API list, agent
internals) and [docs/DATA_IMPORT.md](docs/DATA_IMPORT.md) (CSV contract).
