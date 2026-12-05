"""Stage 3 Output & Pre-Generation Evidence Guardrails."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

# Match signed numbers or percentages while skipping ordinal list items (`1.`) & ISO dates.
_DATE_RE = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b(?:19|20)\d{2}\b")
_LIST_PREFIX_RE = re.compile(r"(?m)^\s*\d+\.\s+")
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_-])([+-]?\d[\d,]*(?:\.\d+)?)(%?)")


def verify_tool_evidence(
    tool_result: dict[str, Any],
    *,
    verifier: str | None,
) -> dict[str, str] | None:
    """Validate tool-returned structural invariants BEFORE the LLM generates its reply."""

    if verifier != "matched_simulation":
        return None
    if tool_result.get("status") != "ok":
        return {"name": "matched_simulation", "status": "not_evaluated"}

    data = tool_result.get("data")
    if not isinstance(data, dict):
        return {"name": "matched_simulation", "status": "blocked"}

    # Step 1: Verify Actual State remained untouched and matched run metadata is consistent.
    baseline_id = data.get("baseline_run_id")
    alternative_id = data.get("alternative_run_id")
    comparison = data.get("comparison")
    actual_unchanged = data.get("actual_state_unchanged") is True
    distinct_runs = bool(baseline_id and alternative_id and baseline_id != alternative_id)
    has_comparison = isinstance(comparison, dict) and len(comparison) > 0
    has_match_keys = bool(
        data.get("snapshot_hash")
        and data.get("horizon_days") is not None
        and data.get("random_seed") is not None
    )

    valid = actual_unchanged and distinct_runs and has_comparison and has_match_keys
    return {
        "name": "matched_simulation",
        "status": "passed" if valid else "blocked",
    }


def _collect_evidence_numbers(value: Any, out: list[Decimal]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.append(Decimal(str(value)))
    elif isinstance(value, str):
        stripped = value.strip().replace(",", "").rstrip("%")
        if stripped and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", stripped):
            try:
                out.append(Decimal(stripped))
            except InvalidOperation:
                pass
    elif isinstance(value, dict):
        for child in value.values():
            _collect_evidence_numbers(child, out)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _collect_evidence_numbers(child, out)


def check_numerical_grounding(
    reply: str,
    evidence: list[dict[str, Any]],
) -> dict[str, Any]:
    """Audit whether key numbers in `reply` match tool evidence within tolerance."""

    ok_evidence = [item for item in evidence if item.get("status") == "ok"]
    if not ok_evidence or not reply.strip():
        return {"name": "numerical_grounding", "status": "not_evaluated"}

    # Step 1: Gather numeric values present in successful tool outputs (+ % scale for ratios).
    raw_nums: list[Decimal] = []
    for item in ok_evidence:
        _collect_evidence_numbers(item.get("data"), raw_nums)
    pct_nums = [num * Decimal("100") for num in raw_nums if abs(num) <= Decimal("1")]

    # Step 2: Extract candidate numbers from reply, ignoring markdown list prefixes and dates/years.
    cleaned = _LIST_PREFIX_RE.sub("", reply)
    cleaned = _DATE_RE.sub(" ", cleaned)
    ungrounded: list[str] = []

    for match in _NUM_RE.finditer(cleaned):
        raw_token = match.group(1).replace(",", "")
        is_percent = bool(match.group(2))
        try:
            candidate = Decimal(raw_token)
        except InvalidOperation:
            continue
        # Allow trivial small integers (0, 1, 2) often used in prose ("top 2 SKUs", "1 worker").
        if not is_percent and candidate in {Decimal("0"), Decimal("1"), Decimal("2")}:
            continue
        pool = (raw_nums + pct_nums) if is_percent else raw_nums
        matched = False
        for ref in pool:
            tolerance = max(Decimal("0.05"), abs(ref) * Decimal("0.01"))
            if abs(candidate - ref) <= tolerance:
                matched = True
                break
        if not matched:
            ungrounded.append(match.group(0))

    return {
        "name": "numerical_grounding",
        "status": "warning" if ungrounded else "passed",
        "ungrounded_numbers": ungrounded[:10],
    }


def finalize_guardrails(
    *,
    prompt_security: dict[str, Any],
    pre_checks: list[dict[str, Any]],
    security_events: list[dict[str, Any]],
    reply: str,
    evidence: list[dict[str, Any]],
) -> dict[str, Any]:
    """Aggregate prompt security, pre-generation tool evidence checks, and numerical grounding."""

    checks: list[dict[str, Any]] = []
    if prompt_security:
        checks.append(
            {
                "name": "prompt_injection",
                "status": "blocked" if prompt_security.get("status") == "blocked" else "passed",
            }
        )
    if security_events:
        checks.append({"name": "indirect_prompt_injection", "status": "flagged"})
    checks.extend(pre_checks)

    grounding = check_numerical_grounding(reply, evidence)
    if grounding["status"] != "not_evaluated":
        checks.append(grounding)

    if any(c.get("status") == "blocked" for c in checks):
        overall = "blocked"
    elif any(c.get("status") in {"passed", "warning", "flagged"} for c in checks):
        overall = "passed"
    else:
        overall = "not_evaluated"

    return {
        "schema_version": "agent-guardrails-v2",
        "status": overall,
        "checks": checks,
    }
