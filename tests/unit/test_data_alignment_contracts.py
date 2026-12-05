from __future__ import annotations

from pathlib import Path

from domain.process.catalog import load_process_definitions
from domain.process.object_schema import (
    load_object_schema_registry,
    validate_process_object_contract,
)

PROCESS_DIRECTORY = Path(__file__).parents[2] / "src" / "domain" / "process" / "yaml" / "processes"


def test_object_schema_can_be_a_superset_of_process_requirements() -> None:
    registry = load_object_schema_registry()
    processes = load_process_definitions(PROCESS_DIRECTORY)

    validate_process_object_contract(processes, registry)

    sales_order = registry.definition("sales_order")
    assert "quantity" in sales_order.attributes
    assert "priority" in sales_order.attributes
    assert set(sales_order.attributes) > {"quantity", "status", "sku"}
