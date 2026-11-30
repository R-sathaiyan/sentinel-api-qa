"""Centralized scrubbing for prompts, logs, and reports."""

from __future__ import annotations

import re
from typing import Any

SENSITIVE_KEY = re.compile(
    r"(authorization|api[-_]?key|token|password|secret|email|phone|ssn|address|"
    r"access[_-]?token|refresh[_-]?token)",
    re.IGNORECASE,
)
BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)\b"
    r"(\s*[:=]\s*)(['\"]?)[^\s,;'\"]+\3"
)
UNSAFE_PROBE = re.compile(
    r"(?i)(<\s*script\b|javascript\s*:|union\s+(?:all\s+)?select\b|"
    r"(?:'|%27)\s*or\s+(?:'|%27)?\w+\s*=\s*(?:'|%27)?\w+|"
    r"<\s*img\b|onerror\s*=|drop\s+table\b)"
)


def scrub(value: Any, replacement: str = "[REDACTED]") -> Any:
    """Return a recursively scrubbed copy without mutating caller data."""
    if isinstance(value, dict):
        return {
            str(key): replacement if SENSITIVE_KEY.search(str(key)) else scrub(item, replacement)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [scrub(item, replacement) for item in value]
    if isinstance(value, tuple):
        return [scrub(item, replacement) for item in value]
    if isinstance(value, str):
        value = BEARER.sub(f"Bearer {replacement}", value)
        value = SECRET_ASSIGNMENT.sub(lambda match: f"{match.group(1)}{match.group(2)}{replacement}", value)
        return EMAIL.sub(replacement, value)
    return value


def safe_text(value: Any, limit: int = 4000) -> str:
    """Serialize a scrubbed value for bounded log or prompt use."""
    import json

    text = json.dumps(scrub(value), ensure_ascii=False, default=str)
    return text[:limit]


def ensure_safe_test_data(value: Any) -> None:
    """Reject common active injection payloads from generated test request data."""
    if isinstance(value, dict):
        for item in value.values():
            ensure_safe_test_data(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            ensure_safe_test_data(item)
    elif isinstance(value, str) and UNSAFE_PROBE.search(value):
        raise ValueError("Scenario contains a disallowed active security payload")
