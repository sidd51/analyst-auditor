"""Live web search: Tavily first, DDGS once as the no-key fallback."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, Protocol

from pydantic import ValidationError

from analyst_auditor.config import Settings
from analyst_auditor.contracts import SearchHit, SearchResponse
from analyst_auditor.tools.urls import url_key

Provider = Literal["tavily", "ddgs"]


class Searcher(Protocol):
    def search(self, query: str, *, max_results: int) -> SearchResponse: ...


class WebSearch:
    """Every provider failure is recorded in SearchResponse.errors, not raised,
    so one dead provider never ends a run."""

    def __init__(
        self,
        settings: Settings,
        *,
        tavily_client: Any | None = None,
        ddgs_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.timeout = settings.fetch.timeout_seconds
        if tavily_client is None and settings.tavily_api_key is not None:
            from tavily import TavilyClient

            tavily_client = TavilyClient(api_key=settings.tavily_api_key.get_secret_value())
        self.tavily = tavily_client
        if ddgs_factory is None:
            from ddgs import DDGS

            ddgs_factory = DDGS
        self.ddgs_factory = ddgs_factory

    def search(self, query: str, *, max_results: int) -> SearchResponse:
        query = query.strip()
        if not query:
            raise ValueError("search query cannot be empty")
        errors: list[str] = []
        hits = self._tavily(query, max_results, errors)
        if hits:
            return SearchResponse(query=query, hits=hits, providers_attempted=["tavily"], errors=errors)
        hits = self._ddgs(query, max_results, errors)
        return SearchResponse(
            query=query, hits=hits, providers_attempted=["tavily", "ddgs"],
            errors=errors, fallback_used=True,
        )

    def _tavily(self, query: str, limit: int, errors: list[str]) -> list[SearchHit]:
        if self.tavily is None:
            errors.append("tavily skipped: TAVILY_API_KEY is missing")
            return []
        try:
            response = self.tavily.search(
                query=query, search_depth="basic", max_results=limit,
                include_answer=False, include_raw_content=False, timeout=self.timeout,
            )
        except Exception as exc:
            errors.append(f"tavily failed: {type(exc).__name__}: {exc}")
            return []
        hits = _normalize(response.get("results") or [], query, "tavily", "url", "content")
        if not hits:
            errors.append("tavily returned no usable results")
        return hits

    def _ddgs(self, query: str, limit: int, errors: list[str]) -> list[SearchHit]:
        try:
            with self.ddgs_factory(timeout=self.timeout) as ddgs:
                rows = ddgs.text(query, max_results=limit, backend="duckduckgo")
        except Exception as exc:
            errors.append(f"ddgs failed: {type(exc).__name__}: {exc}")
            return []
        hits = _normalize(rows or [], query, "ddgs", "href", "body")
        if not hits:
            errors.append("ddgs returned no usable results")
        return hits


def _normalize(
    rows: list[dict[str, Any]], query: str, provider: Provider, url_field: str, snippet_field: str
) -> list[SearchHit]:
    """Map provider keys to SearchHit; drop invalid and duplicate URLs."""
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for row in rows:
        url = str(row.get(url_field) or "").strip()
        key = url_key(url)
        if not key or key in seen:
            continue
        try:
            hits.append(SearchHit(
                title=str(row.get("title") or "").strip(), url=url,
                snippet=str(row.get(snippet_field) or "").strip(),
                provider=provider, query=query,
            ))
        except ValidationError:
            continue
        seen.add(key)
    return hits
