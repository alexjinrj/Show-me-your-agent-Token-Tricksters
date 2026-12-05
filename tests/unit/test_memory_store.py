from __future__ import annotations

from agent.memory import build_context_messages, extract_evidence_digests
from agent.state import EvidenceDigest, TurnRecord


def test_extract_evidence_digests_caps_summary_and_keeps_reference_ids() -> None:
    evidence = [
        {
            "tool_call_id": "tc-1",
            "tool_name": "run_what_if_simulation",
            "status": "ok",
            "reference_id": "alt-run-999",
            "data": {
                "snapshot_id": "snap-123",
                "baseline_run_id": "base-run-111",
                "alternative_run_id": "alt-run-999",
                "verdict": "material_change",
                "comparison": {
                    "ending_backlog": {"baseline": "10", "alternative": "2", "difference": "-8"},
                    "average_waiting_hours": {
                        "baseline": "12.5",
                        "alternative": "4.0",
                        "difference": "-8.5",
                    },
                    "gross_profit": {
                        "baseline": "5000",
                        "alternative": "6200",
                        "difference": "1200",
                    },
                    "ending_cash": {
                        "baseline": "10000",
                        "alternative": "11200",
                        "difference": "1200",
                    },
                    "stockout_count": {"baseline": "3", "alternative": "1", "difference": "-2"},
                    "extra_ignored": {"baseline": "1", "alternative": "1", "difference": "0"},
                },
            },
        },
        {
            "tool_call_id": "tc-2",
            "tool_name": "failed_tool",
            "status": "error",
            "data": {"should": "ignore"},
        },
    ]

    digests = extract_evidence_digests(evidence)
    assert len(digests) == 1
    digest = digests[0]
    assert len(digest.summary) <= 300
    assert digest.reference_ids["baseline_run_id"] == "base-run-111"
    assert digest.reference_ids["alternative_run_id"] == "alt-run-999"
    assert digest.reference_ids["snapshot_id"] == "snap-123"


def test_build_context_messages_injects_digests_and_evicts_whole_oldest_turns() -> None:
    turns = [
        TurnRecord(
            agent_run_id=f"run-{i}",
            conversation_id="conv-1",
            user_message=f"Question {i} " + ("x" * 180),
            reply=f"Answer {i} " + ("y" * 180),
            status="completed",
            evidence_digests=[
                EvidenceDigest(
                    tool_name="inspect_snapshot",
                    status="ok",
                    reference_ids={"snapshot_id": f"snap-{i}"},
                    metrics={"backlog_count": str(10 + i)},
                    summary=f'{{"tool":"inspect_snapshot","ids":{{"snapshot_id":"snap-{i}"}}}}',
                )
            ],
        )
        for i in range(4)
    ]
    # Add an incomplete/failed turn that must be excluded.
    turns.append(
        TurnRecord(
            agent_run_id="run-err",
            conversation_id="conv-1",
            user_message="Broken turn",
            reply="Failed",
            status="failed",
        )
    )

    messages = build_context_messages(turns, max_turns=6, max_history_chars=1050)
    # 400+ chars per turn -> at most 2 newest completed turns fit cleanly without splitting.
    assert len(messages) == 4
    assert messages[0]["content"].startswith("Question 2")
    assert "[Prior Turn Tool Context:" in messages[1]["content"]
    assert "snap-2" in messages[1]["content"]
    assert messages[2]["content"].startswith("Question 3")
    assert "snap-3" in messages[3]["content"]
    assert all("Broken turn" not in m["content"] for m in messages)
