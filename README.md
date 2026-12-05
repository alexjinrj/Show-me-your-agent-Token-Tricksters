# HomeNest Business Coordinator

An auditable SME Business Coordinator built around **immutable snapshot isolation**, **declarative YAML workflow + SimPy simulation parity**, and a **refactored 4-pillar LangGraph AI Agent** (`State & Memory`, `Tools`, `Skills`, `Guardrails`).

---

## Core Design Principles & Invariants

1. **Read-Only Isolation (`Actual State` vs `Simulated State`)**
   - Authoritative business data lives in SQLite (`src/db/`, WAL mode + `busy_timeout=5000`). Every read by BI views, SimPy simulations, or Agent tools passes through a frozen, detached Pydantic `DataSnapshot` (`domain.snapshot_models.DataSnapshot`).
   - Agent tools (`ALLOWED_AGENT_ACCESS = {"read", "simulate", "propose"}`) and `SimulationService` runs never receive a writable business-state session.
   - Table edits, CSV replacements, and dataset resets via `/api/v1/data/*` mutate `StateStore` and call `DemoContext.refresh_base_snapshot()`. The process-wide `AgentRuntime` is **stateless** and binds each request's live `snapshot_id` dynamically at invocation time—zero runtime reconstruction or connection pool leaks.
2. **Enforced Layer Boundaries (AST-Verified)**
   - `src/domain/` imports zero outer packages (`ingest`, `db`, `agent`, `api`, `cli`).
   - Core Agent framework modules under `src/agent/` (excluding `src/agent/tools/reference/`) import zero business packages (`domain`, `ingest`, `db`, `api`, `cli`).
   - `src/api/context.py` and `src/api/views/*` import **zero** `agent.*` modules.
   - Enforced in CI by [`tests/unit/test_architecture_boundaries.py`](tests/unit/test_architecture_boundaries.py).
3. **Agent Four Core Pillars (`src/agent/`)**
   - **State & Memory** (`state.py`, `memory/store.py`): separates in-turn `AgentTurnState` from cross-turn `TurnRecord` + compact `EvidenceDigest` (<300 chars) recall within whole-turn token/character eviction (`max_turns=6`, `max_history_chars=24_000`).
   - **Unified Tools & Executor** (`tools/contracts.py`, `registry.py`, `executor.py`, `tools/reference/`): typed `ToolSpec[InT]` contracts, dynamic `ToolExecutionContext`, parallel read-only execution (`ThreadPoolExecutor(max_workers=4)`), JSON/Pydantic argument self-correction (`INVALID_ARGUMENTS`), and **3 clean Reference Tools** (`inspect_snapshot`, `query_snapshot_records`, `run_what_if_simulation`).
   - **Progressive-Disclosure Skills** (`skills/loader.py`, `coordinator/SKILL.md`, `scenario-simulation/SKILL.md`): base context loads `coordinator` + specialist index only; `activate_skill` dynamically loads the specialist playbook and unlocks its `tools` on the next round.
   - **3-Stage Guardrails** (`guardrails/{input_guard,tool_guard,output_guard,observability}.py`): input injection/budget block, non-destructive untrusted tool boundary wrapping, **pre-generation** simulation evidence verification (prevents invalid SSE token streaming), and post-turn numerical grounding audit.

---

## High-Level System Architecture

```mermaid
flowchart TD
    Browser["Browser SPA (frontend/)<br/>01 Data & BI | 02 Process Model | 03 Scenario Lab | 04 AI Insights"]
    API["FastAPI Gateway & Views (src/api/)<br/>routes/{data,simulation,agent}.py + views/"]
    Root["Composition Root<br/>DemoContext (api/context.py) + build_runtime (api/runtime.py)"]
    Agent["Stateless AgentRuntime (src/agent/)<br/>state.py | memory/ | tools/ | skills/ | guardrails/ | core/{graph,llm}.py"]
    LLM["OpenAI-Compatible /chat/completions + /models<br/>OpenAIClient & FallbackLLMClient (SSE + stream_reset)"]
    Sim["Isolated SimPy Engine<br/>SimulationService (db/) + SimulationEngine (domain/simulation/)"]
    Domain["Pure Domain & YAML Schemas (src/domain/)<br/>DataSnapshot + OperationModel + 8 Object YAMLs + 2 Process YAMLs"]
    DB["SQLite Persistence WAL (src/db/)<br/>StateStore + SQLRuntimeStore + Alembic (0001..0004, 0008)"]
    Ingest["CSV Ingestion & Mapping (src/ingest/)<br/>8 canonical schemas + custom BI tables"]

    Browser -->|JSON & SSE /api/assistant/stream| API
    API --> Root
    Root --> Agent
    Root --> Sim
    Root --> DB
    Agent -->|Stream tokens, stream_reset & tool_calls| LLM
    Agent -->|3 Reference Tools via ToolExecutor| DB
    Agent -->|What-if counterfactuals| Sim
    API --> Views["Pure Read-Only Views (api/views/)"]
    Views --> Domain
    Sim --> Domain
    API --> Ingest
    Ingest --> DB
    DB --> Domain
```

