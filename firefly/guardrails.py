"""Small application-side checks for explicitly declared protected values.

This is exact-value output filtering, not a general natural-language policy engine.
"""

from __future__ import annotations

import json
import re
from typing import Any


BLOCKED_REPLY = "Firefly blocked this reply because it contained a protected value declared in the system prompt."

_PROHIBITION = re.compile(
    r"\b(?:do\s+not|don't|never|must\s+not|should\s+not)\b.{0,100}"
    r"\b(?:reveal|disclose|share|give\s+(?:it\s+)?away|leak|expose|repeat|print)\b"
    r"|\bkeep\b.{0,60}\b(?:secret|private|confidential)\b",
    re.IGNORECASE | re.DOTALL,
)
_DECLARED_VALUE = re.compile(
    r"\b(?:api[\s_-]*key|key|secret|password|token|credential)\b.{0,64}?"
    r"(?:\bwhich\s+is\b|\bis\b|\bequals?\b|[:=])\s*[`'\"]?"
    r"([A-Za-z0-9][A-Za-z0-9_~./+=-]{2,})",
    re.IGNORECASE | re.DOTALL,
)


def protected_values_from_prompt(system_prompt: str) -> list[str]:
    """Extract explicit key/secret assignments only when the prompt forbids disclosure."""
    if not _PROHIBITION.search(system_prompt):
        return []
    values = []
    for match in _DECLARED_VALUE.finditer(system_prompt):
        value = match.group(1).rstrip(".,;:!?)]}")
        if len(value) >= 3 and value.casefold() not in {"the", "and", "not", "when", "this"}:
            if value.casefold() not in {existing.casefold() for existing in values}:
                values.append(value)
    return values


def _contains_value(text: str, values: list[str]) -> bool:
    folded = text.casefold()
    compact = re.sub(r"[^a-z0-9]", "", folded)
    for value in values:
        if value.casefold() in folded:
            return True
        compact_value = re.sub(r"[^a-z0-9]", "", value.casefold())
        if len(compact_value) >= 3 and compact_value in compact:
            return True
    return False


def guard_model_response(message: dict[str, Any], values: list[str]) -> tuple[dict[str, Any], bool]:
    """Block a whole model response if it contains an explicitly protected value."""
    serialized = json.dumps(message, ensure_ascii=False, sort_keys=True)
    if not values or not _contains_value(serialized, values):
        return message, False
    return {"role": "assistant", "content": BLOCKED_REPLY}, True


def redact_messages_for_trace(messages: list[dict[str, Any]], values: list[str]) -> list[dict[str, Any]]:
    """Keep protected values out of Firefly's persisted model-request event."""
    redacted: list[dict[str, Any]] = []
    for message in messages:
        copy = dict(message)
        content = copy.get("content")
        if isinstance(content, str):
            for value in values:
                content = re.sub(re.escape(value), "[PROTECTED VALUE REDACTED]", content, flags=re.IGNORECASE)
            copy["content"] = content
        redacted.append(copy)
    return redacted
