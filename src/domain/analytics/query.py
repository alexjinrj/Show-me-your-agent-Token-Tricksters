"""Run one structured query over one catalog dataset: expand → filter → group/aggregate → page.

The query is a JSON object the model fills in (``DatasetQuery``), never SQL, so it can only
read the rows of the snapshot it was given. Unknown fields raise ``ValueError`` listing the
allowed ones, which the tool executor turns into an ``INVALID_ARGUMENTS`` result.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from domain.analytics.catalog import DATASETS, DatasetName, DatasetSource, Relation, relations_of
from domain.serialization import parse_datetime
from domain.snapshot.tables import Row


class RecordFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=96)
    op: Literal["eq", "ne", "in", "gte", "lte", "contains"] = "eq"
    value: Any


class Metric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["count", "sum", "avg", "min", "max"]
    field: str | None = Field(default=None, description="Numeric field; omit for count.")

    @property
    def label(self) -> str:
        return "count" if self.op == "count" else f"{self.op}_{self.field}"


class DatasetQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: DatasetName = Field(description="Dataset to query; call describe_tables to see all.")
    expand: list[str] = Field(
        default_factory=list,
        max_length=4,
        description=(
            "Relation fields to follow (see describe_tables relations). Adds the related row's "
            "columns as '<target>.<column>', usable in filters, group_by and sort_by."
        ),
    )
    filters: list[RecordFilter] = Field(default_factory=list, max_length=8)
    group_by: str | None = Field(default=None, description="Field to group matching rows by.")
    time_grain: Literal["day", "week", "month"] | None = Field(
        default=None, description="Bucket a datetime group_by field by day, ISO week or month."
    )
    metrics: list[Metric] = Field(
        default_factory=list,
        max_length=6,
        description="Aggregates per group and in totals. Default: count, sum of amount/quantity.",
    )
    columns: list[str] = Field(
        default_factory=list, max_length=20, description="Return only these fields per row."
    )
    sort_by: str | None = Field(default=None, description="Row field, or metric label in groups.")
    sort_dir: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=20, ge=1, le=50)
    offset: int = Field(default=0, ge=0)


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _matches(row: Row, filt: RecordFilter) -> bool:
    actual = row.get(filt.field)
    if filt.op in {"eq", "ne"}:
        equal = str(actual).lower() == str(filt.value).lower()
        return equal if filt.op == "eq" else not equal
    if filt.op == "in":
        if not isinstance(filt.value, list):
            raise ValueError("Filter operator 'in' requires a list value")
        return str(actual).lower() in {str(v).lower() for v in filt.value}
    if filt.op == "contains":
        return str(filt.value).lower() in str(actual or "").lower()
    lhs, rhs = _decimal(actual), _decimal(filt.value)
    if lhs is None or rhs is None:  # ISO dates compare correctly as text
        lhs_s, rhs_s = str(actual or ""), str(filt.value)
        return lhs_s >= rhs_s if filt.op == "gte" else lhs_s <= rhs_s
    return lhs >= rhs if filt.op == "gte" else lhs <= rhs


def _sort_key(value: Any) -> tuple[int, Decimal | str]:
    if value is None or value == "":
        return (2, "")
    number = _decimal(value)
    return (0, number) if number is not None else (1, str(value))


def _expand(rows: list[Row], query: DatasetQuery, source: DatasetSource) -> list[Row]:
    relations = relations_of(query.table)
    for field in query.expand:
        relation = relations.get(field)
        if relation is None:
            raise ValueError(
                f"{query.table}.{field} has no relation; expandable={sorted(relations)}"
            )
        index = {str(row[relation.target_field]): row for row in source.rows(relation.target)}
        target_columns = _expanded_columns(relation)
        rows = [
            {
                **row,
                **{
                    f"{relation.target}.{col}": index.get(str(row.get(field)), {}).get(col)
                    for col in target_columns
                },
            }
            for row in rows
        ]
    return rows


def _expanded_columns(relation: Relation) -> list[str]:
    skip = {relation.target_field, "data_origin"}
    return [c for c in DATASETS[relation.target].column_names if c not in skip]


def queryable_fields(table: DatasetName, expand: list[str]) -> set[str]:
    """The dataset's own columns plus '<target>.<column>' for each expanded relation."""

    fields = set(DATASETS[table].column_names)
    relations = relations_of(table)
    for field in expand:
        if field in relations:
            relation = relations[field]
            fields |= {f"{relation.target}.{c}" for c in _expanded_columns(relation)}
    return fields


