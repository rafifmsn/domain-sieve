"""Tests for crawler asset blocking, DoH toggle, profile blockpages, per-IP caps, and Markdown."""

from __future__ import annotations

import asyncio

import httpx

from sieve.crawler import (
    IpConcurrencyLimiter,
    build_browser_args,
    build_pruned_markdown,
    extract_outbound_links,
    is_blockpage,
    is_dead_or_parked_page,
    prefilter_live_targets,
    resolve_host_ips,
    should_abort_resource,
)
from sieve.profile import load_profile
from sieve.store import UrlRecord


def test_asset_blocking_and_doh_browser_args() -> None:
    assert should_abort_resource("image") is True
    assert should_abort_resource("media") is True
    assert should_abort_resource("font") is True
    assert should_abort_resource("stylesheet") is True
    assert should_abort_resource("document") is False
    assert should_abort_resource("script") is False

    isp_args = build_browser_args(doh_enabled=False)
    assert "--disable-gpu" in isp_args
    assert not any("dns-over-https" in a for a in isp_args)

    doh_args = build_browser_args(doh_enabled=True)
    assert "--disable-gpu" in doh_args
    assert any("1.1.1.1" in a for a in doh_args)


def test_profile_driven_blockpage_detection() -> None:
    prof_default = load_profile("default")
    prof_id = load_profile("id")

    # Default global profile has no regional blockpage rules
    assert is_blockpage("https://internetpositif.uzone.id/", "", "", prof_default) is False
    # Regional `id` profile catches ISP blockpages
    assert is_blockpage("https://internetpositif.uzone.id/", "", "", prof_id) is True
    assert (
        is_blockpage(
            "https://example.com",
            "Situs Ini Diblokir",
            "Konten diblokir oleh Komdigi sesuai peraturan.",
            prof_id,
        )
        is True
    )
    assert (
        is_blockpage(
            "https://example.org",
            "Example Store",
            "Legitimate retail storefront.",
            prof_id,
        )
        is False
    )


def test_dead_or_parked_page_detection() -> None:
    assert is_dead_or_parked_page("", "") is True
    assert is_dead_or_parked_page("Redirecting...", "Redirecting...") is True
    assert (
        is_dead_or_parked_page(
            "example.com is for sale",
            "This domain name is parked free courtesy of Sedo Domain Parking.",
        )
        is True
    )
    assert (
        is_dead_or_parked_page(
            "Dominio en venta",
            "Este dominio está a la venta. Contacte al propietario para comprar este dominio.",
        )
        is True
    )
    assert (
        is_dead_or_parked_page(
            "RoyalSpin Casino",
            "# RoyalSpin Casino\nPlay 2,000+ real money slot machines, blackjack, and live roulette.",
        )
        is False
    )


def test_pruned_markdown_and_outbound_links() -> None:
    md = build_pruned_markdown(
        title="RoyalSpin Casino",
        meta_description="Instant crypto deposits",
        raw_markdown="# Lobby\n## Promotions\n" + ("Play live tables " * 200),
        max_body_chars=1500,
    )
    assert md.startswith("# RoyalSpin Casino")
    assert "Description: Instant crypto deposits" in md
    assert "## Promotions" in md
    assert len(md) < 2000

    links = extract_outbound_links(
        base_url="https://royalspin.bet",
        crawl4ai_links={"external": [{"href": "https://mirror88.vip/signup"}], "internal": [{"href": "/promo"}]},
    )
    assert "https://mirror88.vip/signup" in links
    assert "https://royalspin.bet/promo" in links


def test_doh_resolver_and_sinkhole_prefilter(monkeypatch) -> None:
    prof_id = load_profile("id")

    def doh_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "1.1.1.1"
        return httpx.Response(200, json={"Answer": [{"type": 1, "data": "93.184.216.34"}]})

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(doh_handler)) as client:
            ips = await resolve_host_ips("live.xyz", doh_enabled=True, doh_client=client)
            assert ips == ["93.184.216.34"]

        async def fake_resolve(host: str, **_: object) -> list[str]:
            if host == "blocked.xyz":
                return ["36.86.63.185"]
            if host == "nx.xyz":
                return []
            return ["93.184.216.34"]

        async def fake_tcp(ip: str, **_: object) -> bool:
            return ip == "93.184.216.34"

        monkeypatch.setattr("sieve.crawler.resolve_host_ips", fake_resolve)
        monkeypatch.setattr("sieve.crawler.check_tcp_liveness", fake_tcp)

        recs = [
            UrlRecord("live.xyz", "h1", "https://live.xyz", "seed", "queued", 0, None, None, None, None, None, None, None, "t", None, None),
            UrlRecord("blocked.xyz", "h2", "https://blocked.xyz", "seed", "queued", 0, None, None, None, None, None, None, None, "t", None, None),
            UrlRecord("nx.xyz", "h3", "https://nx.xyz", "seed", "queued", 0, None, None, None, None, None, None, None, "t", None, None),
        ]
        live, dead = await prefilter_live_targets(recs, sinkhole_ips=prof_id.sinkhole_ips)
        assert len(live) == 1
        assert live[0].record.canonical_key == "live.xyz"
        assert live[0].ip == "93.184.216.34"
        assert dict(dead) == {"blocked.xyz": "sinkholed", "nx.xyz": "nxdomain"}

    asyncio.run(_run())


def test_per_ip_concurrency_limiter_caps_active_tabs() -> None:
    limiter = IpConcurrencyLimiter(per_ip=2)
    active = 0
    peak = 0

    async def _worker() -> None:
        nonlocal active, peak
        async with limiter.hold("203.0.113.10"):
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1

    async def _run() -> None:
        await asyncio.gather(*(_worker() for _ in range(6)))

    asyncio.run(_run())
    assert peak == 2
    assert limiter.active_ips() == 0
