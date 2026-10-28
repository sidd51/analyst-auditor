"""URL identity: when two URLs count as the same page."""

from __future__ import annotations

import hashlib
from urllib.parse import urlsplit, urlunsplit


def url_key(url: str) -> str:
    """Lowercase scheme and host, drop the fragment and a trailing slash.
    Empty string for anything that isn't an http(s) URL."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return ""
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def source_id(url: str) -> str:
    """Stable id from the URL, so the same page has the same id in every run."""
    return "S" + hashlib.sha256(url_key(url).encode()).hexdigest()[:10]
