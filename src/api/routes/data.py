"""Data plane routes: snapshot overview, Power BI table CRUD, schemas, and operation model."""

from __future__ import annotations

import secrets
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from api.app import get_context
from api.context import DemoContext
from api.runtime import build_runtime
from api.views import BusinessDashboardService, build_data_tables, load_all_processes
from db.table_manager import TableManager
from domain.operation_model import OperationModel

# ---------------------------------------------------------------------------
# Routers & Shared Helpers
# ---------------------------------------------------------------------------

reference_router = APIRouter(prefix="/api", tags=["reference"])
tables_router = APIRouter(prefix="/api/v1/data", tags=["data-tables"])
ROUTERS = (reference_router, tables_router)

ContextDependency = Annotated[DemoContext, Depends(get_context)]


def _context(request: Request) -> DemoContext:
    context = request.app.state.context
    if not isinstance(context, DemoContext):  # pragma: no cover - defensive
        raise RuntimeError("demo context is not initialized")
    return context


def _manager(context: DemoContext) -> TableManager:
    return TableManager(context.engine)


def _is_canonical_table(context: DemoContext, table_id: str) -> bool:
    return any(t["id"] == table_id for t in _manager(context).get_schemas()["canonical_tables"])


def _authorize_table_write(request: Request, supplied: str | None) -> None:
    """Allow writes with a valid BC_UPLOAD_TOKEN, or loopback-only local dev without a token."""

    configured = request.app.state.settings.upload_token
    if configured is not None:
        if supplied is None or not secrets.compare_digest(supplied, configured):
            raise HTTPException(status_code=403, detail="Invalid upload authorization")
        return
    if request.app.state.settings.host in {"127.0.0.1", "localhost", "::1"}:
        return
    raise HTTPException(
        status_code=503,
        detail="Table writes disabled when non-local without BC_UPLOAD_TOKEN",
    )


