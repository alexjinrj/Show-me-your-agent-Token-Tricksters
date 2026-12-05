from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine

from api.settings import Settings
from db.database import create_schema, make_engine, sqlite_url
from db.simulation_store import SimulationService
from db.store import DATASET_FILE_ORDER, StateStore, seed_dataset
from domain.simulation.process_runtime import (
    RuntimeProcessCatalog,
    load_runtime_process_catalog,
)
from domain.snapshot_models import DataSnapshot, SnapshotMeta

ORDER = DATASET_FILE_ORDER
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

    Write side: ``store`` (CSV import) and ``db.table_manager.TableManager`` (row edits)
    change the business tables; after each write the route calls ``refresh_base_snapshot``.
    Read side: everyone else gets ``base_snapshot()`` or ``load_snapshot`` — a frozen copy.
    """

    def __init__(
        self,
        engine: Engine,
        base_snapshot_id: str,
        process_catalog: RuntimeProcessCatalog,
        source_manifest: dict[str, object],
    ) -> None:
        self.engine = engine
        self.base_snapshot_id = base_snapshot_id
        self.store = StateStore(engine, source_system="microsoft-adventureworks-demo")
        self.simulations = SimulationService(engine)
        self.process_catalog = process_catalog
        self.source_manifest = source_manifest

    @classmethod
    def bootstrap(cls, settings: Settings) -> DemoContext:
        engine = make_engine(sqlite_url(settings.db_path))
        create_schema(engine)
        store = StateStore(engine, source_system="microsoft-adventureworks-demo")
        root = Path(settings.demo_data_dir)
        meta = seed_dataset(store, root, as_of=None, company_id=COMPANY_ID)
        return cls(
            engine,
            meta.snapshot_id,
            load_runtime_process_catalog(settings.config_dir),
            json.loads((root / "SOURCE_MANIFEST.json").read_text(encoding="utf-8")),
        )

    def base_snapshot(self) -> DataSnapshot:
        """The current published snapshot (what pages and new AI turns read)."""

        return self.store.load_snapshot(self.base_snapshot_id)

    def load_snapshot(self, snapshot_id: str) -> DataSnapshot:
        """Read-only access to any published snapshot; this is all AI tools receive."""

        return self.store.load_snapshot(snapshot_id)

    def base_manifest(self) -> SnapshotMeta:
        return self.base_snapshot().manifest

    def refresh_base_snapshot(self, as_of: datetime | None = None) -> SnapshotMeta:
        """Publish newly imported or edited rows as a fresh immutable DataSnapshot."""

        target_as_of = as_of or max(
            self.store.latest_business_timestamp(),
            datetime.now(UTC),
        )
        meta = self.store.create_snapshot(target_as_of, company_id=COMPANY_ID)
        self.base_snapshot_id = meta.snapshot_id
        return meta

    def counts(self) -> dict[str, int]:
        """Record counts of the current snapshot, keyed by plural record type."""

        counts = Counter(record.record_type for record in self.base_snapshot().records)
        return {label: counts.get(kind, 0) for kind, label in _COUNT_LABELS.items()}
