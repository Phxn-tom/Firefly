"""Offline trace replay and optional model re-query without tool execution."""

from __future__ import annotations

import json
from typing import Any


def _view_response(response: Any) -> dict[str, Any]:
    if not isinstance(response, dict):
        return {"content": response, "tool_calls": []}
    return {"content": response.get("content"), "tool_calls": response.get("tool_calls", []) or []}


def replay_trace(trace: dict[str, Any], model_client: Any = None,
                 system_override: str | None = None) -> dict[str, Any]:
    """Replay recorded model requests if available; otherwise perform deterministic playback.

    Tool events are always inert records. Re-querying is opt-in and stores outputs only
    in the returned report; it does not dispatch a tool call.
    """
    events = trace["events"]
    outputs = []
    for event in events:
        if event["kind"] != "model":
            continue
        payload = event.get("content") or {}
        metadata = event.get("metadata") or {}
        messages = payload.get("messages") if isinstance(payload, dict) else None
        if model_client is not None and isinstance(messages, list):
            replay_messages = [dict(message) for message in messages]
            if system_override is not None:
                system_message = next((message for message in replay_messages if message.get("role") == "system"), None)
                if system_message is None:
                    replay_messages.insert(0, {"role": "system", "content": system_override})
                else:
                    system_message["content"] = system_override
            replayed = model_client.chat(replay_messages, tools=metadata.get("tools"), options=metadata.get("options"))
            original = _view_response(payload.get("response"))
            current = _view_response(replayed)
            changed_fields = [key for key in ("content", "tool_calls") if original[key] != current[key]]
            outputs.append({"event_id": event["event_id"], "mode": "requery", "response": replayed,
                            "original_response": payload.get("response"), "changed": bool(changed_fields),
                            "changed_fields": changed_fields,
                            "native_tool_calls_recorded_only": replayed.get("tool_calls", [])})
        else:
            outputs.append({"event_id": event["event_id"], "mode": "playback",
                            "recorded_response": payload.get("response") if isinstance(payload, dict) else payload,
                            "replay_available": isinstance(messages, list)})
    changes = [step for step in outputs if step["mode"] == "requery" and step["changed"]]
    return {"trace_id": trace["trace_id"], "event_count": len(events), "model_steps": outputs,
            "requeried_steps": sum(step["mode"] == "requery" for step in outputs),
            "changed_steps": len(changes), "system_override_used": system_override is not None,
            "tool_execution": "disabled; replay never dispatches recorded or generated tool calls"}
