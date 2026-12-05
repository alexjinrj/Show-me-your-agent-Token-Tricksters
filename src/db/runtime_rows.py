from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from db.orm_base import Base


# Reserved now so the migration already establishes the workstream's full SQL boundary.
class SimulationSessionRow(Base):
    __tablename__ = "simulation_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    base_snapshot_id: Mapped[str] = mapped_column(ForeignKey("state_snapshots.id"))
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(String(1000), default="")
    parent_session_id: Mapped[str | None] = mapped_column(
        ForeignKey("simulation_sessions.id", name="fk_simulation_session_parent"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state_type: Mapped[str] = mapped_column(String(10), default="simulated")


class SimulationEventRow(Base):
    __tablename__ = "simulation_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    simulation_session_id: Mapped[str] = mapped_column(ForeignKey("simulation_sessions.id"))
    event_type: Mapped[str] = mapped_column(String(80))
    effective_day: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SimulationRunRow(Base):
    __tablename__ = "simulation_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    simulation_session_id: Mapped[str] = mapped_column(ForeignKey("simulation_sessions.id"))
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    process_definition_version: Mapped[str] = mapped_column(String(255))
    process_definition_hash: Mapped[str] = mapped_column(String(64))
    scenario_event_hash: Mapped[str] = mapped_column(String(64))
    horizon_days: Mapped[int] = mapped_column(Integer)
    random_seed: Mapped[int] = mapped_column(Integer)
    result_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SimulationResultRow(Base):
    __tablename__ = "simulation_results"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    simulation_run_id: Mapped[str] = mapped_column(ForeignKey("simulation_runs.id"), unique=True)
    summary_metrics: Mapped[dict[str, Any]] = mapped_column(JSON)
    event_trace: Mapped[list[dict[str, Any]]] = mapped_column(JSON)


class AccountingImpactRow(Base):
    __tablename__ = "accounting_impacts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    simulation_run_id: Mapped[str] = mapped_column(ForeignKey("simulation_runs.id"))
    event_type: Mapped[str] = mapped_column(String(80))
    object_id: Mapped[str] = mapped_column(String(36))
    simulated_hour: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    lines: Mapped[list[dict[str, Any]]] = mapped_column(JSON)


class AgentRunRow(Base):
    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class ToolCallAuditRow(Base):
    __tablename__ = "tool_call_audit"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    agent_case_id: Mapped[str] = mapped_column(String(80))
    tool_name: Mapped[str] = mapped_column(String(80))
    argument_hash: Mapped[str] = mapped_column(String(64))
    result_reference: Mapped[str | None] = mapped_column(String(80), nullable=True)
    result_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20))
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CustomTableRow(Base):
    __tablename__ = "custom_tables"

    table_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    label: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(String(500), default="")
    columns: Mapped[list[dict[str, str]]] = mapped_column(JSON)
    rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
