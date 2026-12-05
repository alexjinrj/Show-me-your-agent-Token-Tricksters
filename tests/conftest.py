from pathlib import Path

import pytest
from sqlalchemy import Engine

from db.engine import create_schema, make_engine
from db.ingest.importer import CsvImporter
from db.snapshots import SnapshotStore


@pytest.fixture
def engine() -> Engine:
    engine = make_engine()
    create_schema(engine)
    return engine


@pytest.fixture
def importer(engine: Engine) -> CsvImporter:
    return CsvImporter(engine, source_system="test")


@pytest.fixture
def snapshots(engine: Engine) -> SnapshotStore:
    return SnapshotStore(engine)


@pytest.fixture
def demo_path() -> Path:
    return Path(__file__).parents[1] / "datasets/adventureworks_demo"
