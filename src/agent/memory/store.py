"""Cross-turn memory abstraction with EvidenceDigest recall and whole-turn eviction."""

from __future__ import annotations

import json
from typing import Any, Protocol

from agent.state import EvidenceDigest, TurnRecord

_REFERENCE_KEYS = (
    "snapshot_id",
    "session_id",
    "baseline_session_id",
    "alternative_session_id",
    "baseline_run_id",
    "alternative_run_id",
    "simulation_run_id",
    "order_number",
    "table",
)


class ConversationMemoryStore(Protocol):
    """Persistence contract injected into the Agent runtime without SQL coupling."""

    def save(self, run: dict[str, Any]) -> None: ...
    def load(self, run_id: str) -> dict[str, Any] | None: ...
    def recent_turns(self, conversation_id: str, *, limit: int = 6) -> list[TurnRecord]: ...


def _collect_reference_ids(data: dict[str, Any], top_ref: Any) -> dict[str, str]:
    refs: dict[str, str] = {}
    if isinstance(top_ref, str) and top_ref:
        refs["reference_id"] = top_ref
    for key in _REFERENCE_KEYS:
        val = data.get(key)
        if isinstance(val, str) and val:
            refs[key] = val
    return refs


def _collect_top_metrics(data: dict[str, Any], *, max_metrics: int = 5) -> dict[str, str]:
    metrics: dict[str, str] = {}
    # Step 1: Collect scalar top-level KPIs or nested summary scalars (up to max_metrics).
    candidate_sources: list[dict[str, Any]] = [data]
    for nested_key in ("summary", "kpis", "comparison"):
        nested = data.get(nested_key)
        if isinstance(nested, dict):
            candidate_sources.append(nested)

    for source in candidate_sources:
        for key, value in source.items():
            if key in _REFERENCE_KEYS or key.startswith("_"):
                continue
            if isinstance(value, (str, int, float, bool)):
                metrics[str(key)] = str(value)[:40]
            elif isinstance(value, dict) and "difference" in value:
                metrics[str(key)] = (
                    f"{value.get('baseline', '?')}->{value.get('alternative', '?')}"
                    f"(d={value.get('difference', '?')})"
                )[:48]
            if len(metrics) >= max_metrics:
                return metrics
    return metrics


def extract_evidence_digests(evidence: list[dict[str, Any]]) -> list[EvidenceDigest]:
    """Build compact (<300 char) structured summaries from successful tool evidence items."""

    digests: list[EvidenceDigest] = []
    for item in evidence:
        if item.get("status") != "ok":
            continue
        tool_name = str(item.get("tool_name") or "unknown")
        data = item.get("data")
        data_dict = data if isinstance(data, dict) else {}

        # Step 1: Pull structured IDs (session/run/snapshot) and top 5 metrics.
        refs = _collect_reference_ids(data_dict, item.get("reference_id"))
        metrics = _collect_top_metrics(data_dict, max_metrics=5)

        # Step 2: Assemble compact <=300 char digest string, trimming if needed.
        payload: dict[str, Any] = {"tool": tool_name}
        if refs:
            payload["ids"] = refs
        if metrics:
            payload["metrics"] = metrics
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 300 and len(metrics) > 0:
            last_key = next(reversed(metrics))
            metrics.pop(last_key)
            if metrics:
                payload["metrics"] = metrics
            else:
                payload.pop("metrics", None)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 300 and refs:
            while len(encoded) > 300 and len(refs) > 1:
                last_ref = next(reversed(refs))
                refs.pop(last_ref)
                payload["ids"] = refs
                encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        summary = encoded[:300]

        digests.append(
            EvidenceDigest(
                tool_name=tool_name,
                status="ok",
                reference_ids=refs,
                metrics=metrics,
                summary=summary,
            )
        )
    return digests


def build_context_messages(
    turns: list[TurnRecord],
    *,
    max_turns: int = 6,
    max_history_chars: int = 24_000,
) -> list[dict[str, Any]]:
    """Format completed historical turns with structured EvidenceDigests within budget."""

    # Step 1: Filter to completed turns and cap to the most recent `max_turns`.
    completed = [turn for turn in turns if turn.status == "completed"][-max_turns:]

    # Step 2: Pair each turn into its user/assistant message block with compact ID/metric digest.
    turn_blocks: list[list[dict[str, Any]]] = []
    for turn in completed:
        digest_lines = [d.summary for d in turn.evidence_digests if d.summary]
        user_content = turn.user_message[:8000]
        assistant_content = turn.reply[:8000]
        if digest_lines:
            context_header = "[Prior Turn Tool Context: " + " | ".join(digest_lines) + "]"
            assistant_content = f"{context_header}\n{assistant_content}"
        turn_blocks.append(
            [
                {"role": "user", "content": user_content},
                {"role": "assistant", "content": assistant_content},
            ]
        )

    # Step 3: Evict oldest WHOLE turns until total history characters fit within budget.
    def _block_chars(block: list[dict[str, Any]]) -> int:
        return sum(len(str(msg.get("content") or "")) for msg in block)

    total_chars = sum(_block_chars(block) for block in turn_blocks)
    while turn_blocks and total_chars > max_history_chars:
        removed = turn_blocks.pop(0)
        total_chars -= _block_chars(removed)

    messages: list[dict[str, Any]] = []
    for block in turn_blocks:
        messages.extend(block)
    return messages
