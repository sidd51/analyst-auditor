"""Sink-agnostic tracing (ADR-004): trace -> spans -> generations, plus scores.

Stages call the Tracer. The Tracer turns each call into a TraceRecord and
hands it to every sink (JSONL now, Langfuse in P9). Observability must never
break a run, so a sink that raises is reported once and disabled.
"""

from __future__ import annotations

import contextvars
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

RecordKind = Literal[
    "trace_start", "trace_end", "span_start", "span_end", "generation", "score", "event"
]


class TraceRecord(BaseModel):
    kind: RecordKind
    trace_id: str
    span_id: str | None = None
    parent_id: str | None = None
    name: str
    at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    status: Literal["ok", "error"] | None = None
    duration_ms: float | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class Sink(Protocol):
    def emit(self, record: TraceRecord) -> None: ...

    def flush(self) -> None: ...


def _new_id() -> str:
    return uuid4().hex[:16]


class Tracer:
    def __init__(self, sinks: list[Sink] | None = None) -> None:
        self._sinks: list[Sink] = list(sinks or [])
        self.trace_id: str | None = None
        # The innermost open span. A ContextVar (not a plain attribute) keeps
        # nesting correct for asyncio tasks or threads that copy the context.
        self._current: contextvars.ContextVar[str | None] = contextvars.ContextVar(
            f"span_{id(self)}", default=None
        )

    def _emit(self, record: TraceRecord) -> None:
        for sink in list(self._sinks):
            try:
                sink.emit(record)
            except Exception:
                log.warning("trace sink %r failed; disabling it", sink, exc_info=True)
                self._sinks.remove(sink)

    @contextmanager
    def trace(self, name: str, **attributes: Any) -> Iterator[str]:
        """The root of one run, e.g. one research() call."""
        if self.trace_id is not None:
            raise RuntimeError("a Tracer handles one trace; create a new Tracer per run")
        self.trace_id = _new_id()
        try:
            yield from self._timed("trace", name, attributes, span_id=None)
        finally:
            for sink in self._sinks:
                try:
                    sink.flush()
                except Exception:
                    log.warning("trace sink %r failed to flush", sink, exc_info=True)

    @contextmanager
    def span(self, name: str, **attributes: Any) -> Iterator[str]:
        """One pipeline stage, nested under the current span if there is one."""
        self._require_trace()
        yield from self._timed("span", name, attributes, span_id=_new_id())

    def _timed(
        self, prefix: Literal["trace", "span"], name: str,
        attributes: dict[str, Any], *, span_id: str | None,
    ) -> Iterator[str]:
        parent = self._current.get()
        token = self._current.set(span_id) if span_id else None
        self._emit(TraceRecord(
            kind=f"{prefix}_start", trace_id=self.trace_id, span_id=span_id,
            parent_id=parent, name=name, attributes=attributes,
        ))
        start = time.perf_counter()
        status: Literal["ok", "error"] = "ok"
        error: dict[str, Any] = {}
        try:
            yield span_id or self.trace_id
        except BaseException as exc:
            status, error = "error", {"error": f"{type(exc).__name__}: {exc}"}
            raise
        finally:
            if token is not None:
                self._current.reset(token)
            self._emit(TraceRecord(
                kind=f"{prefix}_end", trace_id=self.trace_id, span_id=span_id,
                parent_id=parent, name=name, status=status,
                duration_ms=(time.perf_counter() - start) * 1000, attributes=error,
            ))

    def generation(
        self, name: str, *, model: str, input_tokens: int, output_tokens: int,
        cost_usd: float, latency_ms: float, **attributes: Any,
    ) -> None:
        """One LLM call. Cost and tokens per stage come from these records."""
        self._require_trace()
        self._emit(TraceRecord(
            kind="generation", trace_id=self.trace_id, span_id=_new_id(),
            parent_id=self._current.get(), name=name, duration_ms=latency_ms,
            attributes={
                "model": model, "input_tokens": input_tokens,
                "output_tokens": output_tokens, "cost_usd": cost_usd, **attributes,
            },
        ))

    def event(self, name: str, **attributes: Any) -> None:
        """A point-in-time fact inside the current span, e.g. a skipped URL."""
        self._require_trace()
        self._emit(TraceRecord(
            kind="event", trace_id=self.trace_id, span_id=_new_id(),
            parent_id=self._current.get(), name=name, attributes=attributes,
        ))

    def score(self, name: str, value: float | bool | str, *, comment: str = "") -> None:
        """A run-level metric, e.g. supported_count or complete."""
        self._require_trace()
        self._emit(TraceRecord(
            kind="score", trace_id=self.trace_id, name=name,
            attributes={"value": value, "comment": comment},
        ))

    def _require_trace(self) -> None:
        if self.trace_id is None:
            raise RuntimeError("open a trace() before spans, generations or scores")