> Complete module-by-module explanations, 3-stage guardrail flow, and concurrency mechanics live in [**`docs/ARCHITECTURE_AND_COMPONENTS.md`**](docs/ARCHITECTURE_AND_COMPONENTS.md). See [**`docs/README.md`**](docs/README.md) for the documentation index.

---

## Application Entrypoints & Request Lifecycle

1. **CLI Entrypoint** (`pyproject.toml` `[project.scripts]` → `app = "cli.main:main"` in `src/cli/main.py`):
   - `uv run app serve` loads `.env` (`api.settings.load_dotenv_if_present()`), reads `Settings`, and runs `uvicorn.run("api.main:app", host, port)`.
   - `uv run app seed` initializes SQLite schema (WAL on file DBs) and seeds a CSV dataset folder into `StateStore` + base `DataSnapshot`.
   - `uv run app migrate` previews or applies Alembic migrations (`--apply`).
2. **ASGI & Lifespan Bootstrap** (`src/api/main.py` → `src/api/app.py:create_app()`):
   - Initializes `DemoContext.bootstrap(settings)` (`src/api/context.py`) and calls `build_runtime(context)` (`src/api/runtime.py`) **once** in lifespan, closing `app.state.runtime.close()` cleanly on shutdown.
   - When `OPENAI_API_KEY` is set and `BC_VALIDATE_LLM_ON_STARTUP != "0"`, probes `/models` once on cold start without blocking startup.
   - On every `/api/assistant`, `/api/assistant/stream`, and `/api/assistant/status` call, `src/api/routes/agent.py` reads the current `context.base_manifest()` and injects live `snapshot_id` + timestamps into the stateless `AgentRuntime`.

---

## Workspace & API Surface Overview

### Frontend Pages (`frontend/index.html` + `frontend/app.js`)

| Tab | Page ID | Purpose | Key Backend APIs |
| :--- | :--- | :--- | :--- |
| **01 Data & BI** | `overview` | Executive KPIs, charts, 8 canonical table CRUD/CSV replace, custom BI CSV tables | `GET /api/overview`, `GET/POST/PUT/DELETE /api/v1/data/*`, `POST /api/v1/data/reset` |
| **02 Process Model** | `operations` | OOP Object Hydration, node queue depth/drain math, shared resource pools & stock gate, object journey tracer | `GET /api/processes`, `GET /api/v1/operation-model`, `GET /api/overview` |
| **03 Scenario Lab** | `simulation` | Standalone 1-click presets (`+1/+2 workers`, `Expedite Supplier -3d`), custom session fork/event builder, side-by-side comparison, step trace & Dr/Cr playback | `POST /api/sessions*`, `POST /api/sessions/{id}/run`, `POST /api/compare` |
| **04 AI Insights** | `assistant` | Real-time SSE token streaming, `stream_reset` recovery, live tool-call progress strip, DOM-safe Markdown, clickable Evidence cards, LLM health probe | `POST /api/assistant/stream`, `POST /api/assistant`, `GET /api/assistant/runs/{id}`, `GET /api/assistant/status` |

---

## Repository Directory Layout

