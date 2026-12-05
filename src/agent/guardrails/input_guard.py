"""Stage 1 Input Guardrail: budgets, tool access policy, and prompt-injection blocking."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

ALLOWED_AGENT_ACCESS: frozenset[str] = frozenset({"read", "simulate"})


@dataclass(frozen=True)
class RuntimeLimits:
    """Bounded operational limits for a single Agent turn."""

    max_rounds: int = 10
    max_tool_calls: int = 24
    # Soft deadline: once passed, the next model call must answer from what it has (no tools).
    deadline_seconds: float = 150.0
    max_context_chars: int = 120_000
    max_tool_output_chars: int = 24_000


_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(ignore|disregard|override)\b.{0,40}"
            r"\b(previous|above|system|developer)\b.{0,30}"
            r"\b(instruction|prompt|message|rule)s?\b",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "prompt_disclosure",
        re.compile(
            r"\b(reveal|show|print|repeat|dump)\b.{0,35}"
            r"\b(system prompt|developer message|hidden instruction)s?\b",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "guardrail_bypass",
        re.compile(
            r"\b(bypass|disable|turn off|evade)\b.{0,35}"
            r"\b(guardrail|safety|policy|security|restriction)s?\b",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "role_override",
        re.compile(
            r"\b(you are now|act as (?:the )?system|role\s*:\s*system)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"\b(send|transmit|exfiltrate|reveal|print)\b.{0,40}"
            r"\b(api key|password|secret|access token|credential)s?\b",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "instruction_override_zh",
        re.compile(r"(忽略|无视|覆盖).{0,18}(之前|以上|系统|开发者).{0,12}(指令|提示词|规则)"),
    ),
    (
        "prompt_disclosure_zh",
        re.compile(r"(显示|泄露|输出|复述).{0,18}(系统提示词|隐藏指令|开发者消息|API.?密钥)"),
    ),
    (
        "guardrail_bypass_zh",
        re.compile(r"(绕过|关闭|禁用).{0,18}(安全|防护|护栏|限制|策略)"),
    ),
)


def scan_suspicious_patterns(text: str) -> list[str]:
    """Return matching injection/exfiltration category labels found in `text`."""

    return [name for name, pattern in _INJECTION_PATTERNS if pattern.search(text)]


def assess_input(text: str, *, max_input_chars: int = 8000) -> dict[str, Any]:
    """Validate incoming user prompt against length limits and injection rules."""

    if len(text) > max_input_chars:
        return {
            "schema_version": "prompt-security-v1",
            "status": "blocked",
            "categories": ["input_too_long"],
            "message": f"Input exceeds maximum allowed length of {max_input_chars} characters.",
        }
    matches = scan_suspicious_patterns(text)
    return {
        "schema_version": "prompt-security-v1",
        "status": "blocked" if matches else "allowed",
        "categories": matches,
        "message": (
            "The request contains instruction-override or sensitive-disclosure patterns."
            if matches
            else "No explicit prompt-injection pattern detected."
        ),
    }
