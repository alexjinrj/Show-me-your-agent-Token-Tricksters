# Business Coordinator

An auditable SME Business Coordinator that converts validated business records into an authoritative SQLite database (`StateStore`), exposes immutable read-only views (`DataSnapshot`), and gives an AI Agent bounded **drill**, **simulate**, and **propose** tools guided by modular `SKILL.md` playbooks.

- **Strict isolation:** Simulations and Agent tools read detached `DataSnapshot` views and never mutate the business database.
- **Standard OpenAI API:** Connects to any OpenAI-compatible `/chat/completions` endpoint via `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL`.
- **Runs locally without keys:** All dashboard modules, CRM review views, and SimPy counterfactual simulations work offline without an LLM API key.

## Repository Structure

```text
├── src/
│   ├── domain/       # Canonical models (DataSnapshot, SnapshotMeta), YAML schemas, SimPy engine
│   ├── ingest/       # CSV/upload inspection, mapping, and validation
│   ├── db/           # SQLite StateStore, ORM models, Alembic migrations/, SimulationService
│   ├── agent/        # LangGraph runtime (`runtime.py`, `core/`, `governance/`, `skills/`, `tools/`)
│   ├── api/          # FastAPI app, `routes/` (data, simulation, agent), `views/`
│   └── cli/          # Local operational CLI (`app serve`, `seed`, `migrate`)
├── frontend/         # Browser SPA
├── datasets/         # Built-in demo datasets (`adventureworks_demo/`, `synthetic_sme/`, `northwind_mini/`) + `generators/`
├── tests/            # Unit, integration, API, simulation, e2e & frontend tests + `fixtures/`
├── docs/             # Current architecture & scenario specs (`docs/archive/` holds legacy notes)
└── .local/           # Git-ignored local SQLite DB (`.local/state.db`) and runtime artifacts
```

## Quick Start

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv python install 3.12
uv sync --locked --all-groups
uv run app serve
```

Open <http://127.0.0.1:8000>. On first startup, the app seeds `datasets/adventureworks_demo/` into `.local/state.db` and creates the base `DataSnapshot`.

To enable the AI assistant locally, copy `.env.example` to `.env` and fill in `OPENAI_API_KEY` (plus `OPENAI_BASE_URL` / `OPENAI_MODEL` if using another OpenAI-compatible provider).

## Useful Commands

```bash
uv run app serve                   # Start local FastAPI + frontend server (127.0.0.1:8000)
uv run app seed --data datasets/synthetic_sme --database .local/test.db
uv run app migrate                 # Preview pending DB migrations (--apply to upgrade)
```

## Verification

```bash
uv run pytest -q
uv run ruff check src tests datasets/generators
uv run mypy src
node --test tests/frontend/*.test.cjs
BC_LIVE_API_URL=http://127.0.0.1:8000 uv run pytest -m live tests/e2e/test_live_llm.py
```
