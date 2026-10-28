"""Pick question-relevant passages from fetched pages within a token budget.

KeywordRetriever is v1's scorer, ported unchanged so P5b can measure BM25
and hybrid retrieval against it (D15). The splitter is new: it records
character offsets, so every passage, and later every quote span, points
back into the exact Source.text.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Protocol

from analyst_auditor.config import RetrievalSettings
from analyst_auditor.contracts import Passage, Retrieval, Source

WORD = re.compile(r"[a-z0-9]+")
PDF_PAGE = re.compile(r"(?m)^\[PDF page (\d+)\]$")
SEPARATORS = ("\n\n", "\n", ". ", " ")
PASSAGE_OVERHEAD_TOKENS = 30  # id, URL and separators around each passage

# Question words that would otherwise make every passage look relevant.
STOP_WORDS = frozenset(
    "about after all and are before between cite current each every find for from give has "
    "have how into most not only question report source state than that the their this "
    "through using was what when where which who with".split()
)


class Retriever(Protocol):
    name: str

    def retrieve(
        self, sources: list[Source], *, question: str, requirements: list[str], token_budget: int
    ) -> Retrieval: ...


def split_spans(text: str, start: int, end: int, size: int, overlap: int) -> list[tuple[int, int]]:
    """Chunk text[start:end] into (start, end) offsets of at most `size` chars.

    Prefer to cut at a paragraph, then a line, a sentence, a word. Chunks
    overlap by about `overlap` chars, so a fact split across a boundary
    still appears whole in one chunk.
    """
    spans: list[tuple[int, int]] = []
    pos = start
    while pos < end:
        while pos < end and text[pos].isspace():
            pos += 1
        if pos >= end:
            break
        cut = min(pos + size, end)
        if cut < end:
            window = text[pos:cut]
            for sep in SEPARATORS:
                at = window.rfind(sep)
                if at > size // 2:  # never cut so early that the chunk is tiny
                    cut = pos + at + len(sep)
                    break
        stop = cut
        while stop > pos and text[stop - 1].isspace():
            stop -= 1
        spans.append((pos, stop))
        if cut >= end:
            break
        # Step back for the overlap, then forward to a word start.
        nxt = max(cut - overlap, pos + 1)
        space = re.compile(r"\s").search(text, nxt, cut)
        pos = space.end() if space else cut
    return spans


def estimate_tokens(text: str) -> int:
    """Conservative and offline: OpenRouter models use different tokenizers,
    so take the larger of a character-based and a word-based estimate."""
    return max(1, math.ceil(len(text) / 4), math.ceil(len(text.split()) * 1.5))


class KeywordRetriever:
    name = "keyword"

    def __init__(self, settings: RetrievalSettings) -> None:
        self.settings = settings

    def retrieve(
        self, sources: list[Source], *, question: str, requirements: list[str], token_budget: int
    ) -> Retrieval:
        terms = _terms(question, requirements)
        usable = [s for s in sources if s.ok and s.text.strip()]
        candidates = list(self._candidates(usable, terms))
        selected = self._select([p for p in candidates if p.score > 0], token_budget)
        return Retrieval(
            retriever=self.name,
            passages=selected,
            passages_considered=len(candidates),
            estimated_tokens=sum(p.estimated_tokens for p in selected),
            token_budget=token_budget,
        )

    def _chunks(self, sources: list[Source]):
        """(source, start, end, pdf_page) for every chunk, in a stable order."""
        size, overlap = self.settings.chunk_size, self.settings.chunk_overlap
        for source in sources:
            markers = list(PDF_PAGE.finditer(source.text)) if source.doc_type == "pdf" else []
            if not markers:
                for start, end in split_spans(source.text, 0, len(source.text), size, overlap):
                    yield source, start, end, None
                continue
            # Split each PDF page on its own, so no chunk spans two pages.
            for i, marker in enumerate(markers):
                body_end = markers[i + 1].start() if i + 1 < len(markers) else len(source.text)
                for start, end in split_spans(source.text, marker.end(), body_end, size, overlap):
                    yield source, start, end, int(marker.group(1))

    def _candidates(self, sources: list[Source], terms: list[str]):
        for n, (source, start, end, pdf_page) in enumerate(self._chunks(sources), start=1):
            text = source.text[start:end]
            yield Passage(
                passage_id=f"P{n:04d}", source_id=source.source_id, url=source.final_url,
                text=text, char_start=start, char_end=end, pdf_page=pdf_page,
                score=_score(text, source.title, terms),
                estimated_tokens=estimate_tokens(text) + PASSAGE_OVERHEAD_TOKENS,
            )

    def _select(self, candidates: list[Passage], budget: int) -> list[Passage]:
        """Best passage from each source first (diversity), then the rest by
        score, with a per-source cap and the token budget."""
        ranked = sorted(candidates, key=lambda p: (-p.score, p.estimated_tokens, p.passage_id))
        best: dict[str, Passage] = {}
        for p in ranked:
            best.setdefault(p.source_id, p)
        first = sorted(best.values(), key=lambda p: (-p.score, p.passage_id))
        first_ids = {p.passage_id for p in first}
        order = [*first, *(p for p in ranked if p.passage_id not in first_ids)]

        selected: list[Passage] = []
        per_source: defaultdict[str, int] = defaultdict(int)
        used = 0
        for p in order:
            if len(selected) >= self.settings.max_selected_passages:
                break
            if per_source[p.source_id] >= self.settings.max_passages_per_source:
                continue
            if used + p.estimated_tokens > budget:
                continue
            selected.append(p)
            per_source[p.source_id] += 1
            used += p.estimated_tokens
        return sorted(selected, key=lambda p: (-p.score, p.passage_id))


def _terms(question: str, requirements: list[str]) -> list[str]:
    words = WORD.findall(" ".join([question, *requirements]).lower())
    return sorted({w for w in words if (len(w) >= 3 or w.isdigit()) and w not in STOP_WORDS})


def _score(text: str, title: str, terms: list[str]) -> float:
    """+2 per matched term, up to +1.05 for repeats, +1 for a number, +0.75 if in the title.
    No IDF, so a name on every chunk counts like a rare word. That's the weakness D15 fixes."""
    text, title = text.lower(), title.lower()
    score = 0.0
    for term in terms:
        pattern = rf"\b{re.escape(term)}\b"
        count = len(re.findall(pattern, text))
        if not count:
            continue
        score += 2.0 + min(count - 1, 3) * 0.35
        if term.isdigit():
            score += 1.0
        if re.search(pattern, title):
            score += 0.75
    return round(score, 3)
