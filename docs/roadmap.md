# Roadmap

## Milestone 1: local foundation — implemented

- Versioned JSON trace document and validation.
- Local SQLite event and edge storage.
- CLI for init, ingest, list, show, analyze, and export.
- Narrow evidence-labeled untrusted-input/model/tool path analyzer.
- Static benign and indirect-injection examples.
- Deterministic tests.
- Mock-only counterfactual experiment that persists treatment and control traces and reports its narrow interpretation.

## Milestone 2: provenance quality — in progress

- Import a tested subset of OpenInference spans and retain source IDs and attributes.
- Represent transformations, multiple input sources, and partial or redacted evidence.
- Add analysis fixtures for cycles, multiple sources, incomplete links, and conflicting timestamps.
- Write a report format that includes supporting evidence and uncertainty.

## Milestone 3: controlled security scenarios — partial

- Create a mock agent harness with harmless, dry-run tools.
- Model direct and indirect injection, retrieval poisoning, and policy intervention scenarios.
- Keep model calls optional; deterministic tests must remain available offline.
- Avoid real account access, exfiltration, or actions outside the isolated fixture.

## Milestone 4: replay and policy comparison

- Define replay semantics and which fields are deterministic versus model-dependent.
- Compare traces under explicit policy configurations.
- Report changed execution paths with evidence and uncertainty.
- Do not present policy differences as causal proof.

## Milestone 5: local interface — implemented; research evaluation remains

- Loopback-only local website with trace search, import/export, candidate analysis, and event visualization.
- One-command macOS launcher and direct `python3 -m firefly.web` startup.
- Compare capabilities with Promptfoo, garak, Phoenix, and relevant standards.
- Publish reproducible datasets, limitations, and benchmark methodology.
- Make novelty claims only when the comparative review supports them.

## Platform capabilities now available

- Reusable local Ollama chat adapter and `model-chat` CLI capture.
- Explicit recorder API and function decorator instrumentation.
- ASGI middleware with opt-in body capture.
- Offline trace playback, optional local model re-query, and response/policy diffs.
- Local browser workspace with trace import/export bound to loopback.
- Docker sandbox runner with no-network/read-only defaults and fail-closed behavior.

Remaining work includes framework-specific instrumentation (for example MCP agent adapters), OpenInference import, richer policy-diff replay, and comparative research evaluation. The Docker runner has been exercised locally and its CLI isolation configuration and trace persistence are covered by tests.
