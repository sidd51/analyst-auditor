from datetime import datetime, timezone

import pytest

from analyst_auditor.config import RetrievalSettings
from analyst_auditor.contracts import Source
from analyst_auditor.tools.retrieve import KeywordRetriever, split_spans


def source(url: str, text: str, doc_type="html", title="") -> Source:
    return Source(source_id=f"S{abs(hash(url)) % 10**10:010d}", url=url, final_url=url,
                  doc_type=doc_type, ok=True, title=title, text=text,
                  fetched_at=datetime(2026, 10, 28, tzinfo=timezone.utc))


def retrieve(sources, question, budget=8_000, **settings):
    return KeywordRetriever(RetrievalSettings(**settings)).retrieve(
        sources, question=question, requirements=[], token_budget=budget)


PROSE = " ".join(f"Sentence number {i} talks about filler material here." for i in range(400))


@pytest.mark.parametrize("size,overlap", [(200, 0), (300, 50), (1200, 200)])
def test_spans_respect_size_cover_text_and_never_split_words(size, overlap):
    spans = split_spans(PROSE, 0, len(PROSE), size, overlap)
    assert all(0 < end - start <= size for start, end in spans)
    assert spans[0][0] == 0 and spans[-1][1] == len(PROSE)
    for (s1, e1), (s2, _) in zip(spans, spans[1:]):
        assert s2 <= e1 + 1  # no gaps between chunks
        assert s2 == 0 or PROSE[s2 - 1].isspace()  # chunks start at a word


def test_spans_prefer_paragraph_breaks():
    text = "a" * 150 + "\n\n" + "b" * 150
    assert split_spans(text, 0, len(text), 200, 0) == [(0, 150), (152, 302)]


def test_passage_text_is_exactly_the_source_slice():
    s = source("https://a.org", PROSE)
    for p in retrieve([s], "sentence filler material").passages:
        assert s.text[p.char_start:p.char_end] == p.text


def test_relevant_text_near_the_end_of_a_long_page_is_found():
    text = PROSE + "\n\nThe board appointed Dana Okafor as chief executive on 3 February 2026."
    result = retrieve([source("https://a.org", text)], "Who is the chief executive appointed in 2026?")
    assert "Dana Okafor" in result.passages[0].text


def test_pdf_passages_carry_their_page_number_and_offsets():
    text = "[PDF page 1]\nIntro text only.\n\n[PDF page 2]\nRevenue grew 12 percent in 2026."
    s = source("https://a.org/r.pdf", text, doc_type="pdf")
    [best, *_] = retrieve([s], "revenue growth 2026").passages
    assert best.pdf_page == 2 and best.text == "Revenue grew 12 percent in 2026."
    assert s.text[best.char_start:best.char_end] == best.text


def test_every_relevant_source_gets_a_slot_before_any_gets_a_second():
    strong = source("https://strong.org", "\n\n".join(["alpha beta gamma delta"] * 10))
    weak = source("https://weak.org", "alpha only")
    result = retrieve([strong, weak], "alpha beta gamma delta", max_selected_passages=2,
                      chunk_size=200, chunk_overlap=0)
    assert {p.url for p in result.passages} == {"https://strong.org", "https://weak.org"}


def test_per_source_cap_and_token_budget():
    pages = [source(f"https://s{i}.org", "\n\n".join(["alpha " * 30] * 8)) for i in range(2)]
    result = retrieve(pages, "alpha", max_passages_per_source=2, chunk_size=200, chunk_overlap=0)
    assert max(sum(p.url == s.url for p in result.passages) for s in pages) == 2
    tight = retrieve(pages, "alpha", budget=150, chunk_size=200, chunk_overlap=0)
    assert tight.estimated_tokens <= 150


def test_failed_sources_and_irrelevant_passages_are_ignored():
    failed = source("https://x.org", "alpha").model_copy(update={"ok": False})
    result = retrieve([failed, source("https://y.org", "nothing here")], "alpha")
    assert result.passages == []
    assert result.passages_considered == 1


def test_overlap_must_be_small():
    with pytest.raises(ValueError):
        RetrievalSettings(chunk_size=400, chunk_overlap=200)
