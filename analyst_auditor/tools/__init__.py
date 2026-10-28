"""Web tools. Only Python calls these; the LLM roles have no tools (D10)."""

from __future__ import annotations

from dataclasses import dataclass

from analyst_auditor.config import Settings, ToolMode
from analyst_auditor.tools.allowlist import UrlPolicy
from analyst_auditor.tools.fetch import Fetcher
from analyst_auditor.tools.http import LiveGetter, PageGetter
from analyst_auditor.tools.retrieve import KeywordRetriever, Retriever
from analyst_auditor.tools.search import Searcher, WebSearch
from analyst_auditor.tools.source_store import (
    RecordingGetter,
    RecordingSearch,
    ReplayGetter,
    ReplayMiss,
    ReplaySearch,
    SnapshotStore,
)
from analyst_auditor.tracing import Tracer


@dataclass(frozen=True)
class Tools:
    mode: ToolMode
    search: Searcher
    fetcher: Fetcher
    retriever: Retriever


def build_tools(
    settings: Settings,
    tracer: Tracer,
    *,
    question_id: str | None = None,
    live_search: Searcher | None = None,
    live_getter: PageGetter | None = None,
) -> Tools:
    """The one place that decides where pages come from. Stages get a Tools
    object and never know which mode they run in."""
    mode = settings.tool_mode
    policy = UrlPolicy(allow_private_hosts=settings.fetch.allow_private_hosts)

    def live() -> tuple[Searcher, PageGetter]:
        return (live_search or WebSearch(settings),
                live_getter or LiveGetter(settings.fetch, policy))

    if mode == "live":
        search, getter = live()
    else:
        if question_id is None:
            raise ValueError(f"{mode} mode needs a question_id to name the snapshot")
        store = SnapshotStore(settings.snapshot_dir, question_id)
        if mode == "record":
            live_s, live_g = live()
            search, getter = RecordingSearch(live_s, store), RecordingGetter(live_g, store)
        else:
            search, getter = ReplaySearch(store), ReplayGetter(store)

    return Tools(
        mode=mode, search=search,
        fetcher=Fetcher(getter, policy, settings.fetch, tracer),
        retriever=KeywordRetriever(settings.retrieval),
    )


__all__ = ["ReplayMiss", "SnapshotStore", "Tools", "UrlPolicy", "build_tools"]
