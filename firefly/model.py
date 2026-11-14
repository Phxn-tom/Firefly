"""Reusable, local Ollama chat adapter with optional Firefly instrumentation."""

from __future__ import annotations

import json
from typing import Any, Callable, Protocol
from urllib.request import Request, urlopen

from .errors import FireflyError
from .instrumentation import TraceRecorder, current_event_ids, current_recorder


class ModelError(FireflyError):
    pass


class ChatAdapter(Protocol):
    """Minimal provider contract consumed by replay and instrumented applications."""

    def chat(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]] | None = None,
             options: dict[str, Any] | None = None, recorder: TraceRecorder | None = None,
             source_event_ids: list[str] | None = None) -> dict[str, Any]: ...


class OllamaChat:
    """Ollama adapter. It never runs returned tool calls; callers decide what to do."""

    def __init__(self, model: str, host: str = "http://127.0.0.1:11434", timeout: int = 300):
        self.model, self.host, self.timeout = model, host.rstrip("/"), timeout

    def chat(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]] | None = None,
             options: dict[str, Any] | None = None, recorder: TraceRecorder | None = None,
             source_event_ids: list[str] | None = None,
             response_guard: Callable[[dict[str, Any]], tuple[dict[str, Any], bool]] | None = None,
             trace_request_redactor: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None) -> dict[str, Any]:
        if recorder is None:
            recorder = current_recorder()
        if recorder is not None and source_event_ids is None:
            source_event_ids = current_event_ids(recorder)
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": False,
                                "options": options or {"temperature": 0}}
        if tools:
            body["tools"] = tools
        req = Request(self.host + "/api/chat", data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(req, timeout=self.timeout) as response:
                result = json.loads(response.read().decode())
        except Exception as exc:
            raise ModelError(f"Local Ollama request failed: {exc}") from exc
        message = result.get("message")
        if not isinstance(message, dict):
            raise ModelError("Ollama response has no message object")
        guard_blocked = False
        if response_guard is not None:
            message, guard_blocked = response_guard(message)
        if recorder is not None:
            links = [recorder.link(eid, "consumed", "observed", "Recorded model request input")
                     for eid in (source_event_ids or [])]
            recorded_messages = trace_request_redactor(messages) if trace_request_redactor else messages
            recorder.event("model", "ollama:" + self.model,
                           {"messages": recorded_messages, "response": message},
                           metadata={"provider": "ollama", "model": self.model,
                                     "native_tool_calls": message.get("tool_calls", []),
                                     "tools": tools or [], "options": options or {"temperature": 0},
                                     "output_guard": "blocked" if guard_blocked else "checked" if response_guard else "not_configured"},
                           links=links)
        return message