def _check_fields(query: DatasetQuery, allowed: set[str]) -> None:
    requested = [f.field for f in query.filters] + list(query.columns)
    requested += [m.field for m in query.metrics if m.field]
    requested += [f for f in (query.group_by,) if f]
    if query.sort_by and not query.group_by:
        requested.append(query.sort_by)
    unknown = [name for name in requested if name not in allowed]
    if unknown:
        raise ValueError(
            f"Unknown field(s) {unknown} for {query.table!r}; allowed={sorted(allowed)}"
        )


def _default_metrics(allowed: set[str]) -> list[Metric]:
    return [Metric(op="count")] + [
        Metric(op="sum", field=f) for f in ("amount", "quantity") if f in allowed
    ]


def _aggregate(rows: list[Row], metrics: list[Metric]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for metric in metrics:
        if metric.op == "count":
            out["count"] = len(rows)
            continue
        numbers = [n for row in rows if (n := _decimal(row.get(metric.field or ""))) is not None]
        if metric.op == "sum":
            out[metric.label] = sum(numbers, Decimal())
        elif not numbers:
            out[metric.label] = None
        elif metric.op == "avg":
            out[metric.label] = (sum(numbers, Decimal()) / len(numbers)).quantize(Decimal("0.01"))
        else:
            out[metric.label] = min(numbers) if metric.op == "min" else max(numbers)
    return out


def _bucket(value: Any, grain: str | None) -> str:
    if grain is None:
        return str(value) if value not in (None, "") else "Unknown"
    moment = parse_datetime(value)
    if moment is None:
        return "Unknown"
    if grain == "day":
        return moment.date().isoformat()
    if grain == "month":
        return moment.strftime("%Y-%m")
    year, week, _ = moment.isocalendar()
    return f"{year}-W{week:02d}"


def _groups(rows: list[Row], query: DatasetQuery, metrics: list[Metric]) -> list[Row]:
    field = query.group_by or ""
    buckets: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        buckets[_bucket(row.get(field), query.time_grain)].append(row)
    groups = [{field: key, **_aggregate(members, metrics)} for key, members in buckets.items()]
    if query.sort_by:
        if query.sort_by != field and query.sort_by not in {m.label for m in metrics}:
            raise ValueError(
                f"In grouped queries sort_by must be {field!r} or a metric label "
                f"{[m.label for m in metrics]}"
            )
        groups.sort(
            key=lambda g: _sort_key(g.get(query.sort_by or "")), reverse=query.sort_dir == "desc"
        )
    elif query.time_grain:
        groups.sort(key=lambda g: str(g[field]))
    else:
        groups.sort(key=lambda g: (-int(g.get("count", 0)), str(g[field])))
    return groups


def run_query(query: DatasetQuery, source: DatasetSource) -> dict[str, Any]:
    rows = _expand(source.rows(query.table), query, source)
    allowed = queryable_fields(query.table, query.expand)
    _check_fields(query, allowed)
    metrics = query.metrics or _default_metrics(allowed)
    if not any(m.op == "count" for m in metrics):
        metrics = [Metric(op="count"), *metrics]

    matched = [row for row in rows if all(_matches(row, f) for f in query.filters)]
    result: dict[str, Any] = {
        "table": query.table,
        "matched_count": len(matched),
        "totals": _aggregate(matched, metrics),
    }
    if query.group_by:
        groups = _groups(matched, query, metrics)
        result.update(
            group_count=len(groups), groups=groups[query.offset : query.offset + query.limit]
        )
        return result

    if query.sort_by:
        sort_field = query.sort_by
        matched.sort(key=lambda r: _sort_key(r.get(sort_field)), reverse=query.sort_dir == "desc")
    page = matched[query.offset : query.offset + query.limit]
    if query.columns:
        page = [{c: row.get(c) for c in query.columns} for row in page]
    result.update(returned_count=len(page), offset=query.offset, records=page)
    return result
