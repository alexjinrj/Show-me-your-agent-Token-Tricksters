# Documentation Index

Start here when reviewing the codebase or onboarding onto a specific module.

## Core Architecture & Component Reference

- **[ARCHITECTURE_AND_COMPONENTS.md](ARCHITECTURE_AND_COMPONENTS.md)** — Authoritative end-to-end guide covering boot entrypoints, enforced AST package boundaries, the refactored 4-pillar `src/agent/` architecture (`State & Memory`, `Tools`, `Skills`, `Guardrails`), 3 reference tools, SQLite WAL + Alembic migrations, all 25 HTTP endpoints, and the 4-page frontend SPA.

## Active Specification

- **[DATA_IMPORT.md](DATA_IMPORT.md)** — Canonical CSV schema contracts, validation rules, provenance markers (`source`, `derived`, `synthetic`), and `DataSnapshot` publishing.
