"""PLAN, SEARCH, FETCH, RETRIEVE: from queries to bounded passages."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from analyst_auditor.contracts.common import Contract, FieldKey, LLMOutput, NonEmpty, WebUrl


class PlannedQuery(LLMOutput):
    query: NonEmpty
    targets: list[FieldKey] = Field(min_length=1)
    reason: NonEmpty


class PlanDraft(LLMOutput):
    """Raw planner output. Python caps it at budgets.max_planner_queries."""

    queries: list[PlannedQuery] = Field(min_length=1)


class SearchHit(Contract):
    title: str
    url: WebUrl
    snippet: str
    provider: Literal["tavily", "ddgs"]
    query: str


class SearchResponse(Contract):
    """Hits plus enough status to explain a provider failure."""

    query: str
    hits: list[SearchHit] = Field(default_factory=list)
    providers_attempted: list[Literal["tavily", "ddgs"]] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    fallback_used: bool = False
    # Set in replay mode. exact: this query was recorded. question_corpus:
    # it wasn't, so these are all hits recorded for the question (ADR-009).
    replay: Literal["exact", "question_corpus"] | None = None


class Source(Contract):
    """One fetched document. source_id is stable across record and replay."""

    source_id: str
    url: WebUrl
    final_url: str
    kind: Literal["web", "private"] = "web"
    doc_type: Literal["html", "pdf", "unknown"]
    ok: bool
    title: str = ""
    published_date: str | None = None
    text: str = ""
    content_hash: str = ""
    fetched_at: datetime
    status_code: int | None = None
    error: str = ""


class SkippedUrl(Contract):
    url: str
    reason: str


class FetchResult(Contract):
    """Sources in the order requested, plus every URL not fetched and why."""

    sources: list[Source] = Field(default_factory=list)
    skipped: list[SkippedUrl] = Field(default_factory=list)


class Passage(Contract):
    """A slice of one source's text. The offsets let quote spans and the UI
    point back into the exact page text."""

    passage_id: str
    source_id: str
    url: str
    text: str
    char_start: int = Field(ge=0)
    char_end: int
    pdf_page: int | None = None
    score: float = 0.0
    estimated_tokens: int = Field(ge=0)

    @model_validator(mode="after")
    def check_offsets(self) -> Passage:
        if self.char_end - self.char_start != len(self.text):
            raise ValueError("char_end - char_start must equal len(text)")
        return self


class Retrieval(Contract):
    """The evidence packet the Analyst receives, within a token budget."""

    retriever: str
    passages: list[Passage] = Field(default_factory=list)
    passages_considered: int = 0
    estimated_tokens: int = 0
    token_budget: int