def _refresh_runtime(
    request: Request,
    context: DemoContext,
    *,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Rebuild the immutable DataSnapshot and re-wire AgentRuntime after a write operation."""

    meta = context.refresh_base_snapshot(as_of=as_of)
    request.app.state.runtime = build_runtime(context)
    return dict(meta.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# Request Payloads
# ---------------------------------------------------------------------------


class ReplaceCsvPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    csv_text: str = Field(min_length=1, max_length=4_000_000)
    data_origin: Literal["source", "derived", "synthetic"] = "source"
    cascade: bool = False


class CustomTablePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table_id: str = Field(min_length=2, max_length=61)
    label: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=500)
    csv_text: str = Field(min_length=1, max_length=4_000_000)


class RowUpsertPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row: dict[str, Any]


class ResetDatasetPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset: Literal["synthetic_sme", "northwind_mini", "adventureworks_demo"]


# ---------------------------------------------------------------------------
# 1. Consolidated BI Overview, Process Catalog & OOP Operation Model
# ---------------------------------------------------------------------------


@reference_router.get("/overview")
def get_overview(context: ContextDependency) -> dict[str, Any]:
    """Return all Data & BI headline KPIs, chart series, and Operations snapshot summary."""

    # Step 1: Build read-only dashboard service from the frozen base snapshot.
    manifest = context.base_manifest()
    service = BusinessDashboardService(context.base_snapshot())

    # Step 2: Compute deterministic per-domain slices needed by Overview charts and Operations.
    sales_data = service.sales()
    inventory_data = service.inventory()
    accounting_data = service.accounting()
    operations_data = service.operations()
    overview_data = service.overview(context.crm.summary())

    # Step 3: Return one consolidated payload so the frontend loads BI + Operations in 1 call.
    return {
        "schema_version": "overview-summary-v1",
        "snapshot_id": manifest.snapshot_id,
        "headline": overview_data["headline"],
        "charts": {
            "order_status": {
                "counts": sales_data["status_counts"],
                "total": sales_data["summary"]["order_count"],
            },
            "inventory_risk": {
                "counts": inventory_data["risk_counts"],
                "total": inventory_data["summary"]["sku_count"],
            },
            "financial_position": {
                "cash": accounting_data["summary"]["cash"],
                "accounts_receivable": accounting_data["summary"]["accounts_receivable"],
                "accounts_payable": accounting_data["summary"]["accounts_payable"],
                "working_capital": accounting_data["summary"]["working_capital"],
            },
            "process_workload": operations_data["process_counts"],
        },
        "operations": operations_data,
    }


@reference_router.get("/processes")
def get_processes(context: ContextDependency) -> dict[str, Any]:
    return load_all_processes(context.process_catalog)


@reference_router.get("/v1/operation-model")
def get_operation_model(context: ContextDependency) -> dict[str, Any]:
    return OperationModel.from_snapshot(
        context.base_snapshot(),
        context.process_catalog,
    ).to_dict()


@reference_router.get("/snapshot")
def get_snapshot(context: ContextDependency) -> dict[str, Any]:
    """Return base snapshot manifest, table counts, opening balances, and inventory summary."""

    # Step 1: Load the immutable base snapshot and count records per domain type.
    bundle = context.base_snapshot()
    record_type_counts = Counter(record.record_type for record in bundle.records)

    # Step 2: Project opening balance and inventory entries for lineage display.
    opening_balances = [
        {
            "account_code": record.data["account_code"],
            "amount": record.data["amount"],
            "currency": record.data["currency"],
        }
        for record in bundle.records
        if record.record_type == "balance"
    ]
    opening_inventory = [
        {
            "item_id": record.data["item_id"],
            "warehouse": record.data["warehouse"],
            "quantity": record.data["quantity"],
        }
        for record in bundle.records
        if record.record_type == "inventory"
    ]

    # Step 3: Return snapshot metadata alongside source manifest provenance.
    return {
        "manifest": bundle.manifest.model_dump(mode="python"),
        "counts": context.counts(),
        "record_type_counts": dict(sorted(record_type_counts.items())),
        "opening_balances": opening_balances,
        "opening_inventory": opening_inventory,
        "source_manifest": context.source_manifest,
    }


# ---------------------------------------------------------------------------
# 2. Power BI Data Tables, Templates, Row CRUD, Custom Tables & Dataset Reset
# ---------------------------------------------------------------------------


@tables_router.get("/tables")
def list_data_tables(request: Request) -> dict[str, Any]:
    context = _context(request)
    custom = _manager(context).list_custom_tables()
    return build_data_tables(
        context.base_snapshot(),
        context.source_manifest,
        custom_tables=custom,
    )


@tables_router.get("/schemas")
def list_data_schemas(request: Request) -> dict[str, Any]:
    return _manager(_context(request)).get_schemas()


@tables_router.get("/tables/{table_id}/template")
def download_table_template(table_id: str, request: Request) -> PlainTextResponse:
    try:
        csv_text = _manager(_context(request)).csv_template(table_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{table_id}_template.csv"'},
    )


@tables_router.post("/tables/custom")
def create_custom_table(
    body: CustomTablePayload,
    request: Request,
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _authorize_table_write(request, x_upload_token)
    context = _context(request)
    try:
        result = _manager(context).create_or_replace_custom_table(
            table_id=body.table_id,
            label=body.label,
            description=body.description,
            csv_text=body.csv_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"schema_version": "data-table-write-v1", "result": result}


@tables_router.put("/tables/{table_id}/csv")
def replace_table_csv(
    table_id: str,
    body: ReplaceCsvPayload,
    request: Request,
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Validate and replace an entire canonical table from uploaded CSV text."""

    # Step 1: Verify caller authorization for database writes.
    _authorize_table_write(request, x_upload_token)
    context = _context(request)

    # Step 2: Run full schema validation and atomic replacement inside TableManager.
    try:
        result = _manager(context).replace_canonical_table_csv(
            table_id,
            body.csv_text,
            data_origin=body.data_origin,
            default_as_of=datetime.now(UTC).isoformat(),
            cascade=body.cascade,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # Step 3: If validation rejected the CSV, return diagnostic errors without refreshing snapshot.
    if not result.get("replaced"):
        return {"schema_version": "data-table-write-v1", "result": result, "snapshot": None}

    # Step 4: Rebuild the immutable snapshot and AgentRuntime so reads see the updated table.
    snapshot = _refresh_runtime(request, context)
    return {"schema_version": "data-table-write-v1", "result": result, "snapshot": snapshot}


@tables_router.delete("/tables/{table_id}")
def delete_or_clear_table(
    table_id: str,
    request: Request,
    cascade: bool = Query(default=False),
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Clear rows of a canonical table or permanently delete a custom CSV table."""

    _authorize_table_write(request, x_upload_token)
    context = _context(request)
    try:
        result = _manager(context).clear_or_delete_table(table_id, cascade=cascade)
    except ValueError as exc:
        status = 404 if "not found" in str(exc).lower() else 409
        raise HTTPException(status_code=status, detail=str(exc)) from exc

    # Canonical table clears affect the DataSnapshot and require re-wiring AgentRuntime.
    snapshot = _refresh_runtime(request, context) if result.get("kind") == "canonical" else None
    return {"schema_version": "data-table-write-v1", "result": result, "snapshot": snapshot}


@tables_router.post("/tables/{table_id}/rows")
def create_table_row(
    table_id: str,
    body: RowUpsertPayload,
    request: Request,
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Insert or update a single row inside a canonical or custom table."""

    _authorize_table_write(request, x_upload_token)
    context = _context(request)
    try:
        result = _manager(context).upsert_row(
            table_id,
            body.row,
            default_as_of=datetime.now(UTC).isoformat(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    snapshot = (
        _refresh_runtime(request, context) if _is_canonical_table(context, table_id) else None
    )
    return {"schema_version": "data-table-write-v1", "result": result, "snapshot": snapshot}


@tables_router.put("/tables/{table_id}/rows/{row_key:path}")
def update_table_row(
    table_id: str,
    row_key: str,
    body: RowUpsertPayload,
    request: Request,
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Update an existing table row addressed by its natural primary key."""

    _authorize_table_write(request, x_upload_token)
    context = _context(request)
    try:
        result = _manager(context).upsert_row(
            table_id,
            body.row,
            row_key=row_key,
            default_as_of=datetime.now(UTC).isoformat(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    snapshot = (
        _refresh_runtime(request, context) if _is_canonical_table(context, table_id) else None
    )
    return {"schema_version": "data-table-write-v1", "result": result, "snapshot": snapshot}


@tables_router.delete("/tables/{table_id}/rows/{row_key:path}")
def delete_table_row(
    table_id: str,
    row_key: str,
    request: Request,
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Delete one row addressed by its natural primary key."""

    _authorize_table_write(request, x_upload_token)
    context = _context(request)
    try:
        result = _manager(context).delete_row(table_id, row_key)
    except ValueError as exc:
        status = 404 if "not found" in str(exc).lower() else 409
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    snapshot = (
        _refresh_runtime(request, context) if _is_canonical_table(context, table_id) else None
    )
    return {"schema_version": "data-table-write-v1", "result": result, "snapshot": snapshot}


@tables_router.post("/reset")
def reset_demo_dataset(
    body: ResetDatasetPayload,
    request: Request,
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Reset the SQLite Actual State from a chosen built-in demo dataset and rebuild snapshot."""

    _authorize_table_write(request, x_upload_token)
    context = _context(request)
    datasets_root = Path(request.app.state.settings.demo_data_dir).parent
    try:
        result = _manager(context).reset_to_dataset(
            body.dataset,
            datasets_root,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    context.source_manifest = result["source_manifest"]
    snapshot = _refresh_runtime(
        request,
        context,
        as_of=context.actual_state.latest_business_timestamp(),
    )
    return {"schema_version": "data-table-write-v1", "result": result, "snapshot": snapshot}
