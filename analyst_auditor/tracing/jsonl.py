"""Offline sink: one JSON object per line, readable in any editor."""

from __future__ import annotations

from pathlib import Path

from analyst_auditor.tracing.tracer import TraceRecord


class JsonlSink:
    """Opens the file for each record, so a crash keeps every line written before it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, record: TraceRecord) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(record.model_dump_json() + "\n")

    def flush(self) -> None:
        pass


class MemorySink:
    """Keeps records in a list. For tests and for building scores in-process."""

    def __init__(self) -> None:
        self.records: list[TraceRecord] = []

    def emit(self, record: TraceRecord) -> None:
        self.records.append(record)

    def flush(self) -> None:
        pass
