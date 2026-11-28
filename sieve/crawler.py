"""Async DNS/TCP liveness pre-filter and single-browser Crawl4AI rendering pool with per-IP limits."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import aiodns
import httpx
import psutil

from sieve.profile import SieveProfile, load_profile
from sieve.store import UrlRecord

logger = logging.getLogger(__name__)

BLOCKED_RESOURCE_TYPES = frozenset({"image", "media", "font", "stylesheet"})
DOH_ENDPOINT = "https://1.1.1.1/dns-query"

_HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)
_META_DESC_RE = re.compile(
    r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^#{1,3}\s+.+$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class LiveTarget:
    """A queued URL that passed DNS/TCP liveness, carrying the origin IP used for per-IP limits."""

    record: UrlRecord
    ip: str


@dataclass(frozen=True, slots=True)
class CrawlOutcome:
    """Normalized Crawl4AI extraction result for a single URL."""

    canonical_key: str
    canonical_hash: str
    raw_url: str
    source: str
    status: str  # crawled | dead | blocked | error
    http_status: int | None
    headers: dict[str, str]
    title: str
    markdown: str
    outbound_links: list[str]
    latency_ms: float
    error_message: str = ""


def is_dead_or_parked_page(title: str, markdown: str, profile: SieveProfile | None = None, min_chars: int = 60) -> bool:
    """Filter empty shells, redirect stubs, error pages, and multilingual registrar parking pages."""
    prof = profile or load_profile()
    stripped = markdown.strip()
    if len(stripped) < min_chars or title.strip().lower() in prof.stub_titles:
        return True
    combined = f"{title}\n{stripped[:1000]}".lower()
    return any(marker in combined for marker in prof.parked_markers)


def is_blockpage(url: str, title: str, content: str, profile: SieveProfile | None = None) -> bool:
    """Detect resolver/ISP block-page redirects or interstitials declared by the active profile."""
    prof = profile or load_profile()
    lower_url = url.lower()
    if any(host in lower_url for host in prof.blockpage_hosts):
        return True
    if not prof.blockpage_text_markers:
        return False
    combined = f"{title}\n{content[:2000]}".lower()
    return any(marker in combined for marker in prof.blockpage_text_markers)


def build_pruned_markdown(*, title: str, meta_description: str, raw_markdown: str, max_body_chars: int = 1500) -> str:
    """Assemble compact Markdown: title, meta description, up to 12 headings, and the leading body text."""
    sections: list[str] = []
    if title.strip():
        sections.append(f"# {title.strip()}")
    if meta_description.strip():
        sections.append(f"Description: {meta_description.strip()}")
    headings = _HEADING_RE.findall(raw_markdown)
    if headings:
        sections.append("\n".join(dict.fromkeys(h.strip() for h in headings[:12])))
    body = re.sub(r"\n{3,}", "\n\n", raw_markdown).strip()
    if body:
        sections.append(body[:max_body_chars])
    return "\n\n".join(sections).strip()


def extract_outbound_links(*, base_url: str, crawl4ai_links: dict[str, Any] | None, html: str = "") -> list[str]:
    """Collect deduplicated absolute HTTP(S) links from Crawl4AI link buckets or raw HTML."""
    raw_hrefs: list[str] = []
    if isinstance(crawl4ai_links, dict):
        for bucket in ("external", "internal"):
            for entry in crawl4ai_links.get(bucket) or []:
                href = entry.get("href") if isinstance(entry, dict) else str(entry)
                if href:
                    raw_hrefs.append(str(href))
    if not raw_hrefs and html:
        raw_hrefs.extend(_HREF_RE.findall(html))
    resolved = (urljoin(base_url, href.strip()) for href in raw_hrefs)
    return list(dict.fromkeys(u for u in resolved if u.startswith(("http://", "https://"))))


async def resolve_host_ips(
    host: str,
    *,
    doh_enabled: bool = False,
    timeout_s: float = 3.0,
    doh_client: httpx.AsyncClient | None = None,
) -> list[str]:
    """Resolve IPv4 A records via the system resolver or Cloudflare DoH (1.1.1.1)."""
    if doh_enabled:
        owns_client = doh_client is None
        client = doh_client or httpx.AsyncClient(timeout=timeout_s)
        try:
            resp = await client.get(
                DOH_ENDPOINT,
                params={"name": host, "type": "A"},
                headers={"accept": "application/dns-json"},
            )
            resp.raise_for_status()
            answers = resp.json().get("Answer") or []
            return [str(a["data"]) for a in answers if a.get("type") == 1 and a.get("data")]
        except (httpx.HTTPError, ValueError, KeyError):
            return []
        finally:
            if owns_client:
                await client.aclose()

    try:
        records = await aiodns.DNSResolver(timeout=timeout_s).query(host, "A")
        return [str(rec.host) for rec in records if getattr(rec, "host", None)]
    except aiodns.error.DNSError:
        return []


async def _probe_tcp_port(ip: str, port: int, timeout_s: float) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=timeout_s)
        writer.close()
        await writer.wait_closed()
        return True
    except (OSError, TimeoutError):
        return False


async def check_tcp_liveness(ip: str, *, ports: Sequence[int] = (443, 80), timeout_s: float = 1.5) -> bool:
    """Return True as soon as the IP accepts a TCP connection on any of the given ports."""
    tasks = [asyncio.create_task(_probe_tcp_port(ip, port, timeout_s)) for port in ports]
    try:
        for done in asyncio.as_completed(tasks):
            if await done:
                return True
        return False
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def prefilter_live_targets(
    records: Sequence[UrlRecord],
    *,
    sinkhole_ips: frozenset[str] = frozenset(),
    doh_enabled: bool = False,
    concurrency: int = 100,
    timeout_s: float = 3.0,
) -> tuple[list[LiveTarget], list[tuple[str, str]]]:
    """Concurrent DNS + sinkhole + TCP liveness before any browser tab is spent.

    Returns live targets (with origin IP) and `(canonical_key, reason)` pairs where reason is
    `nxdomain`, `sinkholed`, or `tcp_unreachable`.
    """
    sem = asyncio.Semaphore(concurrency)
    doh_client = httpx.AsyncClient(timeout=timeout_s) if doh_enabled else None

    async def _probe(rec: UrlRecord) -> tuple[UrlRecord, str | None, str]:
        host = rec.canonical_key.split("/", 1)[0]
        async with sem:
            ips = await resolve_host_ips(host, doh_enabled=doh_enabled, timeout_s=timeout_s, doh_client=doh_client)
            if not ips:
                return rec, "nxdomain", ""
            if any(ip in sinkhole_ips for ip in ips):
                return rec, "sinkholed", ""
            if not await check_tcp_liveness(ips[0], timeout_s=min(timeout_s, 2.5)):
                return rec, "tcp_unreachable", ""
            return rec, None, ips[0]

    try:
        outcomes = await asyncio.gather(*(_probe(r) for r in records))
    finally:
        if doh_client is not None:
            await doh_client.aclose()

    live = [LiveTarget(rec, ip) for rec, reason, ip in outcomes if reason is None]
    dead = [(rec.canonical_key, reason) for rec, reason, _ in outcomes if reason is not None]
    return live, dead


def build_browser_args(*, doh_enabled: bool = False) -> list[str]:
    """Chromium launch args (--disable-gpu plus optional Cloudflare DoH resolver flags)."""
    args = ["--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage"]
    if doh_enabled:
        args.extend(
            [
                "--dns-over-https-mode=secure",
                "--dns-over-https-templates=https://1.1.1.1/dns-query{?dns}",
            ]
        )
    return args


def should_abort_resource(resource_type: str) -> bool:
    """True when a Playwright resource type should be aborted to save RAM and bandwidth."""
    return resource_type.lower() in BLOCKED_RESOURCE_TYPES


async def _abort_heavy_assets_route(route: Any) -> None:
    if should_abort_resource(getattr(route.request, "resource_type", "")):
        await route.abort()
    else:
        await route.continue_()


class IpConcurrencyLimiter:
    """Caps concurrent tabs per origin IP; per-IP semaphores are released when idle to bound memory."""

    def __init__(self, per_ip: int = 2) -> None:
        if per_ip < 1:
            raise ValueError("per_ip must be >= 1")
        self.per_ip = per_ip
        self._slots: dict[str, tuple[asyncio.Semaphore, int]] = {}

    def active_ips(self) -> int:
        return len(self._slots)

    @asynccontextmanager
    async def hold(self, ip: str) -> AsyncIterator[None]:
        sem, users = self._slots.get(ip, (asyncio.Semaphore(self.per_ip), 0))
        self._slots[ip] = (sem, users + 1)
        try:
            async with sem:
                yield
        finally:
            sem, users = self._slots[ip]
            if users <= 1:
                del self._slots[ip]
            else:
                self._slots[ip] = (sem, users - 1)


class CrawlPool:
    """Single shared Crawl4AI Chromium pool with asset blocking, RAM gate, and per-IP concurrency caps."""

    def __init__(
        self,
        *,
        profile: SieveProfile | None = None,
        doh_enabled: bool = False,
        concurrency: int = 14,
        per_ip_concurrency: int = 2,
        memory_threshold_pct: float = 70.0,
        page_timeout_ms: int = 12000,
        max_pages_before_recycle: int = 300,
    ) -> None:
        self.profile = profile or load_profile()
        self.doh_enabled = doh_enabled
        self.concurrency = concurrency
        self.memory_threshold_pct = memory_threshold_pct
        self.page_timeout_ms = page_timeout_ms
        self.max_pages_before_recycle = max_pages_before_recycle
        self._crawler: Any = None
        self._dispatcher: Any = None
        self._run_config: Any = None
        self._sem = asyncio.Semaphore(concurrency)
        self._ip_limiter = IpConcurrencyLimiter(per_ip_concurrency)

    async def __aenter__(self) -> CrawlPool:
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
        from crawl4ai.async_dispatcher import MemoryAdaptiveDispatcher

        browser_cfg = BrowserConfig(
            headless=True,
            extra_args=build_browser_args(doh_enabled=self.doh_enabled),
            memory_saving_mode=True,
            max_pages_before_recycle=self.max_pages_before_recycle,
            verbose=False,
        )
        self._run_config = CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            page_timeout=self.page_timeout_ms,
            wait_until="domcontentloaded",
            exclude_all_images=True,
            verbose=False,
        )
        self._dispatcher = MemoryAdaptiveDispatcher(
            memory_threshold_percent=self.memory_threshold_pct,
            max_session_permit=self.concurrency,
        )
        self._crawler = AsyncWebCrawler(config=browser_cfg)
        await self._crawler.__aenter__()

        async def _on_page_context_created(page: Any, context: Any = None, **_: Any) -> Any:
            await page.route("**/*", _abort_heavy_assets_route)
            return page

        strategy = getattr(self._crawler, "crawler_strategy", None)
        if strategy is not None and hasattr(strategy, "set_hook"):
            strategy.set_hook("on_page_context_created", _on_page_context_created)
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._crawler is not None:
            await self._crawler.__aexit__(*args)
            self._crawler = None

    @staticmethod
    def _outcome(rec: UrlRecord, status: str, latency_ms: float, **fields: Any) -> CrawlOutcome:
        return CrawlOutcome(
            canonical_key=rec.canonical_key,
            canonical_hash=rec.canonical_hash,
            raw_url=rec.raw_url,
            source=rec.source,
            status=status,
            http_status=fields.get("http_status"),
            headers=fields.get("headers", {}),
            title=fields.get("title", ""),
            markdown=fields.get("markdown", ""),
            outbound_links=fields.get("outbound_links", []),
            latency_ms=round(latency_ms, 2),
            error_message=fields.get("error_message", ""),
        )

    def _parse_crawl_result(self, rec: UrlRecord, res: Any, latency_ms: float) -> CrawlOutcome:
        http_status = getattr(res, "status_code", None)
        if not getattr(res, "success", False):
            return self._outcome(
                rec, "error", latency_ms, http_status=http_status,
                error_message=str(getattr(res, "error_message", "crawl failed")),
            )

        html = str(getattr(res, "html", "") or "")
        raw_md = str(getattr(res, "markdown", "") or "")
        metadata = getattr(res, "metadata", None) or {}
        title = str(metadata.get("title", "") or "")
        meta_desc = str(metadata.get("description", "") or "")
        if not meta_desc and html and (match := _META_DESC_RE.search(html)):
            meta_desc = match.group(1)
        final_url = str(getattr(res, "redirected_url", None) or getattr(res, "url", rec.raw_url))
        headers = {str(k): str(v) for k, v in (getattr(res, "response_headers", None) or {}).items()}
        base = {"http_status": http_status, "headers": headers, "title": title}

        if http_status is not None and int(http_status) >= 400:
            return self._outcome(rec, "dead", latency_ms, **base)
        if is_blockpage(final_url, title, raw_md or html, self.profile):
            return self._outcome(rec, "blocked", latency_ms, **base)
        pruned = build_pruned_markdown(title=title, meta_description=meta_desc, raw_markdown=raw_md)
        if is_dead_or_parked_page(title, pruned, self.profile):
            return self._outcome(rec, "dead", latency_ms, **base)
        links = extract_outbound_links(base_url=final_url, crawl4ai_links=getattr(res, "links", None), html=html)
        return self._outcome(rec, "crawled", latency_ms, markdown=pruned, outbound_links=links, **base)

    async def crawl_one(self, target: LiveTarget) -> CrawlOutcome:
        """Render one live URL, waiting for its origin-IP slot before taking a browser tab."""
        if self._crawler is None:
            raise RuntimeError("CrawlPool must be entered with async with")
        rec = target.record
        async with self._ip_limiter.hold(target.ip):
            while psutil.virtual_memory().percent >= self.memory_threshold_pct:
                await asyncio.sleep(0.5)
            async with self._sem:
                t0 = time.perf_counter()
                try:
                    container = await self._crawler.arun(url=rec.raw_url, config=self._run_config)
                    res = container[0] if isinstance(container, (list, tuple)) else container
                    return self._parse_crawl_result(rec, res, (time.perf_counter() - t0) * 1000.0)
                except Exception as exc:
                    return self._outcome(
                        rec, "error", (time.perf_counter() - t0) * 1000.0, error_message=str(exc)
                    )
