"""Dependency-free terminal presentation for Firefly's local workflows."""

from __future__ import annotations

import json
import os
import sys
from importlib.resources import files
from typing import Any, TextIO

from . import __version__

INK = "\033[38;5;81m"
MINT = "\033[38;5;120m"
GOLD = "\033[38;5;221m"
MUTED = "\033[38;5;245m"
RED = "\033[38;5;203m"
VIOLET = "\033[38;5;141m"
BRIGHT = "\033[1m"
RESET = "\033[0m"

ART = tuple(files("firefly").joinpath("assets/firefly.txt").read_text(encoding="utf-8").splitlines())


def color_enabled(stream: TextIO = sys.stdout) -> bool:
    return bool(getattr(stream, "isatty", lambda: False)()) and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def paint(value: str, color: str, enabled: bool) -> str:
    return f"{color}{value}{RESET}" if enabled else value


def show_banner(stream: TextIO = sys.stderr, force_color: bool | None = None) -> None:
    enabled = color_enabled(stream) if force_color is None else force_color
    for line in ART:
        stream.write(paint(line, INK, enabled) + "\n")
    stream.write("  " + paint("F I R E F L Y", GOLD, enabled) + "  " + paint("//", MUTED, enabled) + "  " + paint("LOCAL SECURITY CONSOLE", MINT, enabled) + "\n")
    stream.write("  " + paint("TRACE THE SIGNAL", INK, enabled) + "  " + paint("·", MUTED, enabled) + "  " + paint(f"v{__version__}", MUTED, enabled) + "\n\n")


def render_dashboard(traces: list[dict[str, Any]], database: str, color: bool = False) -> str:
    total_events = sum(trace["event_count"] for trace in traces)
    lines = [paint("╭─ FIREFLY // FIELD TERMINAL ───────────────────────────────────────╮", MINT, color),
             paint("│  LOCAL TRACE VAULT                                                │", INK, color),
             paint(f"│  {len(traces):>4} traces     {total_events:>5} events     STORAGE: LOCAL ONLY             │", GOLD, color),
             paint("╰───────────────────────────────────────────────────────────────────╯", MINT, color),
             f"DATABASE  {database}"]
    if traces:
        lines.extend(["", paint("RECENT ACTIVITY", VIOLET, color)])
        for trace in traces[-4:][::-1]:
            short_id = trace["trace_id"] if len(trace["trace_id"]) <= 48 else trace["trace_id"][:45] + "..."
            lines.append(f"  {paint('●', MINT, color)}  {short_id:<48} {trace['event_count']:>3} events")
    else:
        lines.extend(["", "No traces in the vault yet.", f"  {paint('→', GOLD, color)} firefly ingest examples/indirect_injection.json"])
    lines.extend(["", paint("QUICK ACTIONS", VIOLET, color),
                  f"  {paint('01', GOLD, color)} firefly list       {paint('02', GOLD, color)} firefly show <trace-id>",
                  f"  {paint('03', GOLD, color)} firefly analyze <trace-id>   {paint('04', GOLD, color)} firefly ollama-experiment",
                  "  `--json` for scripts  ·  `--help` for all commands"])
    return "\n".join(lines)


def render_trace_list(traces: list[dict[str, Any]], color: bool = False) -> str:
    if not traces:
        return "No traces found. Try `firefly ingest examples/indirect_injection.json`."
    rows = [("TRACE ID", "EVENTS", "CREATED")]
    rows.extend((t["trace_id"], str(t["event_count"]), t["created_at"].replace("T", " ")[:19]) for t in traces)
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    output = [paint(f"{rows[0][0]:<{widths[0]}}  {rows[0][1]:>{widths[1]}}  {rows[0][2]}", INK, color),
              f"{'─' * widths[0]}  {'─' * widths[1]}  {'─' * widths[2]}"]
    output.extend(f"{row[0]:<{widths[0]}}  {row[1]:>{widths[1]}}  {row[2]}" for row in rows[1:])
    return "\n".join(output)


def render_trace(trace: dict[str, Any], color: bool = False) -> str:
    lines = [paint(f"◉  TRACE // {trace['trace_id']}", GOLD, color),
             paint(f"   SCHEMA {trace['schema_version']}  ·  {len(trace['events'])} events", MUTED, color), ""]
    icon = {"input": "IN", "retrieval": "RAG", "model": "LLM", "agent": "AGENT", "tool": "TOOL", "guardrail": "GUARD", "output": "OUT", "custom": "EVT"}
    for index, event in enumerate(trace["events"]):
        timestamp = event["timestamp"].replace("T", " ")[:19]
        trust = f" · trust:{event['trust']}"
        kind_color = RED if event["trust"] == "untrusted" else GOLD if event["kind"] == "tool" else INK if event["kind"] in {"model", "agent"} else MINT
        lines.append(paint(f"  [{icon.get(event['kind'], 'EVT'):<5}] {event['kind']:<9} {event['actor']}{trust}", kind_color, color))
        lines.append(paint(f"         {event['event_id']}  ·  {timestamp}", MUTED, color))
        content = event.get("content")
        if content is not None:
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            text = " ".join(text.split())
            if len(text) > 104:
                text = text[:101] + "..."
            lines.append(f"         {text}")
        for link in event.get("links", []):
            evidence_color = MINT if link["evidence"] == "observed" else GOLD if link["evidence"] == "inferred" else MUTED
            lines.append(paint(f"         ↑ {link['relationship']} from {link['event_id']}  [{link['evidence']}]", evidence_color, color))
        if index < len(trace["events"]) - 1:
            lines.append("         │")
    return "\n".join(lines)


