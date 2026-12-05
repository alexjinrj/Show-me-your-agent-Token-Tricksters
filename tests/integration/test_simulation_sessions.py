from __future__ import annotations

from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.ingest.importer import CsvImporter, commit_demo_files
from db.simulation_store import SimulationService
from db.snapshots import SnapshotStore
from db.tables.business import BusinessEventRow
from db.tables.simulation import AccountingImpactRow, SimulationRunRow
from domain.simulation import warehouse_capacity_increase

ORDER = (
    "customers",
    "suppliers",
    "items",
    "inventory",
    "sales_orders",
    "purchase_orders",
    "resources",
    "opening_balances",
)


def test_ingestion_snapshot_fork_and_persisted_run_end_to_end(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    commit_demo_files(importer, ((kind, demo_path / f"{kind}.csv") for kind in ORDER))
    actual_hash = snapshots.actual_state_hash()
    manifest = snapshots.create_snapshot(datetime.fromisoformat("2026-09-12T23:59:00+08:00"))
    bundle = snapshots.load_snapshot(manifest.snapshot_id)
    simulations = SimulationService(importer.engine)
    parent = simulations.create_session(manifest.snapshot_id, "Baseline")
    child = simulations.fork_session(parent.simulation_session_id, "Warehouse +1")
    simulations.add_event(child.simulation_session_id, warehouse_capacity_increase())
    assert simulations.get_session(parent.simulation_session_id).scenario_events == ()
    assert len(simulations.get_session(child.simulation_session_id).scenario_events) == 1

    baseline = simulations.run_session(
        parent.simulation_session_id, bundle, horizon_days=30, random_seed=42
    )
    alternative = simulations.run_session(
        child.simulation_session_id, bundle, horizon_days=30, random_seed=42
    )
    comparison = simulations.compare_runs(baseline, alternative)
    assert comparison["average_waiting_hours"]["difference"] < 0
    assert snapshots.actual_state_hash() == actual_hash
    with Session(importer.engine) as database:
        assert database.scalar(select(func.count()).select_from(SimulationRunRow)) == 2
        assert (database.scalar(select(func.count()).select_from(AccountingImpactRow)) or 0) > 0
        assert database.scalar(select(func.count()).select_from(BusinessEventRow)) == 596
