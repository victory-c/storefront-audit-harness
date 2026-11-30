"""Unit tests for deterministic URL discovery (no live network)."""
import os
import random
import socket
import sys
import urllib.request

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import pytest  # noqa: E402

from harness.discover_urls import (  # noqa: E402
    DiscoveredURL,
    TYPE_PRIORITY,
    UnsafeFetchURL,
    _SafeRedirectHandler,
    _dedupe_key,
    classify_nav_link,
    classify_url,
    extract_links,
    extract_sitemaps_from_robots,
    http_get,
    normalize_url,
    parse_sitemap_xml,
    select_representative,
    validate_fetch_url,
)


def _u(url, page_type, discovered_from="sitemap"):
    return DiscoveredURL(url, page_type, discovered_from, TYPE_PRIORITY[page_type])


# --------------------------------------------------------------------------- #
# Normalization / dedupe
# --------------------------------------------------------------------------- #
def test_normalize_forces_https_and_root_slash():
    assert normalize_url("gingerpeople.com") == "https://gingerpeople.com/"
    assert normalize_url("http://x.com") == "https://x.com/"


def test_normalize_lowercases_host_strips_trailing_slash_keeps_path_case():
    assert normalize_url("https://www.Example.com/Path/") == "https://www.example.com/Path"


def test_dedupe_treats_www_and_non_www_as_same():
    assert _dedupe_key("https://www.x.com/a/") == _dedupe_key("https://x.com/a")
    assert _dedupe_key("https://x.com/") == _dedupe_key("http://X.com")


# --------------------------------------------------------------------------- #
# Classification
# --------------------------------------------------------------------------- #
def test_classify_url_by_path():
    assert classify_url("https://x.com/") == "homepage"
    assert classify_url("https://x.com/products/widget") == "product"
    assert classify_url("https://x.com/collections/all") == "collection"
    assert classify_url("https://x.com/pages/faq") == "content"
    assert classify_url("https://x.com/blogs/news/post") == "blog"
    assert classify_url("https://x.com/policies/refund-policy") == "policy"
    assert classify_url("https://x.com/cart") == "cart"
    assert classify_url("https://x.com/sitemap.xml") == "sitemap"
    assert classify_url("https://x.com/robots.txt") == "robots"
    assert classify_url("https://x.com/some-random-page") == "other"


def test_classify_nav_link_bumps_keywords_to_content():
    assert classify_nav_link("https://x.com/where-to-buy") == "content"
    assert classify_nav_link("https://x.com/pages/faq") == "content"
    assert classify_nav_link("https://x.com/random") == "other"


# --------------------------------------------------------------------------- #
# Parsers
# --------------------------------------------------------------------------- #
def test_extract_sitemaps_from_robots_case_insensitive():
    robots = (
        "User-agent: *\n"
        "Disallow: /admin\n"
        "Sitemap: https://x.com/sitemap.xml\n"
        "sitemap: https://x.com/sitemap_products_1.xml\n"
    )
    assert extract_sitemaps_from_robots(robots) == [
        "https://x.com/sitemap.xml",
        "https://x.com/sitemap_products_1.xml",
    ]


def test_parse_sitemap_index_returns_sitemaps():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        '<sitemap><loc>https://x.com/sitemap_products_1.xml</loc></sitemap>'
        '<sitemap><loc>https://x.com/sitemap_pages_1.xml</loc></sitemap>'
        '</sitemapindex>'
    )
    sitemaps, pages = parse_sitemap_xml(xml)
    assert pages == []
    assert sitemaps == [
        "https://x.com/sitemap_products_1.xml",
        "https://x.com/sitemap_pages_1.xml",
    ]


def test_parse_sitemap_urlset_returns_pages():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        '<url><loc>https://x.com/products/a</loc></url>'
        '<url><loc>https://x.com/products/b</loc></url>'
        '</urlset>'
    )
    sitemaps, pages = parse_sitemap_xml(xml)
    assert sitemaps == []
    assert pages == ["https://x.com/products/a", "https://x.com/products/b"]


def test_parse_sitemap_handles_garbage():
    assert parse_sitemap_xml("not xml at all") == ([], [])


def test_extract_links_resolves_and_filters():
    html = (
        '<a href="/products/widget">w</a>'
        '<a href="https://x.com/pages/faq">faq</a>'
        '<a href="mailto:hi@x.com">mail</a>'
        '<a href="#section">anchor</a>'
    )
    links = extract_links(html, "https://x.com/")
    assert "https://x.com/products/widget" in links
    assert "https://x.com/pages/faq" in links
    assert not any(l.startswith("mailto:") for l in links)
    assert not any(l.endswith("#section") for l in links)


# --------------------------------------------------------------------------- #
# Representative selection
# --------------------------------------------------------------------------- #
def _sample_set():
    return [
        _u("https://x.com/", "homepage", "seed"),
        _u("https://x.com/cart", "cart", "seed"),
        _u("https://x.com/robots.txt", "robots", "seed"),
        _u("https://x.com/sitemap.xml", "sitemap", "seed"),
        _u("https://x.com/products/a", "product"),
        _u("https://x.com/products/b", "product"),
        _u("https://x.com/products/c", "product"),
        _u("https://x.com/products/d", "product"),
        _u("https://x.com/products/e", "product"),
        _u("https://x.com/collections/all", "collection"),
        _u("https://x.com/collections/sale", "collection"),
        _u("https://x.com/collections/extra", "collection"),
        _u("https://x.com/pages/faq", "content"),
        _u("https://x.com/pages/contact", "content"),
        _u("https://x.com/blogs/news/post", "blog"),
        _u("https://x.com/policies/refund-policy", "policy"),
        _u("https://x.com/some-other", "other"),
    ]


