import pytest

from analyst_auditor.config import Settings
from analyst_auditor.tools.search import WebSearch


class FakeTavily:
    def __init__(self, results=None, error=None):
        self.results, self.error = results or [], error

    def search(self, **kwargs):
        if self.error:
            raise self.error
        return {"results": self.results}


def fake_ddgs(rows=None, error=None):
    class Client:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def text(self, query, max_results, backend):
            if error:
                raise error
            return rows or []
    return Client


def searcher(tavily=None, ddgs=None) -> WebSearch:
    return WebSearch(Settings(_env_file=None), tavily_client=tavily, ddgs_factory=ddgs or fake_ddgs())


def test_tavily_results_are_normalized_and_deduplicated():
    tavily = FakeTavily([
        {"title": " A ", "url": "https://a.org/page/", "content": "snippet"},
        {"title": "A again", "url": "https://A.org/page#section", "content": ""},
        {"title": "bad", "url": "ftp://a.org/file", "content": ""},
        {"title": "B", "url": "https://b.org/", "content": "b"},
    ])
    response = searcher(tavily).search("  some query ", max_results=5)
    assert [h.url for h in response.hits] == ["https://a.org/page/", "https://b.org/"]
    assert response.hits[0].title == "A" and response.query == "some query"
    assert response.providers_attempted == ["tavily"] and not response.fallback_used


def test_tavily_error_falls_back_to_ddgs_and_records_why():
    ddgs = fake_ddgs([{"title": "D", "href": "https://d.org/", "body": "d"}])
    response = searcher(FakeTavily(error=TimeoutError("slow")), ddgs).search("q", max_results=5)
    assert [h.provider for h in response.hits] == ["ddgs"]
    assert response.fallback_used and "TimeoutError" in response.errors[0]


def test_missing_tavily_key_uses_ddgs():
    ddgs = fake_ddgs([{"title": "D", "href": "https://d.org/", "body": "d"}])
    response = searcher(None, ddgs).search("q", max_results=5)
    assert response.hits and "TAVILY_API_KEY" in response.errors[0]


def test_both_providers_failing_returns_empty_not_raises():
    response = searcher(FakeTavily(error=RuntimeError("x")), fake_ddgs(error=RuntimeError("y"))).search(
        "q", max_results=5)
    assert response.hits == [] and len(response.errors) == 2


def test_empty_query_is_rejected():
    with pytest.raises(ValueError):
        searcher().search("   ", max_results=5)
