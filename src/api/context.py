from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from api.settings import Settings
from db.engine import create_schema, make_engine, sqlite_url
from db.ingest.importer import seed_dataset
from db.simulation_store import SimulationService
from db.snapshots import SnapshotStore
from domain.process.catalog import (
    RuntimeProcessCatalog,
    load_runtime_process_catalog,
)
from domain.snapshot.models import DataSnapshot, SnapshotMeta

COMPANY_ID = "SG-SME-001"
_COUNT_LABELS = {
    "customer": "customers",
    "supplier": "suppliers",
    "item": "items",
    "resource": "resources",
    "inventory": "inventory",
    "balance": "balances",
    "business_object": "business_objects",
}


class DemoContext:
    """Wires the database to its readers.

    Write side: only ``db.ingest.importer`` changes the business tables, by importing a whole
    dataset; the import route then calls ``refresh_base_snapshot``.
    Read side: ``snapshots`` publishes and reads frozen copies; everyone else gets
    ``base_snapshot()`` or ``load_snapshot``.
    """

    def __init__(
        self,
        engine: Engine,
        base_snapshot_id: str,
        process_catalog: RuntimeProcessCatalog,
    ) -> None:
        self.engine = engine
        self.base_snapshot_id = base_snapshot_id
        self.snapshots = SnapshotStore(engine)
        self.simulations = SimulationService(engine)
        self.process_catalog = process_catalog

    @classmethod
    def bootstrap(cls, settings: Settings) -> DemoContext:
        engine = make_engine(sqlite_url(settings.db_path))
        create_schema(engine)
        meta = seed_dataset(
            engine,
            Path(settings.demo_data_dir),
            company_id=COMPANY_ID,
            source_system="microsoft-adventureworks-demo",
        )
        return cls(engine, meta.snapshot_id, load_runtime_process_catalog(settings.config_dir))

    @property
    def source_manifest(self) -> dict[str, Any]:
        """Which dataset is loaded, as recorded by the last import (read from the database)."""

        return self.snapshots.current_dataset() or {"dataset": "Unknown dataset"}

    def base_snapshot(self) -> DataSnapshot:
        """The current published snapshot (what pages and new AI turns read)."""

        return self.snapshots.load_snapshot(self.base_snapshot_id)

    def load_snapshot(self, snapshot_id: str) -> DataSnapshot:
        """Read-only access to any published snapshot; this is all AI tools receive."""

        return self.snapshots.load_snapshot(snapshot_id)

    def base_manifest(self) -> SnapshotMeta:
        return self.base_snapshot().manifest

    def refresh_base_snapshot(self, as_of: datetime | None = None) -> SnapshotMeta:
        """Publish the business tables as a fresh snapshot (as of the latest business time)."""

        target_as_of = as_of or self.snapshots.latest_business_timestamp()
        meta = self.snapshots.create_snapshot(target_as_of, company_id=COMPANY_ID)
        self.base_snapshot_id = meta.snapshot_id
        return meta

    def counts(self) -> dict[str, int]:
        """Record counts of the current snapshot, keyed by plural record type."""

        counts = Counter(record.record_type for record in self.base_snapshot().records)
        return {label: counts.get(kind, 0) for kind, label in _COUNT_LABELS.items()}
