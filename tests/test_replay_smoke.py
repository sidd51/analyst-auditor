"""P3 exit check: a recorded question replays offline, identically.

evals/snapshots/questions/smoke-who.json was recorded with:
    analyst-auditor collect --mode record --question-id smoke-who --question "..." \
        --query "World Health Organization Director-General" \
        --query "WHO Director-General took office date"
"""

import socket

import pytest

from analyst_auditor.config import ROOT, Settings
from analyst_auditor.tools import build_tools
from analyst_auditor.tracing import MemorySink, Tracer

QUESTION = ("Who is the current Director-General of the World Health Organization, "
            "and when did they take office?")


@pytest.fixture
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("replay touched the network")
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)


def collect(queries: list[str]):
    settings = Settings(_env_file=None, tool_mode="replay", snapshot_dir=ROOT / "evals" / "snapshots")
    tracer = Tracer([MemorySink()])
    with tracer.trace("smoke"):
        tools = build_tools(settings, tracer, question_id="smoke-who")
        responses = [tools.search.search(q, max_results=5) for q in queries]
        urls = list(dict.fromkeys(h.url for r in responses for h in r.hits))
        fetched = tools.fetcher.fetch_many(urls, limit=settings.budgets.initial_pages)
        retrieval = tools.retriever.retrieve(
            fetched.sources, question=QUESTION, requirements=[],
            token_budget=settings.budgets.evidence_token_budget)
    return responses, fetched, retrieval


def test_recorded_question_replays_offline(no_network):
    responses, fetched, retrieval = collect(
        ["World Health Organization Director-General", "WHO Director-General took office date"])
    assert [r.replay for r in responses] == ["exact", "exact"]
    assert len(fetched.sources) == 5 and all(s.ok for s in fetched.sources)
    assert any("Tedros" in p.text for p in retrieval.passages)


def test_replay_is_deterministic(no_network):
    first = collect(["World Health Organization Director-General"])[2]
    second = collect(["World Health Organization Director-General"])[2]
    assert first == second


def test_reworded_query_is_served_from_the_question_corpus(no_network):
    [response], fetched, _ = collect(["who runs the WHO these days"])
    assert response.replay == "question_corpus" and len(response.hits) >= 5
    assert all(s.ok for s in fetched.sources)  # every corpus page was recorded
