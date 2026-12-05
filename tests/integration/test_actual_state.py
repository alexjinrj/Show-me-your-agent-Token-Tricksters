from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.ingest.importer import CsvImporter, dataset_files, import_demo_dataset, seed_dataset
from db.snapshots import SnapshotStore
from db.tables.business import BusinessEventRow, CustomerRow


def seed(importer: CsvImporter, demo_path: Path) -> None:
    import_demo_dataset(importer.engine, demo_path)


def test_rejected_dataset_writes_nothing(
    importer: CsvImporter, demo_path: Path, tmp_path: Path
) -> None:
    files = dataset_files(demo_path)
    files["customers"] = tmp_path / "bad.csv"
    files["customers"].write_text(
        "customer_number,name,active,business_timestamp,data_origin,source_record_id\n"
        "C-1,Customer,true,not-a-date,source,1\n",
        encoding="utf-8",
    )
    result = importer.import_dataset(files)
    assert result["imported"] is False
    assert result["files"]["customers"]["valid"] is False
    with Session(importer.engine) as session:
        assert session.scalar(select(func.count()).select_from(BusinessEventRow)) == 0
        assert session.scalar(select(func.count()).select_from(CustomerRow)) == 0


RENAMED_CUSTOMER_COLUMNS = {
    "customers": {"customer_number": "Customer ID", "name": "Customer Label", "active": "Enabled"}
}


def test_import_dataset_maps_columns_and_generates_lineage(
    importer: CsvImporter, demo_path: Path, tmp_path: Path
) -> None:
    files = dataset_files(demo_path)
    # Rename the customers columns as a real export might, and add a column we do not use.
    lines = files["customers"].read_text(encoding="utf-8").splitlines()
    header = lines[0].split(",")
    keep = [header.index(c) for c in ("customer_number", "name", "active")]
    renamed = tmp_path / "customers.csv"
    renamed.write_text(
        "\n".join(
            ["Customer ID,Customer Label,Enabled,Internal Note"]
            + [",".join([*(line.split(",")[i] for i in keep), "x"]) for line in lines[1:]]
        )
        + "\n",
        encoding="utf-8",
    )
    files["customers"] = renamed

    result = importer.import_dataset(files, field_mappings=RENAMED_CUSTOMER_COLUMNS)

    assert result["imported"] is True
    assert result["files"]["customers"]["ignored_columns"] == ["Internal Note"]
    with Session(importer.engine) as session:
        customers = session.scalars(select(CustomerRow)).all()
        assert len(customers) == 486
        assert all(c.source_record_id and c.business_timestamp for c in customers)
        assert {c.data_origin for c in customers} == {"source"}

    again = importer.import_dataset(files, field_mappings=RENAMED_CUSTOMER_COLUMNS)
    assert again["imported"] is True  # the same files can be imported again
    with Session(importer.engine) as session:
        assert session.scalar(select(func.count()).select_from(CustomerRow)) == 486


def test_demo_ingestion_is_lineage_complete_and_idempotent(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    seed(importer, demo_path)
    counts = snapshots.counts()
    assert counts == {
        "customers": 486,
        "suppliers": 8,
        "items": 40,
        "resources": 6,
        "inventory": 40,
        "balances": 6,
        "business_events": 596,
        "business_objects": 550,
    }
    seed_dataset(importer.engine, demo_path)  # a restart: data already there, nothing re-imported
    assert snapshots.counts() == counts
    assert snapshots.current_dataset()["dataset"].startswith("Microsoft AdventureWorks")
    seed(importer, demo_path)  # importing the same dataset again replaces it, no duplicates
    assert snapshots.counts() == counts
    with Session(importer.engine) as session:
        rows = session.scalars(select(CustomerRow)).all()
        assert all(
            row.source_file_id and row.source_record_id and row.ingestion_run_id for row in rows
        )


def test_snapshot_is_canonical_and_detached(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    seed(importer, demo_path)
    as_of = datetime.fromisoformat("2026-09-12T23:59:00+08:00")
    first = snapshots.create_snapshot(as_of)
    bundle = snapshots.load_snapshot(first.snapshot_id)
    second = snapshots.create_snapshot(as_of)
    same_instant = snapshots.create_snapshot(datetime.fromisoformat("2026-09-12T15:59:00+00:00"))
    assert first.snapshot_id == second.snapshot_id
    assert first.snapshot_id == same_instant.snapshot_id
    assert first.content_hash == second.content_hash
    assert bundle.manifest.as_of_time == datetime.fromisoformat("2026-09-12T15:59:00+00:00")
    assert bundle.manifest.content_hash == snapshots.actual_state_hash()
    assert len(bundle.records) == 1136
    customer = next(record for record in bundle.records if record.record_type == "customer")
    assert customer.data["business_timestamp"] == "2026-09-12T15:59:00+00:00"
    assert isinstance(bundle.records, tuple)
    with pytest.raises(ValidationError):
        bundle.records[0].data = {}  # type: ignore[misc]
