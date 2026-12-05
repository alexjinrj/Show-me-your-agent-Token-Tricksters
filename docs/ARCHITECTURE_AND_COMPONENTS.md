# Architecture & Component Reference

Authoritative technical reference for **HomeNest Business Coordinator** reflecting the refactored 4-pillar Agent architecture and decoupled data/simulation core.

---

## 1. System Context, Boot Chain & Data Lifecycle

### Boot Sequence (`serve`)

1. `pyproject.toml` exposes `app = "cli.main:main"` (`src/cli/main.py`).
2. `app serve` loads `.env` (`api.settings.load_dotenv_if_present()`) and launches `uvicorn api.main:app` (`src/api/main.py`).
3. `src/api/app.py:create_app()` installs `DecimalJSONResponse` (`src/api/encoding.py`) and runs a FastAPI `asynccontextmanager` lifespan:
   - `DemoContext.bootstrap(settings)` (`src/api/context.py`) configures SQLite (`make_engine` with WAL + `busy_timeout=5000` on file DBs, `create_schema`), seeds `settings.demo_data_dir` if empty, loads YAML process definitions (`RuntimeProcessCatalog`), and freezes the initial `DataSnapshot`.
   - `build_runtime(context)` (`src/api/runtime.py`) registers `activate_skill` + the **3 reference tools** into `ToolRegistry`, wraps `ToolExecutor` with `SQLRuntimeStore.check_scope` and `SQLRuntimeStore.audit`, builds `OpenAIClient` / `FallbackLLMClient` (`load_llm_client_from_env()`), and returns a **stateless `AgentRuntime`** — initialized **once** per process lifetime.
   - If configured and `BC_VALIDATE_LLM_ON_STARTUP != "0"`, probes `/models` once non-blockingly via `check_llm_health(force=True)`.
   - On shutdown (`finally:` after `yield`), calls `app.state.runtime.close()` to release underlying `httpx.Client` sockets cleanly.
4. All API routers (`src/api/routes/{data,simulation,agent}.py`) and `/healthz` mount before static SPA assets (`frontend/`).

### Live Snapshot Refresh Cycle (Zero Runtime Rebuild)

Whenever `/api/v1/data/*` edits rows, replaces a CSV table, or resets a dataset:
1. `TableManager` (`src/db/table_manager.py`) validates and commits changes inside SQLite.
2. `_refresh_snapshot(context)` (`src/api/routes/data.py`) calls `context.refresh_base_snapshot()`, publishing a new immutable `DataSnapshot` anchored to `max(latest_business_timestamp(), now(UTC))`.
3. Every Agent request reads `context.base_manifest()` at request time (`src/api/routes/agent.py`) and passes the live `snapshot_id` + timestamps into `AgentRuntime.run()` / `.stream()`. `AgentRuntime` itself is never rebuilt on table edits.

---

## 2. Layered Dependency Boundaries

```mermaid
flowchart LR
    CLI["cli/"] --> API["api/"]
    CLI --> DB["db/"]
    API --> RefTools["agent/tools/reference/"]
    API --> DB
    API --> Domain["domain/ (pure core)"]
    AgentCore["agent/{runtime,state,core,memory,skills,guardrails,tools framework}"] -. "ToolSpec / Protocols only" .-> RefTools
    RefTools --> Domain
    RefTools --> DB
    Ingest["ingest/"] --> Domain
    DB --> Domain
    DB --> Ingest
```

Enforced strictly in [`tests/unit/test_architecture_boundaries.py`](../tests/unit/test_architecture_boundaries.py):
- `domain/` never imports `ingest`, `db`, `agent`, `api`, `cli`.
- Every module under `src/agent/` **except `src/agent/tools/reference/`** never imports `domain`, `ingest`, `db`, `api`, `cli`.
- `src/api/context.py` and `src/api/views/*` never import `agent`.
- No module under `src/agent/` defines standalone SQLAlchemy `MetaData` / `Table` objects.

---

## 3. Component Breakdown

### 3.1 `src/domain/` — Pure Domain Core

Zero dependency on SQLite, FastAPI, or LLMs.

| Module / Directory | Responsibility |
| :--- | :--- |
| `model_types.py`, `models.py`, `serialization.py` | Shared domain enums, `CanonicalModel`, `Decimal` serialization helpers |
| `source_models.py`, `state_models.py`, `snapshot_models.py` | Immutable `DataSnapshot`, `SnapshotMeta`, `SnapshotRecord`, `EnterpriseState`, and raw row schemas |
| `simulation_models.py` | `SimulationSession`, `ScenarioEvent`, `SimulationRunResult`, `EventTraceEntry`, `AccountingImpact`, `SimulationSummaryMetrics` |
| `object_schema.py` + `object_definitions/*.yaml` | Declarative object definitions for all 8 business object types (`sales_order`, `purchase_order`, `inventory_position`, `item`, `customer`, `supplier`, `resource_capacity`, `balance`) |
| `process_config.py`, `process_loader.py`, `processes.py` + `process_definitions/*.yaml` | Parses `order_to_cash.yaml` and `procure_to_pay.yaml` into `ProcessDefinition` graphs (steps, resource pools, stock gates, balanced `Dr/Cr` effects) |
| `operation_model.py` | `OperationModel.from_snapshot`: hydrates Sales & Purchase Orders onto YAML workflow steps, calculating queue depth, drain hours, shared resource pools, and inventory stock gates |
| `simulation/{engine,process_runtime,scenarios,state}.py` | Deterministic SimPy discrete-event engine running over detached snapshots with balanced double-entry accounting |

