from pathlib import Path

import pytest

from db.database import create_schema, make_engine
from db.store import StateStore


@pytest.fixture
def service() -> StateStore:
    engine = make_engine()
    create_schema(engine)
    return StateStore(engine, source_system="test")


@pytest.fixture
def demo_path() -> Path:
    return Path(__file__).parents[1] / "datasets/adventureworks_demo"
