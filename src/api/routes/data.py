"""Data routes: read the current snapshot (overview, tables, processes, operation model) and
replace the whole dataset by importing 8 CSV files. There is no row-level editing: data
changes only by importing a complete, validated dataset; what-ifs happen in simulations.
"""

from __future__ import annotations

import secrets
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from api.app import get_context
from api.context import DemoContext
from api.views import BusinessDashboardService, build_data_tables, load_all_processes
from db.ingest import contract
from db.ingest.importer import CsvImporter, import_demo_dataset
from domain.analytics.operation_model import OperationModel

reference_router = APIRouter(prefix="/api", tags=["reference"])
tables_router = APIRouter(prefix="/api/v1/data", tags=["data"])
ROUTERS = (reference_router, tables_router)

ContextDependency = Annotated[DemoContext, Depends(get_context)]
DemoDataset = Literal["synthetic_sme", "northwind_mini", "adventureworks_demo"]


class ImportDatasetPayload(BaseModel):
    """All 8 files of one dataset, as CSV text keyed by table id."""

    model_config = ConfigDict(extra="forbid")

    files: dict[str, Annotated[str, Field(min_length=1, max_length=4_000_000)]]
    data_origin: Literal["source", "derived", "synthetic"] = "source"


class DemoDatasetPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset: DemoDataset


def _authorize_import(request: Request, supplied: str | None) -> None:
    """Allow imports with a valid BC_UPLOAD_TOKEN, or loopback-only local dev without a token."""

    configured = request.app.state.settings.upload_token
    if configured is not None:
        if supplied is None or not secrets.compare_digest(supplied, configured):
            raise HTTPException(status_code=403, detail="Invalid upload authorization")
        return
    if request.app.state.settings.host in {"127.0.0.1", "localhost", "::1"}:
        return
    raise HTTPException(
        status_code=503, detail="Imports are disabled when non-local without BC_UPLOAD_TOKEN"
    )


def _publish(
    context: DemoContext, result: dict[str, Any], manifest: dict[str, Any]
) -> dict[str, Any]:
    """After a successful import, publish the new snapshot every reader will see next."""

    if not result["imported"]:
        return {"schema_version": "data-import-v1", "result": result, "snapshot": None}
    context.source_manifest = manifest
    meta = context.refresh_base_snapshot()
    return {
        "schema_version": "data-import-v1",
        "result": result,
        "snapshot": meta.model_dump(mode="json"),
    }


# ---------------------------------------------------------------------------
# Read: everything below is computed from the current DataSnapshot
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
    overview_data = service.overview()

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
    """Return the base snapshot manifest, table row counts, and dataset provenance."""

    return {
        "manifest": context.base_manifest().model_dump(mode="python"),
        "counts": context.counts(),
        "source_manifest": context.source_manifest,
    }


@tables_router.get("/tables")
def list_data_tables(context: ContextDependency) -> dict[str, Any]:
    return build_data_tables(context.base_snapshot(), context.source_manifest)


# ---------------------------------------------------------------------------
# Import: the only way business data changes
# ---------------------------------------------------------------------------


@tables_router.get("/schemas")
def list_data_schemas() -> dict[str, Any]:
    return contract.schemas()


@tables_router.get("/tables/{table_id}/template")
def download_table_template(table_id: str) -> PlainTextResponse:
    try:
        csv_text = contract.csv_template(table_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{table_id}.csv"'},
    )


@tables_router.post("/import")
def import_dataset(
    body: ImportDatasetPayload,
    request: Request,
    context: ContextDependency,
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Replace the business data with 8 uploaded CSV files (validated together, all or nothing)."""

    _authorize_import(request, x_upload_token)
    with tempfile.TemporaryDirectory(prefix="dataset-import-") as tmp:
        files: dict[str, Path] = {}
        for name, text in body.files.items():
            if name not in contract.TABLE_SPECS:
                raise HTTPException(status_code=422, detail=f"unknown dataset file {name!r}")
            files[name] = Path(tmp) / f"{name}.csv"
            files[name].write_text(text, encoding="utf-8")
        try:
            result = CsvImporter(context.engine, source_system="upload").import_dataset(
                files, default_data_origin=body.data_origin
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    manifest = {
        "dataset": "Uploaded dataset",
        "imported_at": datetime.now(UTC).isoformat(),
        "batch_id": result["batch_id"],
        "row_counts": {name: item["row_count"] for name, item in result["files"].items()},
    }
    return _publish(context, result, manifest)


@tables_router.post("/import/demo")
def import_demo(
    body: DemoDatasetPayload,
    request: Request,
    context: ContextDependency,
    x_upload_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Replace the business data with one of the bundled demo datasets."""

    _authorize_import(request, x_upload_token)
    data_dir = Path(request.app.state.settings.demo_data_dir).parent / body.dataset
    if not data_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"dataset directory not found: {body.dataset}")
    try:
        result = import_demo_dataset(context.engine, data_dir)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    manifest = result.pop("source_manifest")
    return _publish(context, result, manifest)
