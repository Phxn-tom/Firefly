"""SQLite-backed, local-only trace storage."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

from .errors import StorageError, TraceValidationError
from .schema import normalize_trace

DDL = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS traces (
    trace_id TEXT PRIMARY KEY,
    schema_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL REFERENCES traces(trace_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    actor TEXT NOT NULL,
    trust TEXT NOT NULL,
    content_json TEXT,
    metadata_json TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    UNIQUE(trace_id, ordinal)
);
CREATE INDEX IF NOT EXISTS idx_events_trace_time ON events(trace_id, timestamp, ordinal);
CREATE TABLE IF NOT EXISTS edges (
    trace_id TEXT NOT NULL REFERENCES traces(trace_id) ON DELETE CASCADE,
    source_event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    target_event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    relationship TEXT NOT NULL,
    evidence TEXT NOT NULL CHECK(evidence IN ('observed','inferred','unknown')),
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(trace_id, source_event_id, target_event_id, relationship)
);
CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(trace_id, target_event_id);
"""


class TraceStore:
    """Connection wrapper. Database writes use transactions and foreign keys."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        try:
            self.connection = sqlite3.connect(self.path)
            self.connection.row_factory = sqlite3.Row
            self.connection.execute("PRAGMA foreign_keys = ON")
            self.connection.executescript(DDL)
            self.connection.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"Could not initialize database: {exc}") from exc


    def ingest(self, raw: dict[str, Any]) -> dict[str, Any]:
        trace = normalize_trace(raw)
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT INTO traces VALUES (?, ?, ?, ?)",
                    (trace["trace_id"], trace["schema_version"], trace["created_at"], json.dumps(trace["metadata"], ensure_ascii=False)),
                )
                for ordinal, event in enumerate(trace["events"]):
                    self.connection.execute(
                        "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (event["event_id"], trace["trace_id"], event["kind"], event["timestamp"], event["actor"], event["trust"],
                         json.dumps(event["content"], ensure_ascii=False) if event["content"] is not None else None,
                         json.dumps(event["metadata"], ensure_ascii=False), ordinal),
                    )
                for event in trace["events"]:
                    for link in event["links"]:
                        # The event containing a link is the target; links name the source.
                        self.connection.execute(
                            "INSERT INTO edges VALUES (?, ?, ?, ?, ?, ?)",
                            (trace["trace_id"], link["event_id"], event["event_id"], link["relationship"], link["evidence"], link["note"]),
                        )
        except sqlite3.IntegrityError as exc:
            if "traces.trace_id" in str(exc):
                raise TraceValidationError(f"Trace {trace['trace_id']!r} already exists; trace IDs are immutable") from exc
            raise TraceValidationError(f"Trace contains a conflicting event or relationship: {exc}") from exc
        except sqlite3.Error as exc:
            raise StorageError(f"Could not store trace: {exc}") from exc
        return {"trace_id": trace["trace_id"], "event_count": len(trace["events"]), "edge_count": sum(len(e["links"]) for e in trace["events"])}

    def list_traces(self) -> list[dict[str, Any]]:
        rows = self.connection.execute("""
            SELECT t.trace_id, t.created_at, COUNT(e.event_id) AS event_count
            FROM traces t LEFT JOIN events e ON e.trace_id=t.trace_id
            GROUP BY t.trace_id ORDER BY t.created_at, t.trace_id
        """).fetchall()
        return [dict(row) for row in rows]

    def get_trace(self, trace_id: str) -> dict[str, Any] | None:
        trace = self.connection.execute("SELECT * FROM traces WHERE trace_id=?", (trace_id,)).fetchone()
        if trace is None:
            return None
        events = self.connection.execute("SELECT * FROM events WHERE trace_id=? ORDER BY ordinal", (trace_id,)).fetchall()
        edges = self.connection.execute("SELECT * FROM edges WHERE trace_id=? ORDER BY source_event_id, target_event_id", (trace_id,)).fetchall()
        edge_map: dict[str, list[dict[str, Any]]] = {}
        for edge in edges:
            edge_map.setdefault(edge["target_event_id"], []).append({
                "event_id": edge["source_event_id"], "relationship": edge["relationship"],
                "evidence": edge["evidence"], "note": edge["note"],
            })
        return {
            "schema_version": trace["schema_version"], "trace_id": trace["trace_id"], "created_at": trace["created_at"],
            "metadata": json.loads(trace["metadata_json"]),
            "events": [{"event_id": e["event_id"], "kind": e["kind"], "timestamp": e["timestamp"], "actor": e["actor"],
                        "trust": e["trust"], "content": json.loads(e["content_json"]) if e["content_json"] else None,
                        "metadata": json.loads(e["metadata_json"]), "links": edge_map.get(e["event_id"], [])} for e in events],
        }

    def delete_trace(self, trace_id: str) -> bool:
        """Delete a trace and its events/edges in one SQLite transaction."""
        try:
            with self.connection:
                cursor = self.connection.execute("DELETE FROM traces WHERE trace_id=?", (trace_id,))
            return cursor.rowcount > 0
        except sqlite3.Error as exc:
            raise StorageError(f"Could not delete trace: {exc}") from exc

    def delete_traces(self, trace_ids: list[str]) -> int:
        """Atomically delete a set only when every requested trace still exists."""
        if not trace_ids or len(trace_ids) > 500 or len(set(trace_ids)) != len(trace_ids):
            return 0
        placeholders = ",".join("?" for _ in trace_ids)
        try:
            with self.connection:
                existing = self.connection.execute(
                    f"SELECT COUNT(*) FROM traces WHERE trace_id IN ({placeholders})", trace_ids
                ).fetchone()[0]
                if existing != len(trace_ids):
                    return 0
                cursor = self.connection.execute(
                    f"DELETE FROM traces WHERE trace_id IN ({placeholders})", trace_ids
                )
            return cursor.rowcount
        except sqlite3.Error as exc:
            raise StorageError(f"Could not delete selected traces: {exc}") from exc

    def close(self) -> None:
        self.connection.close()
