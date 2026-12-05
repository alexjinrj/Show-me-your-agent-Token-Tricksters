"""Runtime observability: aggregate latency, token usage, tool calls, and fallback state."""

from __future__ import annotations

from collections import Counter
from typing import Any


def summarize_run(run: dict[str, Any], *, elapsed_ms: int | None = None) -> dict[str, Any]:
    """Build deterministic telemetry summary over a completed or failed Agent turn."""

    events = list(run.get("events", []))
    evidence = list(run.get("evidence", []))
    model_usage = list(run.get("model_usage", []))
    rounds = max((int(event.get("round", 0)) for event in events), default=0)
    tool_counts = Counter(str(item.get("tool_name") or "") for item in evidence)
    error_count = sum(1 for item in evidence if item.get("status") == "error")

    total_tokens = 0
    fallback_used = False
    for usage in model_usage:
        if not isinstance(usage, dict):
            continue
        raw_total = usage.get("total_tokens")
        if isinstance(raw_total, int):
            total_tokens += raw_total
        if usage.get("fallback_used"):
            fallback_used = True

    summary: dict[str, Any] = {
        "schema_version": "agent-observability-v2",
        "status": run.get("status"),
        "rounds_with_tools": rounds,
        "tool_call_count": len(evidence),
        "tool_error_count": error_count,
        "tools_used": dict(sorted(tool_counts.items())),
        "active_skills": list(run.get("active_skills", [])),
        "model_round_count": len(model_usage),
        "total_tokens": total_tokens,
        "fallback_used": fallback_used,
        "guardrails_status": (run.get("guardrails") or {}).get("status"),
    }
    if elapsed_ms is not None:
        summary["elapsed_ms"] = elapsed_ms
    return summary