### 3.2 `src/ingest/` — CSV Validation & Mapping

| Module | Responsibility |
| :--- | :--- |
| `csv_ingestion.py` | Schema inspection, column/type validation, duplicate/FK checks, provenance tagging |
| `mapping.py`, `mapping_assistant.py`, `mappings/adventureworks-v1.yaml` | Declarative YAML object/activity mapping compiler (`ActivityInvocation` self-contained without `db` dependency) |

### 3.3 `src/db/` — SQLite Persistence, Migrations & Stores

| Module | Responsibility |
| :--- | :--- |
| `database.py` | SQLite engine builder enabling `PRAGMA foreign_keys=ON`, `journal_mode=WAL`, `synchronous=NORMAL`, and `busy_timeout=5000` on file DBs; Alembic runner |
| `orm_base.py`, `models.py`, `actual_rows.py`, `snapshot_rows.py`, `runtime_rows.py` | Clean 21-table SQLAlchemy schema (`agent_runs`, `tool_call_audit`, `simulation_*`, `custom_tables`, and actual/snapshot tables — zero orphan CRM/Workbench tables) |
| `migrations/versions/` | Clean Alembic chain `0001_actual_state` → `0002_simulation` → `0003_sales_tool_audit` → `0004_agent_runs` → `0008_custom_tables`, matching `create_schema(engine)` identically |
| `store.py` | `StateStore`: seeds datasets, updates authoritative rows, computes `latest_business_timestamp()`, freezes immutable `DataSnapshot`s |
| `table_manager.py` | Canonical table row CRUD / CSV replace (with cascade validation) and custom BI table lifecycle |
| `simulation_store.py` | `SimulationService`: persists sessions/events/runs, executes isolated SimPy comparisons |
| `runtime_store.py` | `SQLRuntimeStore` implementing `ConversationMemoryStore`: persists `agent_runs`, reconstructs `TurnRecord` + `EvidenceDigest` history (`recent_turns`), checks snapshot scope, and writes single unified `tool_call_audit` rows |

---

### 3.4 `src/agent/` — Refactored 4-Pillar Agent Architecture

```text
src/agent/
├── __init__.py             # Public exports (AgentRuntime, LLM clients, Tool framework)
├── runtime.py              # Stateless singleton facade (run, stream, check_llm_health, close)
├── state.py                # AgentTurnState, TurnRecord, EvidenceDigest contracts
├── core/
│   ├── graph.py            # 6-node LangGraph StateGraph + cancellation & pre-gen verifier hooks
│   └── llm.py              # OpenAIClient & FallbackLLMClient (complete, stream_complete, stream_reset, close)
├── memory/
│   └── store.py            # ConversationMemoryStore Protocol, extract_evidence_digests, build_context_messages
├── tools/
│   ├── contracts.py        # ToolSpec[InT], ToolExecutionContext, RuntimeToolResult, AccessMode
│   ├── registry.py         # ToolRegistry (active-skill schema filtering)
│   ├── executor.py         # ToolExecutor (parallel read fan-out, INVALID_ARGUMENTS self-correction, unified audit)
│   └── reference/
│       ├── snapshot_tools.py   # inspect_snapshot, query_snapshot_records
│       └── simulation_tools.py # run_what_if_simulation (verifier="matched_simulation")
├── skills/
│   ├── loader.py               # YAML Frontmatter (name, description, tools) + activate_skill tool
│   ├── coordinator/SKILL.md    # Base prompt & direct non-defensive style rules
│   └── scenario-simulation/SKILL.md # Progressive specialist playbook unlocking run_what_if_simulation
└── guardrails/
    ├── input_guard.py      # RuntimeLimits (8 rounds, 16 tools, 90s, 120k context, 24k output) & injection check
    ├── tool_guard.py       # Non-destructive untrusted boundary + security audit + output clamp
    ├── output_guard.py     # Pre-generation verify_tool_evidence + check_numerical_grounding audit
    └── observability.py    # summarize_run (elapsed_ms, token counts, active_skills, fallback usage)
```

#### LangGraph 6-Node Control Flow (`src/agent/core/graph.py`)

