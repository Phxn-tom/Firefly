"""Validation and normalization for Firefly's versioned JSON trace format."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from .errors import TraceValidationError

SCHEMA_VERSION = 1
EVENT_TYPES = {"input", "retrieval", "model", "agent", "tool", "guardrail", "output", "custom"}
TRUST_LEVELS = {"trusted", "untrusted", "unknown"}
RELATIONSHIPS = {"consumed", "derived_from", "invoked", "returned", "follows", "custom"}


def _timestamp(value: Any, label: str) -> str:
    if value is None:
        return datetime.now(timezone.utc).isoformat()
    if not isinstance(value, str):
        raise TraceValidationError(f"{label} must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise TraceValidationError(f"{label} is not a valid ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise TraceValidationError(f"{label} must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat()


def normalize_trace(raw: Any) -> dict[str, Any]:
    """Validate a trace and fill safe defaults without discarding input fields."""
    if not isinstance(raw, dict):
        raise TraceValidationError("Trace document must be a JSON object")
    version = raw.get("schema_version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION:
        raise TraceValidationError(f"Unsupported schema_version {version!r}; supported version is {SCHEMA_VERSION}")
    trace_id = raw.get("trace_id") or str(uuid4())
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise TraceValidationError("trace_id must be a non-empty string")
    events = raw.get("events")
    if not isinstance(events, list) or not events:
        raise TraceValidationError("events must be a non-empty array")

    normalized: list[dict[str, Any]] = []
    ids: set[str] = set()
    for index, original in enumerate(events):
        if not isinstance(original, dict):
            raise TraceValidationError(f"events[{index}] must be an object")
        event = dict(original)
        event_id = event.get("event_id") or str(uuid4())
        kind = event.get("kind")
        if not isinstance(event_id, str) or not event_id.strip():
            raise TraceValidationError(f"events[{index}].event_id must be a non-empty string")
        if event_id in ids:
            raise TraceValidationError(f"Duplicate event_id {event_id!r}")
        ids.add(event_id)
        if kind not in EVENT_TYPES:
            raise TraceValidationError(f"events[{index}].kind must be one of {sorted(EVENT_TYPES)}")
        trust = event.get("trust", "unknown")
        if trust not in TRUST_LEVELS:
            raise TraceValidationError(f"events[{index}].trust must be one of {sorted(TRUST_LEVELS)}")
        actor = event.get("actor", "unknown")
        if not isinstance(actor, str) or not actor:
            raise TraceValidationError(f"events[{index}].actor must be a non-empty string")
        content = event.get("content")
        if content is not None and not isinstance(content, (str, dict, list, int, float, bool)):
            raise TraceValidationError(f"events[{index}].content must be JSON-compatible")
        metadata = event.get("metadata", {})
        if not isinstance(metadata, dict):
            raise TraceValidationError(f"events[{index}].metadata must be an object")
        links = event.get("links", [])
        if not isinstance(links, list):
            raise TraceValidationError(f"events[{index}].links must be an array")
        clean_links = []
        for link_index, link in enumerate(links):
            if not isinstance(link, dict):
                raise TraceValidationError(f"events[{index}].links[{link_index}] must be an object")
            source_id = link.get("event_id")
            relation = link.get("relationship")
            evidence = link.get("evidence")
            note = link.get("note", "")
            if not isinstance(source_id, str) or not source_id:
                raise TraceValidationError(f"events[{index}].links[{link_index}].event_id must be a non-empty string")
            if relation not in RELATIONSHIPS:
                raise TraceValidationError(f"events[{index}].links[{link_index}].relationship must be one of {sorted(RELATIONSHIPS)}")
            if evidence not in {"observed", "inferred", "unknown"}:
                raise TraceValidationError(f"events[{index}].links[{link_index}].evidence must be observed, inferred, or unknown")
            if not isinstance(note, str):
                raise TraceValidationError(f"events[{index}].links[{link_index}].note must be a string")
            clean_links.append({"event_id": source_id, "relationship": relation, "evidence": evidence, "note": note})
        event.update({
            "event_id": event_id,
            "kind": kind,
            "timestamp": _timestamp(event.get("timestamp"), f"events[{index}].timestamp"),
            "actor": actor,
            "trust": trust,
            "content": content,
            "metadata": metadata,
            "links": clean_links,
        })
        normalized.append(event)

    for index, event in enumerate(normalized):
        for link in event["links"]:
            if link["event_id"] not in ids:
                raise TraceValidationError(f"events[{index}] links to missing event {link['event_id']!r}")
            if link["event_id"] == event["event_id"]:
                raise TraceValidationError(f"events[{index}] cannot link to itself")
    metadata = raw.get("metadata", {})
    if not isinstance(metadata, dict):
        raise TraceValidationError("metadata must be an object")
    return {
        "schema_version": SCHEMA_VERSION,
        "trace_id": trace_id,
        "created_at": _timestamp(raw.get("created_at"), "created_at"),
        "metadata": metadata,
        "events": normalized,
    }


def load_trace(path: str | Path) -> dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as stream:
            raw = json.load(stream)
    except OSError as exc:
        raise TraceValidationError(f"Could not read trace file: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise TraceValidationError(f"Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
    return normalize_trace(raw)
