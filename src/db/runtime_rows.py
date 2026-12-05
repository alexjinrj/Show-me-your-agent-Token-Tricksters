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


class CRMProposalRow(Base):
    __tablename__ = "crm_proposals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    complaint_id: Mapped[str] = mapped_column(String(20), index=True)
    customer_id: Mapped[str] = mapped_column(String(20), index=True)
    resolution_id: Mapped[str] = mapped_column(String(20))
    resolution_label: Mapped[str] = mapped_column(String(120))
    estimated_cost: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String(3))
    owner: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(30), index=True)
    reply_draft: Mapped[str] = mapped_column(String(4000), default="")
    internal_draft: Mapped[str] = mapped_column(String(4000), default="")
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    review_note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    dataset_reference: Mapped[str | None] = mapped_column(String(80), nullable=True)
    source_agent_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_tool_call_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    audit: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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


class WorkItemRow(Base):
    __tablename__ = "coordinator_work_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class CustomTableRow(Base):
    __tablename__ = "custom_tables"

    table_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    label: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(String(500), default="")
    columns: Mapped[list[dict[str, str]]] = mapped_column(JSON)
    rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
