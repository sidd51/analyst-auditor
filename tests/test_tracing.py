import json

import pytest

from analyst_auditor.tracing import JsonlSink, MemorySink, TraceRecord, Tracer


def test_spans_nest_under_their_parent():
    sink = MemorySink()
    tracer = Tracer([sink])
    with tracer.trace("research", question_id="dev-01"):
        with tracer.span("collect") as collect_id:
            with tracer.span("fetch") as fetch_id:
                tracer.generation("analyst", model="m", input_tokens=10,
                                  output_tokens=2, cost_usd=0.001, latency_ms=5.0)
        tracer.score("complete", True)

    kinds = [r.kind for r in sink.records]
    assert kinds == ["trace_start", "span_start", "span_start", "generation",
                     "span_end", "span_end", "score", "trace_end"]
    by_name = {(r.kind, r.name): r for r in sink.records}
    assert by_name[("span_start", "collect")].parent_id is None
    assert by_name[("span_start", "fetch")].parent_id == collect_id
    assert by_name[("generation", "analyst")].parent_id == fetch_id
    assert {r.trace_id for r in sink.records} == {tracer.trace_id}


def test_failed_stage_is_recorded_and_still_raises():
    sink = MemorySink()
    tracer = Tracer([sink])
    with pytest.raises(ValueError):
        with tracer.trace("research"):
            with tracer.span("auditor"):
                raise ValueError("bad page")
    span_end = next(r for r in sink.records if r.kind == "span_end")
    trace_end = sink.records[-1]
    assert span_end.status == "error" and "bad page" in span_end.attributes["error"]
    assert trace_end.kind == "trace_end" and trace_end.status == "error"


def test_broken_sink_never_breaks_the_run():
    class Exploding:
        def emit(self, record):
            raise ConnectionError("langfuse is down")

        def flush(self):
            raise ConnectionError("langfuse is down")

    good = MemorySink()
    tracer = Tracer([Exploding(), good])
    with tracer.trace("research"):
        with tracer.span("specify"):
            pass
    assert [r.kind for r in good.records] == ["trace_start", "span_start", "span_end", "trace_end"]


def test_spans_need_an_open_trace():
    with pytest.raises(RuntimeError, match="trace"):
        with Tracer().span("specify"):
            pass


def test_jsonl_sink_writes_one_parseable_record_per_line(tmp_path):
    path = tmp_path / "run.jsonl"
    tracer = Tracer([JsonlSink(path)])
    with tracer.trace("research"):
        tracer.score("supported_count", 2)
    lines = path.read_text().splitlines()
    assert len(lines) == 3
    records = [TraceRecord.model_validate(json.loads(line)) for line in lines]
    assert records[1].attributes["value"] == 2
