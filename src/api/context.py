from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine

from agent.tools.crm.service import CRMService
from api.settings import Settings
from db.database import create_schema, make_engine, sqlite_url
from db.simulation_store import SimulationService
from db.store import DATASET_FILE_ORDER, StateStore, seed_dataset
from domain.models import DataSnapshot, EnterpriseState, SnapshotMeta
from domain.simulation.process_runtime import (
    RuntimeProcessCatalog,
    load_runtime_process_catalog,
)

ORDER = DATASET_FILE_ORDER
COMPANY_ID = "SG-SME-001"


class DemoContext:
    """Owns the SQLite StateStore engine and the immutable base DataSnapshot."""

    def __init__(
        self,
        engine: Engine,
        base_snapshot_id: str,
        process_catalog: RuntimeProcessCatalog,
        source_manifest: dict[str, object],
        crm: CRMService,
    ) -> None:
        from db.crm_proposals import CRMProposalStore

        self.engine = engine
        self.base_snapshot_id = base_snapshot_id
        self.actual_state = StateStore(engine, source_system="microsoft-adventureworks-demo")
        self.simulations = SimulationService(engine)
        self.process_catalog = process_catalog
        self.source_manifest = source_manifest
        self.crm = crm
        self.crm_proposals = CRMProposalStore(engine, crm)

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
            CRMService(store.load_snapshot(meta.snapshot_id)),
        )

    def base_snapshot(self) -> DataSnapshot:
        """Return a fresh detached DataSnapshot view for read/simulate operations."""

        return self.actual_state.load_snapshot(self.base_snapshot_id)

    def base_manifest(self) -> SnapshotMeta:
        return self.base_snapshot().manifest

    def refresh_base_snapshot(self, as_of: datetime | None = None) -> SnapshotMeta:
        """Publish newly imported or edited rows as a fresh immutable DataSnapshot."""

        from db.crm_proposals import CRMProposalStore

        target_as_of = as_of or max(
            self.actual_state.latest_business_timestamp(),
            datetime.now(UTC),
        )
        meta = self.actual_state.create_snapshot(target_as_of, company_id=COMPANY_ID)
        self.base_snapshot_id = meta.snapshot_id
        self.crm = CRMService(self.actual_state.load_snapshot(meta.snapshot_id))
        self.crm_proposals = CRMProposalStore(self.engine, self.crm)
        return meta

    def enterprise_state(self) -> EnterpriseState:
        """Return the canonical actual state document aligned to the base snapshot timestamp."""

        return self.actual_state.get_enterprise_state(
            self.base_manifest().as_of_time,
            company_id=COMPANY_ID,
        )

    def counts(self) -> dict[str, int]:
        return self.actual_state.counts()