```mermaid
flowchart LR
    Start([START]) --> IG["input_guard<br/>scope, LLM readiness, injection & length block"]
    IG -->|blocked / disabled / cancelled| Fin
    IG -->|running| PC["prepare_context<br/>live snapshot block + EvidenceDigest cross-turn memory"]
    PC --> CM["call_model<br/>dynamic tool schemas by active_skills + SSE stream"]
    CM -->|pending_tool_calls| ET["execute_tools<br/>activate_skill + parallel read fan-out + 1 save/round"]
    ET -->|running| GT["guard_tool_outputs<br/>untrusted boundary + PRE-GENERATION verifier"]
    ET -->|error / cancelled| Fin
    GT -->|valid| CM
    GT -->|blocked evidence| Fin
    CM -->|final reply / error| Fin["finalize<br/>numerical grounding audit + EvidenceDigest + observability"]
    Fin --> End([END])
```

#### Key Runtime Engineering Mechanisms
1. **Per-Conversation Mutex + Global Semaphore + Disconnect Cancellation (`src/agent/runtime.py`)**:
   - `AgentRuntime._acquire_turn_slot()` acquires a `BoundedSemaphore(4)` and a per-`conversation_id` non-blocking `Lock`: concurrent requests on the **same** `conversation_id` immediately return HTTP `409 Conflict`, while **different** conversations execute in parallel up to 4 concurrent turns.
   - `stream()` binds a per-request `cancel_event = threading.Event()` into the worker thread; if the SSE client disconnects (`finally:` in generator), `cancel_event.set()` immediately aborts chunk streaming and upcoming rounds and releases both locks cleanly.
2. **Stream Reset on Mid-Stream Failover (`src/agent/core/llm.py`)**:
   - If the primary LLM fails before streaming any token, `FallbackLLMClient` fails over silently.
   - If the primary LLM fails **after** emitting partial tokens, `FallbackLLMClient` invokes `on_reset("fallback_retry")`, emitting `{"type": "stream_reset"}` on the SSE wire so `frontend/app.js` wipes the partial bubble cleanly before rendering the fallback response.
3. **3 Reference Tools (`src/agent/tools/reference/`)**:
   - `inspect_snapshot` (`access="read"`, `skill_tags=("core",)`): Snapshot KPIs, backlog summary, low-stock alerts, cash/AR/AP balances, and `OperationModel` bottlenecks.
   - `query_snapshot_records` (`access="read"`, `skill_tags=("core",)`): Allowlisted filtering (`eq`, `in`, `gte`, `lte`, `contains`), sorting, `group_by` aggregation, and pagination (`limit <= 50`) across all 8 canonical tables.
   - `run_what_if_simulation` (`access="simulate"`, `skill_tags=("scenario-simulation",)`, `verifier="matched_simulation"`): Unlocked only after `activate_skill("scenario-simulation")`; creates Baseline + forked Alternative sessions on `ctx.snapshot_id`, injects warehouse/PO events, executes matched SimPy runs, and verifies `actual_state_unchanged == True`.

---

### 3.5 `src/api/` & `src/cli/` — HTTP Gateway, Views & CLI

- **Views (`src/api/views/`)**: Pure read-only transformations importing zero `agent.*` code:
  - `dashboard.py` (`BusinessDashboardService`): computes Sales pipeline KPIs, overdue order count, inventory low-stock grading, balances, and operations summary directly from `DataSnapshot`.
  - `data_explorer.py` (`build_data_tables`), `processes.py` (`load_all_processes`).
- **25 Active FastAPI Routes** (`src/api/routes/` + `/healthz`):
  - `data.py`: `GET /api/overview`, `GET /api/processes`, `GET /api/v1/operation-model`, `GET /api/snapshot`, plus 10 `/api/v1/data/*` table/row/CSV/reset endpoints.
  - `simulation.py`: `POST /api/sessions`, `GET /api/sessions/{id}`, `POST /api/sessions/{id}/events`, `POST /api/sessions/{id}/events/preset`, `POST /api/sessions/{id}/fork`, `POST /api/sessions/{id}/run`, `POST /api/compare`.
  - `agent.py`: `POST /api/assistant`, `POST /api/assistant/stream`, `GET /api/assistant/runs/{agent_run_id}`, `GET /api/assistant/status?verify=bool`.

---

### 3.6 `frontend/` — 4-Page Browser SPA

Zero-build vanilla HTML/CSS/JS (`frontend/index.html`, `frontend/app.js`, `frontend/styles.css`):
- **01 Data & BI (`overview`)**: Executive KPIs (Current order value, Backlog, Reorder candidates, Cash balance, Fulfilment rate, Overdue orders), 4 BI charts, and full table/CSV/custom-table manager.
- **02 Process Model (`operations`)**: Live `OperationModel` node queues, resource pool load bars, stock gates, and OOP object tracer.
- **03 Scenario Lab (`simulation`)**: Standalone 1-click what-if presets, 3-step stepper, manual session/event builder, baseline vs alternative delta comparison, and step-by-step trace/accounting playback.
- **04 AI Insights (`assistant`)**: Reference-tool starter prompts, SSE stream consumer handling `status`, `tool_start`, `tool_result`, `token`, `stream_reset`, `done`, and `error`, XSS-safe DOM Markdown rendering (`renderMarkdownInto`), live LLM connection badge, and clickable Evidence cards linking straight to Data Tables, Process Tracer, or Scenario Lab.
