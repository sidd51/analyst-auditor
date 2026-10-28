"""Pick URLs within the page budget, get them in parallel, extract text."""

from __future__ import annotations

import codecs
import hashlib
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import trafilatura
from bs4 import BeautifulSoup
from pypdf import PdfReader

from analyst_auditor.config import FetchSettings
from analyst_auditor.contracts import FetchResult, SkippedUrl, Source
from analyst_auditor.tools.allowlist import UrlPolicy
from analyst_auditor.tools.http import PageGetter, RawPage
from analyst_auditor.tools.source_store import ReplayMiss
from analyst_auditor.tools.urls import source_id, url_key
from analyst_auditor.tracing import Tracer

PDF_PAGE_MARKER = "[PDF page {}]"


class Fetcher:
    def __init__(
        self, getter: PageGetter, policy: UrlPolicy, settings: FetchSettings, tracer: Tracer
    ) -> None:
        self.getter = getter
        self.policy = policy
        self.settings = settings
        self.tracer = tracer

    def fetch_many(self, urls: Iterable[str], *, limit: int) -> FetchResult:
        """At most `limit` pages. Python owns this number; the model never sees it."""
        selected, skipped = self._select(list(urls), limit)
        for item in skipped:
            self.tracer.event("url_skipped", url=item.url, reason=item.reason)
        sources = self._get_all(selected)
        for source in sources:
            self.tracer.event(
                "page_fetched", url=source.url, ok=source.ok, doc_type=source.doc_type,
                chars=len(source.text), error=source.error,
            )
        return FetchResult(sources=sources, skipped=skipped)

    def prefetch(self, urls: Iterable[str]) -> None:
        """Get pages without returning them. Record mode uses this to store
        every search hit, so replay never misses a page the pipeline might pick."""
        allowed = [u for u in dict.fromkeys(urls) if self.policy.check(u).allowed]
        self._get_all(allowed)

    def _select(self, urls: list[str], limit: int) -> tuple[list[str], list[SkippedUrl]]:
        selected: list[str] = []
        skipped: list[SkippedUrl] = []
        seen: set[str] = set()
        for url in urls:
            decision = self.policy.check(url)
            key = url_key(url)
            if not decision.allowed:
                skipped.append(SkippedUrl(url=url, reason=decision.reason))
            elif key in seen:
                skipped.append(SkippedUrl(url=url, reason="duplicate"))
            elif len(selected) >= limit:
                skipped.append(SkippedUrl(url=url, reason="page budget reached"))
            else:
                selected.append(url)
                seen.add(key)
        return selected, skipped

    def _get_all(self, urls: list[str]) -> list[Source]:
        if not urls:
            return []
        with ThreadPoolExecutor(max_workers=min(self.settings.workers, len(urls))) as pool:
            # map() keeps input order, so results don't depend on which
            # page finishes first. Replay then gives identical output.
            return list(pool.map(self._get_one, urls))

    def _get_one(self, url: str) -> Source:
        try:
            raw = self.getter.get(url)
        except ReplayMiss:
            raise
        except Exception as exc:
            # One broken page must not discard the other parallel results.
            raw = RawPage(url=url, final_url=url, status_code=None, content_type="",
                          body=b"", error=f"{type(exc).__name__}: {exc}")
        return extract(raw)


def extract(raw: RawPage) -> Source:
    """Raw bytes -> Source. Pure, so it runs the same on live and replayed pages."""
    base = dict(
        source_id=source_id(raw.url), url=raw.url, final_url=raw.final_url,
        status_code=raw.status_code, fetched_at=raw.fetched_at,
        content_hash=hashlib.sha256(raw.body).hexdigest() if raw.body else "",
    )
    if not raw.ok:
        return Source(**base, doc_type="unknown", ok=False, error=raw.error or "empty response")
    if _is_pdf(raw):
        return _extract_pdf(raw.body, base)
    return _extract_html(raw.body.decode(_charset(raw.content_type), errors="replace"), raw.final_url, base)


def _extract_html(html: str, final_url: str, base: dict) -> Source:
    """Trafilatura first. BeautifulSoup when it finds no main text."""
    try:
        document = trafilatura.bare_extraction(
            html, url=final_url, include_comments=False, include_tables=True,
            favor_precision=True, with_metadata=True,
        )
    except Exception:
        document = None
    if document is not None:
        text = clean_text(str(document.text or ""))
        if text:
            return Source(**base, doc_type="html", ok=True, title=str(document.title or ""),
                          published_date=str(document.date) if document.date else None, text=text)

    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer"]):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    text = clean_text(main.get_text("\n", strip=True))
    if text:
        return Source(**base, doc_type="html", ok=True, title=title, text=text)
    return Source(**base, doc_type="html", ok=False, error="no readable text")


def _extract_pdf(body: bytes, base: dict) -> Source:
    """Every page, each behind a marker so passages keep their page number."""
    try:
        reader = PdfReader(BytesIO(body))
        pages = []
        for number, page in enumerate(reader.pages, start=1):
            text = clean_text(page.extract_text() or "")
            if text:
                pages.append(f"{PDF_PAGE_MARKER.format(number)}\n{text}")
        title = str(reader.metadata.title or "") if reader.metadata else ""
    except Exception as exc:
        return Source(**base, doc_type="pdf", ok=False, error=f"PDF extraction failed: {type(exc).__name__}")
    if not pages:
        return Source(**base, doc_type="pdf", ok=False, error="no readable text")
    return Source(**base, doc_type="pdf", ok=True, title=title, text="\n\n".join(pages))


def _is_pdf(raw: RawPage) -> bool:
    return (
        "application/pdf" in raw.content_type
        or raw.final_url.lower().split("?")[0].endswith(".pdf")
        or raw.body.startswith(b"%PDF")
    )


def _charset(content_type: str) -> str:
    for part in content_type.split(";"):
        name, _, value = part.strip().partition("=")
        if name == "charset" and value:
            try:
                return codecs.lookup(value.strip("\"'")).name
            except LookupError:
                break
    return "utf-8"


def clean_text(text: str) -> str:
    """Collapse runs of whitespace; keep line breaks between paragraphs."""
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line).strip()
