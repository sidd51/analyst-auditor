import threading
import time

import httpx
import pytest

from analyst_auditor.config import FetchSettings
from analyst_auditor.tools.allowlist import UrlPolicy
from analyst_auditor.tools.fetch import Fetcher, extract
from analyst_auditor.tools.http import LiveGetter, RawPage
from analyst_auditor.tools.source_store import ReplayMiss
from analyst_auditor.tools.urls import source_id
from analyst_auditor.tracing import MemorySink, Tracer

ARTICLE = ("<html><head><title>Org leadership</title></head><body><nav>Menu</nav><main><article>"
           + "<p>The organisation appointed a new head on 1 March 2026 after a vote.</p>" * 5
           + "</article></main></body></html>")


def minimal_pdf(pages: list[str]) -> bytes:
    """A real, tiny PDF with one line of text per page, built by hand."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None,
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        content = len(objects)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content} 0 R >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


def raw(url="https://a.org/p", body=ARTICLE.encode(), content_type="text/html", status=200, error=""):
    return RawPage(url=url, final_url=url, status_code=status, content_type=content_type,
                   body=body, error=error)


class DictGetter:
    def __init__(self, pages=None, delay=None):
        self.pages, self.delay, self.calls = pages or {}, delay or {}, []

    def get(self, url):
        self.calls.append(url)
        time.sleep(self.delay.get(url, 0))
        if url in self.pages:
            return self.pages[url]
        return raw(url)


def fetcher(getter, **settings) -> tuple[Fetcher, MemorySink]:
    sink = MemorySink()
    tracer = Tracer([sink])
    tracer.trace_id = "t"  # tests call the fetcher outside a trace() block
    policy = UrlPolicy(resolver=lambda h: ["93.184.215.14"])
    return Fetcher(getter, policy, FetchSettings(**settings), tracer), sink


def test_html_extraction_keeps_article_text():
    source = extract(raw())
    assert source.ok and source.doc_type == "html"
    assert "1 March 2026" in source.text and "Menu" not in source.text
    assert source.source_id == source_id("https://a.org/p")
    assert len(source.content_hash) == 64


def test_pdf_pages_get_markers():
    source = extract(raw("https://a.org/r.pdf", minimal_pdf(["First page fact", "Second page fact"]),
                         "application/pdf"))
    assert source.ok and source.doc_type == "pdf"
    assert source.text == "[PDF page 1]\nFirst page fact\n\n[PDF page 2]\nSecond page fact"


def test_broken_pdf_is_a_failed_source_not_an_exception():
    source = extract(raw("https://a.org/r.pdf", b"%PDF garbage", "application/pdf"))
    assert not source.ok and "PDF extraction failed" in source.error


def test_http_error_becomes_failed_source():
    source = extract(raw(status=404, body=b"", error="HTTP 404"))
    assert not source.ok and source.error == "HTTP 404"


def test_unknown_charset_falls_back_to_utf8():
    assert extract(raw(content_type="text/html; charset=utf8mb4")).ok


def test_budget_duplicates_and_policy_are_enforced_in_order():
    getter = DictGetter()
    f, sink = fetcher(getter)
    urls = ["https://a.org/1", "https://a.org/1/", "https://www.linkedin.com/in/x",
            "https://a.org/2", "https://a.org/3"]
    result = f.fetch_many(urls, limit=2)
    assert [s.url for s in result.sources] == ["https://a.org/1", "https://a.org/2"]
    assert [(k.url, k.reason) for k in result.skipped] == [
        ("https://a.org/1/", "duplicate"),
        ("https://www.linkedin.com/in/x", "skip category: login_wall"),
        ("https://a.org/3", "page budget reached"),
    ]
    assert sorted(getter.calls) == ["https://a.org/1", "https://a.org/2"]
    assert sum(r.name == "url_skipped" for r in sink.records) == 3


def test_results_keep_request_order_even_when_pages_finish_out_of_order():
    getter = DictGetter(delay={"https://a.org/slow": 0.05})
    f, _ = fetcher(getter)
    result = f.fetch_many(["https://a.org/slow", "https://a.org/fast"], limit=5)
    assert [s.url for s in result.sources] == ["https://a.org/slow", "https://a.org/fast"]


def test_one_crashing_page_does_not_lose_the_others():
    class Flaky(DictGetter):
        def get(self, url):
            if "bad" in url:
                raise ConnectionError("reset")
            return super().get(url)
    f, _ = fetcher(Flaky())
    result = f.fetch_many(["https://a.org/bad", "https://a.org/good"], limit=5)
    assert [s.ok for s in result.sources] == [False, True]
    assert "ConnectionError" in result.sources[0].error


def test_replay_miss_is_not_swallowed():
    class Missing:
        def get(self, url):
            raise ReplayMiss(url)
    f, _ = fetcher(Missing())
    with pytest.raises(ReplayMiss):
        f.fetch_many(["https://a.org/x"], limit=5)


def test_fetches_run_in_parallel():
    barrier = threading.Barrier(3, timeout=2)

    class Waits(DictGetter):
        def get(self, url):
            barrier.wait()  # deadlocks (and times out) unless all 3 run at once
            return super().get(url)
    f, _ = fetcher(Waits(), workers=3)
    assert all(s.ok for s in f.fetch_many([f"https://a.org/{i}" for i in range(3)], limit=3).sources)


# LiveGetter: real httpx request handling over a mock transport.

def live(handler, resolver=lambda h: ["93.184.215.14"], **settings) -> LiveGetter:
    return LiveGetter(FetchSettings(**settings), UrlPolicy(resolver=resolver),
                      client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_redirect_to_private_address_is_blocked():
    def handler(request):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})
    page = live(handler).get("https://public.example/start")
    assert not page.ok and "non-public address 169.254.169.254" in page.error


def test_redirects_are_followed_and_final_url_kept():
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(200, text="<p>moved</p>", headers={"content-type": "text/html"})
    page = live(handler).get("https://a.org/old")
    assert page.ok and page.final_url == "https://a.org/new"


def test_redirect_loop_stops():
    page = live(lambda r: httpx.Response(302, headers={"location": "/again"}), max_redirects=3).get(
        "https://a.org/start")
    assert "more than 3 redirects" in page.error


def test_download_cap_stops_large_bodies():
    page = live(lambda r: httpx.Response(200, content=b"x" * 5000), max_download_bytes=1000).get(
        "https://a.org/big")
    assert not page.ok and "larger than 1000" in page.error
