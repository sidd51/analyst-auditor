"""Which URLs Python may fetch (D10 layer 3: tool allow-list + SSRF guard).

Two checks:
- check(url): offline rules (scheme, credentials, port, skip categories).
  Used for every URL, including in replay.
- check_network(url): check() plus DNS. Every resolved address must be
  public, so a search result or redirect can't point the fetcher at
  localhost, the LAN, or a cloud metadata endpoint (169.254.169.254).
  LiveGetter runs it on every redirect hop, not just the first URL.

Known gap: DNS is resolved here and again by httpx when it connects, so a
host that changes its answer in between (DNS rebinding) could slip through.
Closing that needs connecting to the vetted IP itself. Noted for P18.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

POLICY_FILE = Path(__file__).with_name("url_policy.json")
ALLOWED_PORTS = {None, 80, 443}

Resolver = Callable[[str], list[str]]


def system_resolver(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})


@dataclass(frozen=True)
class UrlDecision:
    allowed: bool
    reason: str = ""


class UrlPolicy:
    def __init__(
        self,
        *,
        allow_private_hosts: bool = False,
        resolver: Resolver = system_resolver,
        skip_domains: dict[str, list[str]] | None = None,
    ) -> None:
        self.allow_private_hosts = allow_private_hosts
        self.resolver = resolver
        if skip_domains is None:
            skip_domains = json.loads(POLICY_FILE.read_text())["skip_domains"]
        self.skip_domains = skip_domains

    def check(self, url: str) -> UrlDecision:
        try:
            parts = urlsplit(url.strip())
            port = parts.port
        except ValueError:
            return UrlDecision(False, "unparseable URL")
        if parts.scheme.lower() not in {"http", "https"}:
            return UrlDecision(False, f"scheme {parts.scheme or '(none)'} not allowed")
        if not parts.hostname:
            return UrlDecision(False, "no host")
        if parts.username or parts.password:
            return UrlDecision(False, "credentials in URL")
        if port not in ALLOWED_PORTS and not self.allow_private_hosts:
            return UrlDecision(False, f"port {port} not allowed")
        host = parts.hostname.lower().rstrip(".")
        for category, domains in self.skip_domains.items():
            if any(host == d or host.endswith("." + d) for d in domains):
                return UrlDecision(False, f"skip category: {category}")
        return UrlDecision(True)

    def check_network(self, url: str) -> UrlDecision:
        decision = self.check(url)
        if not decision.allowed or self.allow_private_hosts:
            return decision
        host = urlsplit(url.strip()).hostname or ""
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            try:
                addresses = [ipaddress.ip_address(a) for a in self.resolver(host)]
            except (OSError, ValueError) as exc:
                return UrlDecision(False, f"DNS failed: {exc}")
        if not addresses:
            return UrlDecision(False, "DNS returned no addresses")
        for address in addresses:
            # is_global is False for loopback, private, link-local (cloud
            # metadata), carrier-grade NAT, reserved and unspecified ranges.
            if not address.is_global:
                return UrlDecision(False, f"non-public address {address}")
        return UrlDecision(True)
