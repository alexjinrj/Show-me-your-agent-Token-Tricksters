# HomeNest — Technical Architecture

**Token Tricksters | Technical documentation for judges | 27 September 2026**

HomeNest is a decision-support prototype for a small distributor. It loads traceable business records, gives users deterministic sales, inventory and CRM evidence, and runs isolated what-if simulations before they compare an intervention with a baseline. The [hosted demo](https://13.212.79.117/) is accessed through a browser; access credentials are supplied separately.

## 1. System design

```text
CSV + manifest ──inspect / validate / commit──> SQLite Actual State
                                                    │
                                          immutable SnapshotBundle
                                            ├──────────────┐
                                            ▼              ▼
                                 deterministic tools   YAML process definitions
                                  (sales/CRM/stock)      + SimPy simulation
                                            │              │
                                            └──────┬───────┘
                                                   ▼
                                   FastAPI + persisted runs/audit
                                      │                  │
                                 browser UI       optional Agent
                                                  (OpenClaw Gateway)
```

| Component | Implementation and responsibility |
|---|---|
| Data loader (`src/load_data`) | Resolves CSV fields, validates whole files, tracks lineage and imports accepted records. An inspection request does not change Actual State; commit requires an import token. |
| Enterprise State (`src/enterprise_state`) | SQLAlchemy models and storage for business rows, immutable snapshot records, simulation sessions/runs/results, CRM proposals, Agent runs and tool-call audit. SQLite is used for the demo; Alembic manages the schema. |
| Simulation core (`src/core`) | Pydantic snapshot/state contracts, validated YAML process definitions, and a generic SimPy engine for Order-to-Cash and Procure-to-Pay. The engine receives a detached snapshot with no database session. |
| Business tools (`src/tools`) | Deterministic sales, inventory, CRM, intervention and comparison operations. Business numbers come from these tools and the simulator. |
| Agent runtime (`src/agent_runtime`) | Optional OpenClaw Gateway integration; registered tool schemas, bounded execution and trace persistence. The Agent selects tools and explains returned evidence. |
| Interfaces (`src/interfaces`) | FastAPI routes, MCP handoff and the HTML/CSS/JavaScript browser UI. The application composes the stores, simulator, tools and optional Agent at startup. |

## 2. Data contract and isolation

The bundled AdventureWorks-based fixture contains **500 sales orders, 50 purchase orders, 40 items, 486 customers and 8 suppliers**, with inventory, resources and opening balances. Its source manifest records URLs, file hashes and transformations. Records distinguish `source`, `derived` and `synthetic` values; SGD adaptation, staffing and inserted exceptions are demo assumptions.

An import creates the authoritative **Actual State**. A `SnapshotManifest` identifies its contents by hash; a frozen `SnapshotBundle` carries the records used by tools and simulations. `SnapshotRecord` preserves lineage. A scenario is stored as a `simulation_session` plus explicit `simulation_events`; a run stores its result and trace separately. CRM proposals and Agent/tool audits are also separate records. Running a scenario does not update the business rows. The API checks the Actual State manifest hash before and after a run and reports `actual_state_unchanged`.

## 3. Representative execution paths

**Data ingestion.** `POST /api/v1/data/uploads/inspect` validates a proposed file without committing it. `POST /api/v1/data/uploads/commit` validates the import token, imports the file, refreshes the base snapshot and rebuilds the runtime context. `GET /api/snapshot` exposes the current snapshot for the demo.

**What-if analysis.** A client creates a session (`POST /api/sessions`), adds an allowed scenario event (`POST /api/sessions/{id}/events`) or forks an existing session (`POST /api/sessions/{id}/fork`), then runs it (`POST /api/sessions/{id}/run`). Validated YAML defines the process activities; SimPy applies the scenario to the detached snapshot under shared inventory and resource constraints. `POST /api/compare` runs baseline and alternative specs and returns metric differences, including fulfilment, wait time, stockouts, inventory and financial measures. A `SimulationRunResult` records the snapshot hash, process-definition version/hash, scenario-event hash, horizon, random seed, result hash, event trace, accounting impacts and checkpoints. Given the same inputs and seed, the engine can reproduce the result hash.

**Agent-assisted investigation.** `POST /api/assistant` accepts a user message and optional conversation/session/run references. When the Gateway is configured, the runtime offers the registered tool catalogue; the executor accepts only `read` and `simulate` tools, checks snapshot scope, validates arguments and audits each call. Its result envelope carries a status, optional `actual`/`simulated` state type, reference ID, data or a sanitized error. The runtime caps an invocation at 8 model rounds and 16 tool calls by default. `GET /api/assistant/runs/{id}` retrieves the persisted trace. The deterministic application and browser remain usable without the Gateway.

**Human decision boundary.** CRM service cases are derived from order exceptions, not customer-submitted complaints. `POST /api/v1/crm/proposals` records a proposed resolution; `POST /api/v1/crm/proposals/{id}/decision` records an explicit approve/reject decision. Neither endpoint sends customer messages, issues refunds or changes shipments.

## 4. Deployment, verification and scope

The implementation uses **Python 3.12, FastAPI/Pydantic, SQLAlchemy/Alembic/SQLite, SimPy/YAML, and browser-native HTML/CSS/JavaScript**. The hosted entrance applies HTTP Basic authentication. The application is a single-company demo without built-in multi-user roles or tenant isolation.

Repository tests cover ingestion, snapshot isolation, process contracts, reproducibility, API flows, tool dispatch and CRM review. `scripts/smoke_local.py` checks key browser/API paths against a temporary database without an LLM credential. Simulated improvements are counterfactual predictions under the configured assumptions, not proof of a real-world cause or a guaranteed business outcome. Setup and full endpoint details are in the [README](../README.md).
