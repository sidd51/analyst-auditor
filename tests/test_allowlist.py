import pytest

from analyst_auditor.tools.allowlist import UrlPolicy


def policy(addresses=("93.184.215.14",), **kwargs) -> UrlPolicy:
    return UrlPolicy(resolver=lambda host: list(addresses), **kwargs)


@pytest.mark.parametrize("url,reason", [
    ("file:///etc/passwd", "scheme file"),
    ("ftp://example.org/a", "scheme ftp"),
    ("javascript:alert(1)", "scheme javascript"),
    ("https://user:pw@example.org/", "credentials"),
    ("https://example.org:8080/", "port 8080"),
    ("https://www.linkedin.com/in/someone", "login_wall"),
    ("https://m.facebook.com/page", "login_wall"),
    ("https://www.zoominfo.com/c/x", "people_data_broker"),
])
def test_offline_rules(url, reason):
    decision = policy().check(url)
    assert not decision.allowed and reason in decision.reason


def test_lookalike_domain_is_not_a_subdomain():
    assert policy().check("https://notlinkedin.com/").allowed


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1",
    "169.254.169.254",  # cloud metadata endpoint
    "100.64.0.1", "0.0.0.0", "::1", "fd00::1",
])
def test_ssrf_guard_blocks_non_public_addresses(address):
    decision = policy(addresses=[address]).check_network("https://looks-public.example/")
    assert not decision.allowed and "non-public" in decision.reason


def test_ip_literal_is_checked_without_dns():
    assert not policy().check_network("http://127.0.0.1/admin").allowed


def test_one_private_address_among_public_ones_blocks():
    assert not policy(addresses=["93.184.215.14", "10.0.0.1"]).check_network("https://a.example/").allowed


def test_public_address_is_allowed():
    assert policy().check_network("https://example.org/page").allowed


def test_dns_failure_blocks():
    def fail(host):
        raise OSError("nodename nor servname provided")
    assert not UrlPolicy(resolver=fail).check_network("https://nope.invalid/").allowed


def test_private_hosts_allowed_only_when_opted_in():
    local = policy(addresses=["127.0.0.1"], allow_private_hosts=True)
    assert local.check_network("http://127.0.0.1:8765/attack.html").allowed
