# Architecture decisions

## Scope of the first release

Firefly starts as an offline trace workflow. Its research question is whether evidence about untrusted input provenance can be connected usefully to later model decisions and agent actions. It is not initially a general prompt-injection detector or a tracing SDK.

## Data flow

```text
JSON trace -> schema validation -> SQLite transaction -> query/export -> candidate-chain analysis
```

The importer stores source and target event IDs, relationship type, evidence class, and a human-readable note. An edge with `observed` evidence means the trace producer recorded that relationship; it does not mean Firefly independently verified the instrumentation.

## Why SQLite and the standard library

The initial use case is a single developer inspecting reproducible local traces. SQLite provides durable relational storage, transactions, indexes, and foreign-key checks without a server. Python's standard library keeps runtime setup light and works on Apple Silicon without GPU dependencies. NetworkX, FastAPI, UI libraries, and model clients can be considered when concrete requirements justify their added dependencies.

## Why not a custom graph engine yet

The first analyzer needs only directed adjacency over events and a narrow path pattern. SQLite stores edges, while Python constructs adjacency for analysis. This keeps the data model inspectable and avoids prematurely coupling file format or storage to one graph package.

## Evidence semantics

- **Observed:** a producer explicitly records an event or edge. This is a statement about the trace, not independent validation.
- **Inferred:** a Firefly rule derives a candidate relationship from recorded evidence.
- **Unknown:** evidence is absent or cannot be classified.

Firefly must preserve the distinction through import, storage, analysis, and reports. Candidate influence paths must include their supporting edges and an explanation. Correlation, sequence, and data-flow metadata do not establish causation.

## Privacy and threat boundaries

Trace data may contain secrets or personal information. The first release does not send data over a network and does not execute trace content. Local SQLite is not encrypted by Firefly. Filesystem permissions, backups, and trace minimization remain the operator's responsibility. Future integrations must be opt-in and must clearly identify any external destination.

## Interoperability

The event kinds and metadata are Firefly's compact initial schema. An importer should map a documented subset of OpenInference/Otel spans, preserve original attributes where possible, and retain source span IDs. Firefly should not claim full specification compatibility until conformance tests cover it.

## Platform layers

- The reusable Ollama adapter sends local `/api/chat` requests and records messages/outputs when given a recorder. Tool calls are returned as data and never dispatched by the adapter.
- Instrumentation is opt-in: applications wrap selected functions with `instrument_function`, add `FireflyASGIMiddleware` to an ASGI app, or call `TraceRecorder.event` directly. Firefly does not monkey-patch third-party frameworks. ASGI body capture is off by default.
- Replay uses captured responses by default. Optional re-query sends captured model messages to an explicitly selected local model and compares content/tool-call fields, optionally under a changed system policy. It never executes tool calls.
- The browser explorer is a standard-library HTTP server bound to loopback. It offers only read endpoints and does not authenticate users; local machine access is trusted.
- The sandbox runner requests Docker network isolation, read-only filesystem, no host mount by default, optional single-directory read-only workspace, no capabilities, no-new-privileges, a non-root UID, resource/output limits, and timeout cleanup. Firefly refuses host execution when Docker is stopped. These flags reduce risk but are not a substitute for reviewing the image and command.