```text
├── src/
│   ├── domain/       # Pure domain models, 8 object YAMLs, 2 process YAMLs, OperationModel, SimPy engine
│   ├── ingest/       # CSV validation, column/activity mapping, AdventureWorks mapping config
│   ├── db/           # SQLite WAL engine, StateStore, TableManager, SimulationService, SQLRuntimeStore, Alembic
│   ├── agent/        # Stateless runtime, state.py, memory/, core/{graph,llm}.py, guardrails/, skills/, tools/
│   ├── api/          # FastAPI app (`main.py`, `app.py`, `context.py`, `runtime.py`), `routes/`, `views/`
│   └── cli/          # Operational CLI (`app serve`, `seed`, `migrate`)
├── frontend/         # Zero-build 4-page SPA (`index.html`, `app.js`, `styles.css`)
├── datasets/         # Built-in datasets (`adventureworks_demo/`, `synthetic_sme/`, `northwind_mini/`) & `generators/`
├── tests/            # `unit/`, `integration/`, `simulation/`, `api/`, `e2e/`, `frontend/`
├── docs/             # Architecture reference (`ARCHITECTURE_AND_COMPONENTS.md`) & active docs
└── .local/           # Git-ignored SQLite database (`.local/state.db`) & runtime artifacts
```

---

## Quick Start

Requires Python 3.12 (`>=3.12,<3.13`), [uv](https://docs.astral.sh/uv/getting-started/installation/), and Node.js.

```bash
uv python install 3.12
uv sync --locked --all-groups
cp .env.example .env          # Optional: add OPENAI_API_KEY for AI Insights
uv run app serve
```

Open <http://127.0.0.1:8000>. BI dashboards, Process Model, and Scenario Lab simulations all run offline without an LLM key.

### Environment Variables (`.env.example`)

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` | unset / OpenAI / `gpt-4o-mini` | Primary OpenAI-compatible `/chat/completions` endpoint |
| `OPENAI_FALLBACK_MODEL`, `OPENAI_FALLBACK_BASE_URL`, `OPENAI_FALLBACK_API_KEY` | unset | Optional automatic failover model/endpoint on `LLMError` |
| `BC_VALIDATE_LLM_ON_STARTUP` | `1` | Probe `/models` during FastAPI lifespan startup (`0` skips probe) |
| `BC_DB_PATH`, `BC_HOST`, `BC_HOST_PORT`, `BC_DEMO_DATA_DIR` | `.local/state.db`, `127.0.0.1`, `8000`, `datasets/adventureworks_demo` | Database, server bind, and initial dataset settings |
| `BC_UPLOAD_TOKEN` | unset | Optional `X-Upload-Token` header guard for table mutations |

---

## Verification & Code Review Checklist

```bash
uv run ruff check src tests datasets/generators        # Lint & style check
uv run mypy src                                        # Strict static typing across all src/ modules
uv run pytest -q                                       # Unit, integration, simulation, API & E2E tests
node --check frontend/app.js                           # JS syntax check
node --test tests/frontend/*.test.cjs                  # Frontend SSE streaming, stream_reset & XSS tests
```

Key files for reviewers (Carbon):
1. **AST Layer Boundaries**: [`tests/unit/test_architecture_boundaries.py`](tests/unit/test_architecture_boundaries.py)
2. **State & Cross-Turn Memory**: [`src/agent/state.py`](src/agent/state.py), [`src/agent/memory/store.py`](src/agent/memory/store.py), [`src/db/runtime_store.py`](src/db/runtime_store.py)
3. **Tools, Reference Pack & Progressive Skills**: [`src/agent/tools/contracts.py`](src/agent/tools/contracts.py), [`src/agent/tools/registry.py`](src/agent/tools/registry.py), [`src/agent/tools/executor.py`](src/agent/tools/executor.py), [`src/agent/tools/reference/`](src/agent/tools/reference/), [`src/agent/skills/loader.py`](src/agent/skills/loader.py)
4. **3-Stage Guardrails & Pre-Generation Verification**: [`src/agent/guardrails/`](src/agent/guardrails/)
5. **Stateless Concurrency, Disconnect Cancel & Streaming**: [`src/agent/runtime.py`](src/agent/runtime.py), [`src/agent/core/graph.py`](src/agent/core/graph.py), [`src/agent/core/llm.py`](src/agent/core/llm.py), [`src/api/routes/agent.py`](src/api/routes/agent.py)
6. **Frontend SSE, `stream_reset` & Scenario Lab**: [`frontend/app.js`](frontend/app.js)
