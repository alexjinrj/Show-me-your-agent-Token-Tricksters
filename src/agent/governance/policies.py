"""Unified runtime policies: tool access, resource budgets, guardrails, and review gates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent.tools.registry import ToolRegistry

ALLOWED_AGENT_ACCESS: frozenset[str] = frozenset({"read", "simulate", "propose"})

DEFAULT_REVIEW_TOOLS: frozenset[str] = frozenset(
    {
        "analyze_sales_backlog_intervention",
        "analyze_crm_service_capacity",
        "compare_inventory_replenishment_strategies",
    }
)


@dataclass(frozen=True)
class RuntimeLimits:
    """Hard operational bounds for a single bounded Agent execution."""

    max_rounds: int = 8
    max_tool_calls: int = 16
    deadline_seconds: float = 240.0
    max_context_chars: int = 300_000
    max_tool_output_chars: int = 100_000


def _verify_sales_analysis(data: dict[str, Any]) -> bool:
    facts = data.get("facts") or {}
    case = data.get("analysis_case") or {}
    comparison = data.get("simulation_comparison") or {}
    return bool(
        facts.get("state_type") == "actual"
        and comparison.get("state_type") == "simulated"
        and data.get("actual_state_unchanged") is True
        and case.get("baseline_run_id") == comparison.get("baseline_run_id")
        and case.get("alternative_run_id") == comparison.get("alternative_run_id")
        and case.get("baseline_run_id") != case.get("alternative_run_id")
        and case.get("snapshot_hash") == facts.get("snapshot_hash")
        and facts.get("snapshot_hash") == comparison.get("snapshot_hash")
        and case.get("horizon_days") == comparison.get("horizon_days")
        and case.get("random_seed") == comparison.get("random_seed")
        and comparison.get("primary_metric") in (comparison.get("metrics") or {})
    )


def _verify_matched_simulation(data: dict[str, Any]) -> bool:
    raw_comparison = data.get("simulation_comparison")
    comparison = raw_comparison if isinstance(raw_comparison, dict) else data
    baseline_id = comparison.get("baseline_run_id")
    alternative_id = comparison.get("alternative_run_id")
    metrics = comparison.get("metrics")
    state_ok = "actual_state_unchanged" not in data or data.get("actual_state_unchanged") is True
    return bool(
        baseline_id
        and alternative_id
        and baseline_id != alternative_id
        and isinstance(metrics, dict)
        and len(metrics) > 0
        and state_ok
    )


def evaluate_guardrails(
    run: dict[str, Any],
    registry: ToolRegistry | None = None,
) -> dict[str, Any]:
    """Evaluate security checks and metadata-declared evidence invariants."""

    checks: list[dict[str, str]] = []
    prompt_security = run.get("prompt_security") or {}
    if prompt_security:
        checks.append(
            {
                "name": "prompt_injection",
                "status": "blocked" if prompt_security.get("status") == "blocked" else "passed",
            }
        )
    if run.get("security_events"):
        checks.append({"name": "indirect_prompt_injection", "status": "passed"})

    for evidence in run.get("evidence", []):
        tool_name = str(evidence.get("tool_name") or "")
        data = evidence.get("data") or {}
        registered = registry.get(tool_name) if registry is not None else None
        verifier = registered.verifier if registered is not None else None
        if verifier is None and registry is None:
            if tool_name == "analyze_sales_backlog_intervention" or isinstance(
                data.get("simulation_comparison"), dict
            ):
                verifier = "matched_simulation"

        if verifier != "matched_simulation":
            continue

        if evidence.get("status") != "ok":
            check_name = (
                "sales_analysis_tool"
                if tool_name == "analyze_sales_backlog_intervention"
                else f"{tool_name}_tool"
            )
            checks.append({"name": check_name, "status": "not_evaluated"})
            continue

        if data.get("schema_version") == "sales-analysis-result-v1":
            valid = _verify_sales_analysis(data)
            checks.append(
                {
                    "name": "sales_matched_simulation",
                    "status": "passed" if valid else "blocked",
                }
            )
        else:
            valid = _verify_matched_simulation(data)
            checks.append(
                {
                    "name": "matched_simulation",
                    "status": "passed" if valid else "blocked",
                }
            )

    if any(check["status"] == "blocked" for check in checks):
        status = "blocked"
    elif any(check["status"] == "passed" for check in checks):
        status = "passed"
    else:
        status = "not_evaluated"
    return {"schema_version": "agent-guardrails-v1", "status": status, "checks": checks}


def build_pending_review(
    run: dict[str, Any],
    registry: ToolRegistry | None = None,
) -> dict[str, Any] | None:
    """Require a recorded human decision when a reviewable simulation tool succeeded."""

    if run.get("status") != "completed":
        return None
    review_tools = (
        frozenset(tool.name for tool in registry.tools() if tool.requires_review)
        if registry is not None
        else DEFAULT_REVIEW_TOOLS
    )
    evidence = [
        item
        for item in run.get("evidence", [])
        if item.get("status") == "ok" and item.get("tool_name") in review_tools
    ]
    if not evidence:
        return None
    return {
        "schema_version": "agent-human-review-v1",
        "status": "pending",
        "source_tool_call_ids": [item["tool_call_id"] for item in evidence],
        "decision": None,
        "reviewer": None,
        "note": None,
        "decided_at": None,
        "execution_status": "not_executed",
    }