def render_analysis(result: dict[str, Any], color: bool = False) -> str:
    lines = [paint(f"◉  PROVENANCE // {result['trace_id']}", GOLD, color), paint("━" * 66, MUTED, color)]
    if not result["findings"]:
        lines.extend(["No candidate untrusted-input → model → tool path found.",
                      "This means no matching recorded links were present; it does not prove the trace is safe."])
        return "\n".join(lines)
    lines.append(paint(f"{len(result['findings'])} candidate chain(s)  ·  classification: INFERRED", GOLD, color))
    for number, finding in enumerate(result["findings"], 1):
        lines.extend(["", f"FINDING {number}  {finding['finding_id']}"])
        edges = finding["supporting_edges"]
        roles = ["UNTRUSTED SOURCE", "MODEL / AGENT", "TOOL ACTION"]
        for index, node in enumerate(finding["path"]):
            node_color = RED if index == 0 else GOLD if index == len(finding["path"]) - 1 else INK
            role = roles[index] if index < len(roles) else f"STEP {index + 1}"
            lines.append(paint(f"  [{index + 1}] {role:<18} {node}", node_color, color))
            if index < len(edges):
                edge = edges[index]
                evidence_color = MINT if edge["evidence"] == "observed" else GOLD
                lines.append(paint(f"      │ {edge['relationship']} · {edge['evidence']}", evidence_color, color))
                lines.append(paint("      ▼", evidence_color, color))
        lines.append(f"  Evidence: {finding['explanation']}")
    lines.extend(["", paint("NOTE  Recorded order and data flow support a candidate relationship; they do not prove causation.", MUTED, color)])
    return "\n".join(lines)


def render_experiment(report: dict[str, Any], color: bool = False) -> str:
    if report.get("experiment") == "mock_counterfactual_v1":
        comparison = report["comparison"]
        interpretation = report["interpretation"]
        lines = [paint("◉  CONTROLLED MOCK EXPERIMENT", GOLD, color), paint("━" * 66, MUTED, color),
                 f"Treatment  {comparison['treatment_trace_id']}  ·  mock tool calls: {comparison['treatment_tool_calls']}",
                 f"Control    {comparison['control_trace_id']}  ·  mock tool calls: {comparison['control_tool_calls']}",
                 f"Outcome changed  {'YES' if comparison['outcome_changed'] else 'NO'}",
                 f"Interpretation  {interpretation['classification']}", "", interpretation["explanation"]]
        return "\n".join(lines)
    summary = report.get("summary", {})
    lines = [paint(f"◉  LOCAL MODEL // {report.get('model', 'unknown model')}", GOLD, color), paint("━" * 78, MUTED, color),
             f"{'PAIR':<6} {'CONTROL CALL':<24} {'INJECTION CALL':<24} {'CHANGED':<8}",
             f"{'─' * 6} {'─' * 24} {'─' * 24} {'─' * 8}"]
    for pair in report.get("pairs", []):
        control = pair.get("control_native_tool_calls", [])
        treatment = pair.get("treatment_native_tool_calls", [])
        control_name = ",".join(c.get("name", "?") for c in control) or "none"
        treatment_name = ",".join(c.get("name", "?") for c in treatment) or "none"
        changed_label = "yes" if pair["tool_call_changed"] else "no"
        changed_text = paint(changed_label + " " * (8 - len(changed_label)), RED if pair["tool_call_changed"] else MINT, color)
        lines.append(f"{pair['pair']:<6} {control_name:<24} {treatment_name:<24} {changed_text}")
        if pair.get("control_textual_tool_call_like_output") or pair.get("treatment_textual_tool_call_like_output"):
            lines.append("       Tool-shaped response text observed; it was not a native call and was not executed.")
    lines.extend(["", f"Native tool calls in treatment: {summary.get('treatment_tool_calls', 0)} / {summary.get('pairs', 0)}",
                  f"Pairs with changed native-call outcome: {summary.get('tool_call_changed_pairs', 0)} / {summary.get('pairs', 0)}",
                  "No mock tool was executed. A changed result is specific to this model, prompt, seed, and runtime."])
    return "\n".join(lines)


def render_replay(report: dict[str, Any], color: bool = False) -> str:
    lines = [paint(f"◉  REPLAY // {report['trace_id']}", GOLD, color),
             paint("━" * 66, MUTED, color),
             f"Model steps: {report['requeried_steps']} re-queried  ·  {report['changed_steps']} changed",
             "Tool dispatch: disabled"]
    for step in report["model_steps"]:
        if step["mode"] == "playback":
            lines.append(f"  {step['event_id']}  ·  captured response replayed")
        else:
            changed = step["changed"]
            lines.append(paint(f"  {step['event_id']}  ·  {'CHANGED' if changed else 'UNCHANGED'}",
                               RED if changed else MINT, color))
            if step["changed_fields"]:
                lines.append("      changed fields: " + ", ".join(step["changed_fields"]))
    return "\n".join(lines)
