"""Raw page download. The only place that opens a socket to a web page.

Getters return raw bytes, and extraction runs afterwards on those bytes in
every mode. live, record and replay differ only in where the bytes come from
(ADR-009), so extractor and sanitizer changes can be tested on recorded pages.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol
from urllib.parse import urljoin

import httpx

from analyst_auditor.config import FetchSettings
from analyst_auditor.tools.allowlist import UrlPolicy

USER_AGENT = "analyst-auditor/2.0 (+https://github.com/sidd51/analyst-auditor)"


@dataclass(frozen=True)
class RawPage:
    url: str
    final_url: str
    status_code: int | None
    content_type: str
    body: bytes
    error: str = ""
    fetched_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def ok(self) -> bool:
        return not self.error and self.status_code is not None and 200 <= self.status_code < 300


class PageGetter(Protocol):
    def get(self, url: str) -> RawPage: ...


class LiveGetter:
    """Follows redirects by hand so the URL policy vets every hop."""

    def __init__(
        self, settings: FetchSettings, policy: UrlPolicy, *, client: httpx.Client | None = None
    ) -> None:
        self.settings = settings
        self.policy = policy
        self.client = client or httpx.Client(headers={"User-Agent": USER_AGENT})

    def get(self, url: str) -> RawPage:
        current = url
        for _ in range(self.settings.max_redirects + 1):
            decision = self.policy.check_network(current)
            if not decision.allowed:
                return _failed(url, current, f"blocked: {decision.reason}")
            try:
                with self.client.stream(
                    "GET", current, follow_redirects=False, timeout=self.settings.timeout_seconds
                ) as response:
                    if response.is_redirect:
                        current = urljoin(current, response.headers.get("location", ""))
                        continue
                    body, too_large = self._read_capped(response)
            except httpx.HTTPError as exc:
                return _failed(url, current, f"{type(exc).__name__}: {exc}")
            if too_large:
                return _failed(url, current, f"larger than {self.settings.max_download_bytes} bytes",
                               status_code=response.status_code)
            return RawPage(
                url=url, final_url=current, status_code=response.status_code,
                content_type=response.headers.get("content-type", "").lower(), body=body,
                error="" if response.is_success else f"HTTP {response.status_code}",
            )
        return _failed(url, current, f"more than {self.settings.max_redirects} redirects")

    def _read_capped(self, response: httpx.Response) -> tuple[bytes, bool]:
        """Stream the body and stop at the cap instead of downloading it all."""
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > self.settings.max_download_bytes:
                return b"", True
            chunks.append(chunk)
        return b"".join(chunks), False


def _failed(url: str, final_url: str, error: str, *, status_code: int | None = None) -> RawPage:
    return RawPage(url=url, final_url=final_url, status_code=status_code,
                   content_type="", body=b"", error=error)
