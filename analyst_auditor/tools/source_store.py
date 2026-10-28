"""Record and replay the web, one frozen mini-web per question (ADR-009).

Layout under settings.snapshot_dir:

    questions/<question_id>.json        manifest: searches + pages (small, diffable)
    blobs/<sha[:2]>/<sha256>.gz         raw page bytes, shared across questions

Blobs are content-addressed (named by the hash of their bytes): the same
page recorded for two questions is stored once, and re-recording an
unchanged page writes no new file. gzip runs with mtime=0, so the same bytes
always give the same .gz and git diffs stay clean.

Replay never touches the network:
- A recorded query returns its recorded hits ("exact").
- An unrecorded query returns every hit recorded for the question
  ("question_corpus"). The planner can reword a query, but the web it sees
  stays frozen.
- An unrecorded page URL raises ReplayMiss. Recording fetches every hit,
  not just the budgeted ones, so a miss means the snapshot is incomplete
  and has to be re-recorded.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from analyst_auditor.contracts import SearchHit, SearchResponse
from analyst_auditor.tools.http import PageGetter, RawPage
from analyst_auditor.tools.search import Searcher
from analyst_auditor.tools.urls import url_key

# Script bodies are most of a modern page's bytes and never visible text.
# JSON-LD is kept because extractors read publication dates from it.
_SCRIPT = re.compile(
    rb"(<script\b(?![^>]*application/ld\+json)[^>]*>).*?(</script\s*>)", re.IGNORECASE | re.DOTALL
)


class ReplayMiss(LookupError):
    """Replay asked for something that was never recorded. Fail loudly."""


def strip_scripts(body: bytes) -> bytes:
    return _SCRIPT.sub(rb"\1\2", body)


def _query_key(query: str) -> str:
    return " ".join(query.lower().split())


class SnapshotStore:
    def __init__(self, root: Path, question_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", question_id):
            raise ValueError(f"question_id must be filename-safe: {question_id!r}")
        self.root = root
        self.question_id = question_id
        self.manifest_path = root / "questions" / f"{question_id}.json"
        self._lock = threading.Lock()
        if self.manifest_path.exists():
            self._manifest: dict[str, Any] = json.loads(self.manifest_path.read_text())
        else:
            self._manifest = {"question_id": question_id, "searches": {}, "pages": {}}

    @property
    def exists(self) -> bool:
        return self.manifest_path.exists()

    # searches

    def put_search(self, response: SearchResponse) -> None:
        with self._lock:
            self._manifest["searches"][_query_key(response.query)] = response.model_dump(mode="json")
            self._save()

    def get_search(self, query: str) -> SearchResponse | None:
        row = self._manifest["searches"].get(_query_key(query))
        return SearchResponse.model_validate(row) if row else None

    def all_hits(self) -> list[SearchHit]:
        hits: dict[str, SearchHit] = {}
        for row in self._manifest["searches"].values():
            for hit in SearchResponse.model_validate(row).hits:
                hits.setdefault(url_key(hit.url), hit)
        return list(hits.values())

    # pages

    def put_page(self, page: RawPage) -> RawPage:
        """Store a page and return it exactly as replay will serve it."""
        body = strip_scripts(page.body) if "html" in page.content_type else page.body
        digest = hashlib.sha256(body).hexdigest()
        blob = self._blob_path(digest)
        if body and not blob.exists():
            blob.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(blob, gzip.compress(body, mtime=0))
        with self._lock:
            self._manifest["pages"][url_key(page.url)] = {
                "url": page.url, "final_url": page.final_url, "status_code": page.status_code,
                "content_type": page.content_type, "error": page.error,
                "fetched_at": page.fetched_at.isoformat(), "sha256": digest if body else None,
            }
            self._save()
        return RawPage(page.url, page.final_url, page.status_code, page.content_type, body,
                       page.error, page.fetched_at)

    def get_page(self, url: str) -> RawPage | None:
        row = self._manifest["pages"].get(url_key(url))
        if row is None:
            return None
        body = gzip.decompress(self._blob_path(row["sha256"]).read_bytes()) if row["sha256"] else b""
        return RawPage(
            url=row["url"], final_url=row["final_url"], status_code=row["status_code"],
            content_type=row["content_type"], body=body, error=row["error"],
            fetched_at=datetime.fromisoformat(row["fetched_at"]),
        )

    def _blob_path(self, digest: str) -> Path:
        return self.root / "blobs" / digest[:2] / f"{digest}.gz"

    def _save(self) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self._manifest, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        _atomic_write(self.manifest_path, text.encode())


def _atomic_write(path: Path, data: bytes) -> None:
    """Write to a temp file, then rename: a crash never leaves half a file."""
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}.{threading.get_ident()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class RecordingSearch:
    def __init__(self, live: Searcher, store: SnapshotStore) -> None:
        self.live, self.store = live, store

    def search(self, query: str, *, max_results: int) -> SearchResponse:
        response = self.live.search(query, max_results=max_results)
        self.store.put_search(response)
        return response


class ReplaySearch:
    def __init__(self, store: SnapshotStore) -> None:
        if not store.exists:
            raise ReplayMiss(f"no snapshot for question {store.question_id!r}; record it first")
        self.store = store

    def search(self, query: str, *, max_results: int) -> SearchResponse:
        recorded = self.store.get_search(query)
        if recorded is not None:
            return recorded.model_copy(update={"replay": "exact"})
        return SearchResponse(query=query, hits=self.store.all_hits(), replay="question_corpus")


class RecordingGetter:
    def __init__(self, live: PageGetter, store: SnapshotStore) -> None:
        self.live, self.store = live, store

    def get(self, url: str) -> RawPage:
        return self.store.put_page(self.live.get(url))


class ReplayGetter:
    def __init__(self, store: SnapshotStore) -> None:
        self.store = store

    def get(self, url: str) -> RawPage:
        page = self.store.get_page(url)
        if page is None:
            raise ReplayMiss(f"{url} is not in snapshot {self.store.question_id!r}; re-record it")
        return page
