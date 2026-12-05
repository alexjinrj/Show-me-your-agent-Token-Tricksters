"""Load the YAML process definitions into a validated, read-only ``RuntimeProcessCatalog``.

``load_runtime_process_catalog()`` is the entry point: it parses every file in
``yaml/processes/``, checks each one against ``definitions.py`` and against the object
attributes declared in ``yaml/objects/`` (``object_schema.py``), and hashes the result.
The operation model, the simulator, the API and the AI tools all read this one catalog.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import ValidationError

from domain.model_types import ProcessId, ResourceType
from domain.process.definitions import ProcessDefinition, ProcessNodeDefinition
from domain.serialization import canonical_hash

PROCESS_YAML_DIR = Path(__file__).parent / "yaml" / "processes"

SUPPORTED_PROCESS_VERSIONS: dict[ProcessId, frozenset[int]] = {
    "order_to_cash": frozenset({2}),
    "procure_to_pay": frozenset({2}),
}


class ProcessConfigurationError(ValueError):
    """Raised when a process file cannot be parsed or violates its contract."""


def load_process_definition(path: str | Path) -> ProcessDefinition:
    """Load and fully validate one versioned process definition."""

    process_path = Path(path)
    if process_path.suffix.lower() not in {".yaml", ".yml"}:
        raise ProcessConfigurationError(f"process file must be YAML: {process_path}")
    try:
        raw = yaml.safe_load(process_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProcessConfigurationError(f"cannot read process file {process_path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ProcessConfigurationError(f"invalid YAML in {process_path}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise ProcessConfigurationError(f"process file must contain a mapping: {process_path}")
    try:
        definition = ProcessDefinition.model_validate(cast(dict[str, Any], dict(raw)))
    except ValidationError as exc:
        raise ProcessConfigurationError(
            f"invalid process definition {process_path}: {exc}"
        ) from exc

    supported_versions = SUPPORTED_PROCESS_VERSIONS[definition.process_id]
    if definition.version not in supported_versions:
        supported = ", ".join(str(version) for version in sorted(supported_versions))
        raise ProcessConfigurationError(
            f"unsupported version {definition.version} for {definition.process_id}; "
            f"supported: {supported}"
        )
    if process_path.stem != definition.process_id:
        raise ProcessConfigurationError(
            f"file name {process_path.stem!r} must match process_id {definition.process_id!r}"
        )
    return definition


def load_process_definitions(directory: str | Path) -> dict[ProcessId, ProcessDefinition]:
    """Load a directory as a deterministic process-ID keyed catalog."""

    process_directory = Path(directory)
    if not process_directory.is_dir():
        raise ProcessConfigurationError(f"process configuration directory not found: {directory}")
    paths = sorted((*process_directory.glob("*.yaml"), *process_directory.glob("*.yml")))
    if not paths:
        raise ProcessConfigurationError(f"no process YAML files found in: {directory}")

    definitions: dict[ProcessId, ProcessDefinition] = {}
    for path in paths:
        definition = load_process_definition(path)
        if definition.process_id in definitions:
            raise ProcessConfigurationError(f"duplicate process_id: {definition.process_id}")
        definitions[definition.process_id] = definition
    catalog = dict(sorted(definitions.items()))
    from domain.process.object_schema import (
        ObjectSchemaError,
        load_object_schema_registry,
        validate_process_object_contract,
    )

    try:
        validate_process_object_contract(catalog, load_object_schema_registry())
    except ObjectSchemaError as exc:
        raise ProcessConfigurationError(f"process/object contract is invalid: {exc}") from exc
    return catalog


def hash_process_definition(definition: ProcessDefinition) -> str:
    """Hash semantic configuration, independent of YAML layout and comments."""

    return canonical_hash(definition)


def hash_process_catalog(definitions: Mapping[ProcessId, ProcessDefinition]) -> str:
    """Hash a process catalog using stable process-ID ordering."""

    return canonical_hash(
        {process_id: definitions[process_id] for process_id in sorted(definitions)}
    )


@dataclass(frozen=True)
class RuntimeProcessCatalog:
    """Validated, read-only process structure consumed by the simulation engine."""

    definitions: Mapping[ProcessId, ProcessDefinition]
    version_label: str
    content_hash: str

    def definition(self, process_id: ProcessId) -> ProcessDefinition:
        return self.definitions[process_id]

    def node(self, process_id: ProcessId, node_id: str) -> ProcessNodeDefinition:
        return self.definition(process_id).node(node_id)

    def resource(self, process_id: ProcessId, node_id: str) -> ResourceType | None:
        return self.node(process_id, node_id).resource

    def processing_hours(self, process_id: ProcessId, node_id: str) -> Decimal:
        duration = self.node(process_id, node_id).duration
        if duration.kind == "fixed" and duration.hours is not None:
            return duration.hours
        if duration.kind == "parameter" and duration.parameter is not None:
            return self.parameter(process_id, duration.parameter)
        raise ValueError(f"activity duration is state-dependent: {process_id}.{node_id}")

    def parameter(self, process_id: ProcessId, name: str) -> Decimal:
        try:
            return self.definition(process_id).parameters[name]
        except KeyError as exc:
            raise ValueError(f"missing process parameter: {process_id}.{name}") from exc

    def next_node(self, process_id: ProcessId, node_id: str) -> str | None:
        transitions = self.node(process_id, node_id).next
        if not transitions:
            return None
        if len(transitions) != 1:
            raise ValueError(f"simulation MVP requires one transition from {process_id}.{node_id}")
        return transitions[0].target

    def path_from(self, process_id: ProcessId, start_node_id: str) -> tuple[str, ...]:
        path: list[str] = []
        current: str | None = start_node_id
        while current is not None:
            if current in path:
                raise ValueError(f"cycle detected in {process_id}: {current}")
            path.append(current)
            current = self.next_node(process_id, current)
        return tuple(path)


def load_runtime_process_catalog(
    config_dir: Path | None = None,
) -> RuntimeProcessCatalog:
    root = config_dir or PROCESS_YAML_DIR
    definitions = load_process_definitions(root)
    versions = ",".join(
        f"{process_id}:v{definition.version}" for process_id, definition in definitions.items()
    )
    return RuntimeProcessCatalog(
        definitions=definitions,
        version_label=versions,
        content_hash=hash_process_catalog(definitions),
    )
