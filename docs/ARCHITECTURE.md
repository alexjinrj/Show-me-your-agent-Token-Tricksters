# Architecture

Read the [README](../README.md) first for what the app does and the source layout. This page
covers how a request flows, where each number comes from, and the agent's internals.

## 1. Startup

1. `uv run app serve` (`cli/main.py`) loads `.env` and starts `uvicorn api.main:app`.
2. `api/app.py:create_app()` runs a lifespan that:
   - builds `DemoContext` (`api/context.py`): SQLite engine (WAL, `busy_timeout=5000`), schema,
     seeds the demo dataset if the DB is empty, loads the two process YAMLs, and publishes the
     first `DataSnapshot`;
   - builds one `AgentRuntime` (`api/runtime.py`): registry with `activate_skill` + 4 tools,
     `ToolExecutor` wired to `db/agent_store.AgentStore` for scope checks and audit, LLM client from env;
   - optionally probes the LLM `/models` endpoint;
   - on shutdown, closes the LLM HTTP clients.

## 2. State model: database → snapshot → readers

```text
                     WRITE SIDE (only these change business data)
8 CSV files ──► db/ingest: csv_validation ──► CsvImporter.import_dataset
                (all validated first; replaced in one transaction, or nothing)
                                                              ▼
                       SQLite business tables  (= the company's current state)
                                                              │
                              DemoContext.refresh_base_snapshot() → SnapshotStore.create_snapshot
                                                              ▼
                       DataSnapshot  (frozen copy, content-hashed, stored by ID)
                                                              │
                     READ SIDE (gets a snapshot, never a database handle)
         ┌─────────────────┬──────────────────┬───────────────┴───────────┐
         ▼                 ▼                  ▼                           ▼
   dashboard / tables  operation model   simulation engine      AI tools via load_snapshot(id)
```

| Layer | What it is | Who writes it |
| :--- | :--- | :--- |
| Business tables (`db/tables/business.py`) | Customers, items, stock, orders… the real state, plus `dataset_imports` (which dataset is loaded, so the label survives a restart) | Dataset import only |
| Snapshots (`state_snapshots`, `snapshot_records`) | Frozen copies, one per publish; old ones stay readable so an agent run or a simulation session can still point at the data it used | `db/snapshots.SnapshotStore.create_snapshot` |
| Side records (`db/tables/simulation.py`, `agent.py`) | Simulation sessions/runs/results, agent runs, tool-call audit | Scenario Lab, AI runtime |

Rules that keep this true:

- After an import, `api/routes/data.py` calls `refresh_base_snapshot()`. New page loads and new
  AI turns read the new snapshot; an AI turn already running keeps its own `snapshot_id`.
- The AI runtime is given `DemoContext.load_snapshot`, a read-only function. `agent/` may not
  import `db.ingest`, `db.tables`, `db.engine`, `db.snapshots` or `sqlalchemy` (architecture test).
- Simulations receive the `DataSnapshot` object. Inside, `domain/simulation/state.py` copies it
  into a mutable `SimulationState` working copy, so the run can change that freely. After the run
  the snapshot is hashed again (`snapshot_fingerprint`), and `actual_state_unchanged` reports
  whether it is still identical.
- There is no row editing and there are no custom tables. Data changes only by importing a whole
  dataset again; "what if" changes happen only inside a simulation's working copy.

## 3. Where each number comes from

| Number | Defined in | Used by |
| :--- | :--- | :--- |
| Table rows (8 canonical tables) | `domain/snapshot/tables.build_tables` | Data & BI tables, dashboard, `query_snapshot_records` |
| What the AI can query: datasets, column meanings, relations | `domain/analytics/catalog.py` (+ `query.py` to run a query) | `describe_tables`, `query_snapshot_records` |
| Order value, backlog, overdue, fulfilment rate | `domain/analytics/metrics.sales_summary` | Dashboard headline, `inspect_snapshot` |
| Reorder candidates / stock risk | `domain/analytics/metrics.inventory_risk` | Dashboard, `inspect_snapshot` |
| Queues, blocked orders, drain hours, resource load | `domain/analytics/operation_model.OperationModel` | Process Model tab, `inspect_snapshot`, the 4 `process_*`/`resource_pools`/`stock_positions` AI datasets |
| Why a step is stuck (ranked causes) | `domain/analytics/diagnosis.diagnose` | `diagnose_bottleneck` |
| What a scenario can change, current values | `domain/simulation/levers.simulation_levers` | `GET /api/v1/simulation/levers`, `list_simulation_levers` |
| Simulation deltas | `domain/simulation/engine.run_simulation` | Operations What-if, `run_what_if_simulation` |

If the assistant and the UI ever disagree on a number, the bug is in one of these modules,
not in the caller.

## 4. HTTP API

| Router | Endpoints |
| :--- | :--- |
| `routes/data.py` | `GET /api/overview`, `/api/processes`, `/api/v1/operation-model`, `/api/snapshot`; `GET /api/v1/data/` `tables`, `schemas`, `tables/{id}/template`; `POST /api/v1/data/import` (8 CSV files), `POST /api/v1/data/import/demo` |
| `routes/simulation.py` | `GET /api/v1/simulation/levers`; `POST /api/sessions`, `GET /api/sessions/{id}`, `POST /api/sessions/{id}/events` (staff, step duration, process parameter, supplier delivery, stock arrival, new order), `/events/preset`, `/fork`, `/run`, `POST /api/compare` |
| `routes/agent.py` | `POST /api/assistant`, `POST /api/assistant/stream` (SSE), `GET /api/assistant/runs/{id}`, `GET /api/assistant/status` |

## 5. Agent internals (`src/agent/`)

```text
runtime.py          AgentRuntime: per-conversation lock, global concurrency cap, run()/stream()
state.py            AgentTurnState (in-turn), TurnRecord + EvidenceDigest (cross-turn)
core/graph.py       the LangGraph loop (diagram in the module docstring)
core/llm.py         OpenAI-compatible client, fallback client, streaming with stream_reset
tools/contracts.py  ToolSpec, ToolExecutionContext, RuntimeToolResult
tools/registry.py   which tools are visible given the active skills
tools/executor.py   one call → one audited result; error codes the model can act on
tools/reference/    the business tools: snapshot, diagnosis, simulation, web (the only agent
                    code that imports domain/db)
skills/             SKILL.md files + activate_skill
guardrails/         input_guard, topic_guard (off-topic: regex + embeddings), tool_guard,
                    output_guard, observability
memory/store.py     digest extraction and history assembly within a character budget
```

**Turn budget** (`guardrails/input_guard.RuntimeLimits`): 10 model rounds, 24 tool calls,
150 s (soft), 120k context characters, 24k characters per tool result. Running out of rounds,
tool calls or time, or an empty model answer (a reasoning model that spent its whole output
budget thinking), does not fail the turn: `call_model` makes one more call with no tools and
`WRAP_UP_PROMPT`, so the user always gets an answer from the evidence gathered so far.

**Streaming and cancellation.** `stream()` runs the graph in a worker thread. `bind_turn_io`
attaches an event sink (tokens, `tool_start`, `tool_result`, `stream_reset`) and a cancel flag
for that thread. When the browser disconnects, the flag is set and the loop stops before the
next model call or tool batch.

**Fallback.** If the primary LLM fails before emitting any token, the fallback model answers
silently. If it fails mid-answer, a `stream_reset` event tells the frontend to clear the
partial bubble first.

**Concurrency.** A second request on the same `conversation_id` while one is running gets
HTTP 409; up to 4 different conversations run in parallel.