def test_selection_spread_and_quotas():
    sel = select_representative(_sample_set(), max_pages=15)
    types = [d.page_type for d in sel]
    assert "homepage" in types
    assert "cart" in types
    assert "product" in types
    assert "collection" in types
    assert "content" in types
    assert types.count("product") <= 4
    assert types.count("collection") <= 2
    # 'other' has a zero quota and must be excluded.
    assert "other" not in types


def test_selection_is_deterministic_under_shuffle():
    data = _sample_set()
    rng = random.Random(42)
    shuffled = data[:]
    rng.shuffle(shuffled)
    a = [d.url for d in select_representative(data, max_pages=15)]
    b = [d.url for d in select_representative(shuffled, max_pages=15)]
    assert a == b


def test_selection_dedupes_www_variants():
    data = [
        _u("https://x.com/", "homepage", "seed"),
        _u("https://www.x.com/", "homepage", "nav"),
    ]
    sel = select_representative(data, max_pages=15)
    assert len([d for d in sel if d.page_type == "homepage"]) == 1


# --------------------------------------------------------------------------- #
# SSRF guard
# --------------------------------------------------------------------------- #
def _public_dns(monkeypatch, ip="93.184.216.34"):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, a[1] or 443))
        ],
    )


def test_http_get_fails_soft_for_non_http_and_local_targets():
    for url in (
        "file:///etc/passwd",
        "http://localhost/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:169.254.169.254]/",
    ):
        status, body, ctype, error = http_get(url)
        assert status is None
        assert body is None
        assert ctype == ""
        assert error and error.startswith("UnsafeFetchURL:")


def test_validate_fetch_url_blocks_dns_to_private_ip(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.10", 443))
        ],
    )

    with pytest.raises(UnsafeFetchURL):
        validate_fetch_url("https://store.example.com/")


def test_validate_fetch_url_allows_public_dns(monkeypatch):
    _public_dns(monkeypatch)

    assert validate_fetch_url("https://store.example.com/") == "https://store.example.com/"


def test_redirect_handler_revalidates_redirect_target(monkeypatch):
    _public_dns(monkeypatch)
    handler = _SafeRedirectHandler()
    req = urllib.request.Request("https://store.example.com/")

    with pytest.raises(UnsafeFetchURL):
        handler.redirect_request(
            req,
            None,
            302,
            "Found",
            {},
            "http://169.254.169.254/latest/meta-data/",
        )


def test_validate_fetch_url_blocks_ipv4_mapped_ipv6_from_dns(monkeypatch):
    for mapped in ("::ffff:127.0.0.1", "::ffff:10.0.0.10", "::ffff:169.254.169.254"):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *a, _ip=mapped, **k: [
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (_ip, 443, 0, 0))
            ],
        )
        with pytest.raises(UnsafeFetchURL):
            validate_fetch_url("https://store.example.com/")


def test_validate_fetch_url_allows_ipv4_mapped_public_address():
    assert validate_fetch_url("http://[::ffff:93.184.216.34]/") == "http://[::ffff:93.184.216.34]/"



def test_validate_fetch_url_blocks_non_global_and_embedded_ipv4(monkeypatch):
    # 100.64.0.0/10 shared space (Alibaba Cloud metadata) is not is_private
    # but is not globally routable; 6to4 can embed loopback/metadata IPv4.
    for url in (
        "http://100.100.100.200/latest/meta-data/",
        "http://[2002:a9fe:a9fe::1]/",
        "http://[2002:7f00:1::1]/",
    ):
        with pytest.raises(UnsafeFetchURL):
            validate_fetch_url(url)

    _public_dns(monkeypatch, ip="100.100.100.200")
    with pytest.raises(UnsafeFetchURL):
        validate_fetch_url("http://metadata.example.com/")


def test_validate_fetch_url_allows_public_ipv6():
    assert validate_fetch_url("http://[2606:4700::1111]/") == "http://[2606:4700::1111]/"


def test_screenshot_never_navigates_to_unsafe_target(monkeypatch, tmp_path):
    import types

    from harness import crawl

    visited = []

    class _Page:
        def goto(self, url, **k):
            visited.append(url)

        def screenshot(self, **k):
            pass

    class _PW:
        def __enter__(self):
            browser = types.SimpleNamespace(new_page=_Page, close=lambda: None)
            return types.SimpleNamespace(
                chromium=types.SimpleNamespace(launch=lambda: browser)
            )

        def __exit__(self, *a):
            return False

    fake = types.ModuleType("playwright.sync_api")
    fake.sync_playwright = _PW
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    monkeypatch.setenv("STOREFRONT_AUDIT_SCREENSHOTS", "1")

    shot = str(tmp_path / "s.png")
    assert crawl._capture_screenshot("http://169.254.169.254/", shot) is False
    assert visited == []

    _public_dns(monkeypatch)
    assert crawl._capture_screenshot("https://store.example.com/", shot) is True
    assert visited == ["https://store.example.com/"]
