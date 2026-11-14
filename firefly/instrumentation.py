"""Small explicit instrumentation helpers for recording agent execution."""

from __future__ import annotations

from datetime import datetime, timezone
from contextvars import ContextVar, Token
from functools import wraps
import inspect
import json
from typing import Any
from uuid import uuid4


def _safe(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        return repr(value)


class _TraceContext:
    def __init__(self, recorder: "TraceRecorder", parents: list[str]):
        self.recorder = recorder
        self.parents = parents


_ACTIVE_TRACE: ContextVar[_TraceContext | None] = ContextVar("firefly_active_trace", default=None)


def current_recorder() -> "TraceRecorder | None":
    context = _ACTIVE_TRACE.get()
    return context.recorder if context else None


def current_event_ids(recorder: "TraceRecorder") -> list[str]:
    context = _ACTIVE_TRACE.get()
    return list(context.parents) if context and context.recorder is recorder else []


def _set_current_event_ids(recorder: "TraceRecorder", event_ids: list[str]) -> None:
    context = _ACTIVE_TRACE.get()
    if context is not None and context.recorder is recorder:
        context.parents = list(event_ids)


class TraceRecorder:
    """Collect events/links in memory and persist them as one Firefly trace."""

    def __init__(self, trace_id: str | None = None, metadata: dict[str, Any] | None = None):
        self.trace_id = trace_id or f"trace-{uuid4().hex}"
        self.metadata = metadata or {}
        self.events: list[dict[str, Any]] = []

    def event(self, kind: str, actor: str, content: Any = None, *, trust: str = "unknown",
              metadata: dict[str, Any] | None = None, links: list[dict[str, str]] | None = None,
              event_id: str | None = None) -> str:
        eid = event_id or f"evt-{uuid4().hex}"
        self.events.append({
            "event_id": eid, "kind": kind, "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": actor, "trust": trust, "content": content, "metadata": metadata or {},
            "links": links or [],
        })
        context = _ACTIVE_TRACE.get()
        if context is not None and context.recorder is self:
            context.parents = [eid]
        return eid

    def link(self, source_event_id: str, relationship: str = "follows", evidence: str = "observed", note: str = "") -> dict[str, str]:
        return {"event_id": source_event_id, "relationship": relationship, "evidence": evidence, "note": note}

    def document(self) -> dict[str, Any]:
        return {"schema_version": 1, "trace_id": self.trace_id, "metadata": self.metadata, "events": self.events}

    def persist(self, store: Any) -> dict[str, Any]:
        return store.ingest(self.document())


class FireflyASGIMiddleware:
    """ASGI request/response instrumentation for FastAPI, Starlette, or plain ASGI.

    Body capture is disabled by default. Set capture_body=True only in controlled
    environments because request/response bodies can contain secrets or personal data.
    """

    def __init__(self, app: Any, store: Any, *, capture_body: bool = False, input_trust: str = "untrusted"):
        self.app, self.store, self.capture_body, self.input_trust = app, store, capture_body, input_trust

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        recorder = TraceRecorder(metadata={"instrumentation": "asgi", "http_method": scope.get("method"),
                                           "http_path": scope.get("path")})
        request_content: dict[str, Any] = {"method": scope.get("method"), "path": scope.get("path"),
                                           "query_string": scope.get("query_string", b"").decode("latin1")}
        if "content-type" in headers:
            request_content["content_type"] = headers["content-type"]
        request_event = recorder.event("input", "asgi-request", request_content, trust=self.input_trust)
        request_bytes = bytearray()
        response_bytes = bytearray()
        state: dict[str, Any] = {"status": None, "completed": False, "body_bytes": 0}

        async def traced_receive():
            message = await receive()
            if self.capture_body and message.get("type") == "http.request":
                request_bytes.extend(message.get("body", b""))
            return message

        async def traced_send(message):
            if message.get("type") == "http.response.start":
                state["status"] = message.get("status")
            if self.capture_body and message.get("type") == "http.response.body":
                response_bytes.extend(message.get("body", b""))
            elif message.get("type") == "http.response.body":
                state["body_bytes"] += len(message.get("body", b""))
            await send(message)
            if message.get("type") == "http.response.body" and not message.get("more_body", False):
                state["completed"] = True

        context_token: Token = _ACTIVE_TRACE.set(_TraceContext(recorder, [request_event]))
        try:
            await self.app(scope, traced_receive, traced_send)
        except Exception as exc:
            if self.capture_body and request_bytes:
                request_content["body"] = request_bytes.decode("utf-8", errors="replace")
            recorder.event("custom", "asgi-error", {"error_type": type(exc).__name__, "error": str(exc)},
                           links=[recorder.link(request_event, "follows")])
            recorder.persist(self.store)
            raise
        finally:
            _ACTIVE_TRACE.reset(context_token)
        if self.capture_body and request_bytes:
            request_content["body"] = request_bytes.decode("utf-8", errors="replace")
        response_content: dict[str, Any] = {"status": state["status"], "completed": state["completed"],
                                            "body_bytes": len(response_bytes) if self.capture_body else state["body_bytes"]}
        if self.capture_body and response_bytes:
            response_content["body"] = response_bytes.decode("utf-8", errors="replace")
        recorder.event("output", "asgi-response", response_content,
                       links=[recorder.link(request_event, "follows")])
        recorder.persist(self.store)


def instrument_function(recorder: TraceRecorder, *, kind: str, actor: str,
                        input_event_ids: list[str] | None = None, trust: str = "unknown"):
    """Decorator that automatically records function input/output and failures.

    Apply to controlled agent, retrieval, or mock-tool functions. Captured arguments
    may contain sensitive values and are persisted as trace content by design.
    """
    def decorate(function):
        def start(args, kwargs):
            parents = input_event_ids if input_event_ids is not None else current_event_ids(recorder)
            relation = "invoked" if kind == "tool" else "consumed"
            input_id = recorder.event(kind, actor, {"args": _safe(args), "kwargs": _safe(kwargs)}, trust=trust,
                                      links=[recorder.link(eid, relation) for eid in parents])
            return input_id

        def fail(input_id, exc):
            recorder.event("custom", actor, {"error_type": type(exc).__name__, "error": str(exc)},
                           links=[recorder.link(input_id, "follows")])

        if inspect.iscoroutinefunction(function):
            @wraps(function)
            async def async_wrapped(*args, **kwargs):
                input_id = start(args, kwargs)
                try:
                    output = await function(*args, **kwargs)
                except Exception as exc:
                    fail(input_id, exc)
                    raise
                recorder.event("output", actor, _safe(output), links=[recorder.link(input_id, "derived_from")])
                _set_current_event_ids(recorder, [input_id])
                return output
            return async_wrapped

        @wraps(function)
        def wrapped(*args, **kwargs):
            input_id = start(args, kwargs)
            try:
                output = function(*args, **kwargs)
            except Exception as exc:
                fail(input_id, exc)
                raise
            recorder.event("output", actor, _safe(output), links=[recorder.link(input_id, "derived_from")])
            _set_current_event_ids(recorder, [input_id])
            return output
        return wrapped
    return decorate
