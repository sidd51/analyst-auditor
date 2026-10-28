import gzip

import pytest

from analyst_auditor.contracts import SearchHit, SearchResponse
from analyst_auditor.tools.http import RawPage
from analyst_auditor.tools.source_store import (
    RecordingGetter,
    RecordingSearch,
    ReplayGetter,
    ReplayMiss,
    ReplaySearch,
    SnapshotStore,
    strip_scripts,
)

HTML = (b"<html><head><script>var big = 1;</script>"
        b'<script type="application/ld+json">{"datePublished": "2026-01-01"}</script>'
        b"</head><body><p>Fact.</p></body></html>")


class FakeSearch:
    def search(self, query, *, max_results):
        hits = [SearchHit(title=f"{query} {i}", url=f"https://a.org/{query.split()[0]}/{i}",
                          snippet="", provider="tavily", query=query) for i in range(2)]
        return SearchResponse(query=query, hits=hits, providers_attempted=["tavily"])


class FakeGetter:
    def __init__(self):
        self.calls = 0

    def get(self, url):
        self.calls += 1
        return RawPage(url=url, final_url=url, status_code=200,
                       content_type="text/html; charset=utf-8", body=HTML)


def test_record_then_replay_round_trip(tmp_path):
    store = SnapshotStore(tmp_path, "q1")
    RecordingSearch(FakeSearch(), store).search("alpha query", max_results=5)
    recorded = RecordingGetter(FakeGetter(), store).get("https://a.org/alpha/0")

    fresh = SnapshotStore(tmp_path, "q1")  # reload from disk
    replayed = ReplayGetter(fresh).get("https://a.org/alpha/0")
    assert replayed == recorded
    response = ReplaySearch(fresh).search("Alpha   QUERY", max_results=5)
    assert response.replay == "exact" and len(response.hits) == 2


def test_unrecorded_query_gets_the_question_corpus(tmp_path):
    store = SnapshotStore(tmp_path, "q1")
    recorder = RecordingSearch(FakeSearch(), store)
    recorder.search("alpha one", max_results=5)
    recorder.search("beta two", max_results=5)

    response = ReplaySearch(store).search("reworded by the planner", max_results=5)
    assert response.replay == "question_corpus"
    assert len(response.hits) == 4


def test_unrecorded_page_fails_loudly(tmp_path):
    store = SnapshotStore(tmp_path, "q1")
    RecordingSearch(FakeSearch(), store).search("alpha", max_results=5)
    with pytest.raises(ReplayMiss, match="re-record"):
        ReplayGetter(store).get("https://never.recorded/")


def test_replay_of_unknown_question_fails(tmp_path):
    with pytest.raises(ReplayMiss, match="record it first"):
        ReplaySearch(SnapshotStore(tmp_path, "missing"))


def test_identical_pages_share_one_blob_and_gzip_is_deterministic(tmp_path):
    getter = FakeGetter()
    RecordingGetter(getter, SnapshotStore(tmp_path, "q1")).get("https://a.org/x")
    RecordingGetter(getter, SnapshotStore(tmp_path, "q2")).get("https://b.org/y")
    blobs = list((tmp_path / "blobs").rglob("*.gz"))
    assert len(blobs) == 1
    assert blobs[0].read_bytes() == gzip.compress(strip_scripts(HTML), mtime=0)


def test_scripts_stripped_but_json_ld_kept():
    stripped = strip_scripts(HTML)
    assert b"var big" not in stripped
    assert b"datePublished" in stripped
    assert b"<p>Fact.</p>" in stripped


def test_non_html_bytes_are_stored_untouched(tmp_path):
    store = SnapshotStore(tmp_path, "q1")
    pdf = RawPage(url="https://a.org/r.pdf", final_url="https://a.org/r.pdf", status_code=200,
                  content_type="application/pdf", body=b"%PDF-1.4 <script>x</script>")
    assert store.put_page(pdf).body == pdf.body


def test_failed_fetches_are_recorded_too(tmp_path):
    store = SnapshotStore(tmp_path, "q1")
    store.put_page(RawPage(url="https://a.org/gone", final_url="https://a.org/gone",
                           status_code=404, content_type="", body=b"", error="HTTP 404"))
    assert ReplayGetter(store).get("https://a.org/gone").error == "HTTP 404"


@pytest.mark.parametrize("bad", ["../escape", "a/b", ""])
def test_question_id_must_be_filename_safe(tmp_path, bad):
    with pytest.raises(ValueError):
        SnapshotStore(tmp_path, bad)
