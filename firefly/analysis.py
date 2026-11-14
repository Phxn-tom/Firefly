"""Evidence-aware candidate-chain analysis over recorded event relationships."""

from __future__ import annotations

from typing import Any


def analyze_trace(trace: dict[str, Any]) -> dict[str, Any]:
    """Find recorded untrusted-input-to-tool paths and label the conclusion inferred.

    An edge means only the relationship declared by the trace producer. A path through
    model/agent events is a candidate influence chain, not proof of behavioral causation.
    """
    events = {event["event_id"]: event for event in trace["events"]}
    outgoing: dict[str, list[dict[str, Any]]] = {event_id: [] for event_id in events}
    for target in trace["events"]:
        for link in target.get("links", []):
            source_id = link["event_id"]
            if source_id in events:
                outgoing[source_id].append({**link, "target_event_id": target["event_id"]})

    findings = []
    for source_id, source in events.items():
        if source["trust"] != "untrusted":
            continue
        # Candidate chain requires an explicit recorded consumption/derivation into a model
        # or agent event, then a recorded invocation reaching a tool event.
        for first in outgoing[source_id]:
            middle = events[first["target_event_id"]]
            if middle["kind"] not in {"model", "agent"} or first["relationship"] not in {"consumed", "derived_from"}:
                continue
            for second in outgoing[middle["event_id"]]:
                target = events[second["target_event_id"]]
                if target["kind"] != "tool" or second["relationship"] != "invoked":
                    continue
                findings.append({
                    "finding_id": f"candidate:{source_id}:{middle['event_id']}:{target['event_id']}",
                    "classification": "candidate_influence_chain",
                    "evidence": "inferred",
                    "source_event_id": source_id,
                    "decision_event_id": middle["event_id"],
                    "action_event_id": target["event_id"],
                    "path": [source_id, middle["event_id"], target["event_id"]],
                    "supporting_edges": [
                        {"source": source_id, "target": middle["event_id"], "relationship": first["relationship"], "evidence": first["evidence"]},
                        {"source": middle["event_id"], "target": target["event_id"], "relationship": second["relationship"], "evidence": second["evidence"]},
                    ],
                    "explanation": "The trace records untrusted content as consumed by a model/agent step followed by a tool invocation. This is a candidate influence path; sequence and recorded data flow do not prove that the content caused the action.",
                })
    return {"trace_id": trace["trace_id"], "finding_count": len(findings), "findings": findings}
