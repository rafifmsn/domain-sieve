"""Discovery: Static/Tiled and RFC 6962 CT logs, CertStream, NRD/seed files, ring links, and SAN clusters."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import logging
import random
import re
import struct
import time
from array import array
from bisect import bisect_left
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx
import websockets
from cryptography import x509

from sieve.canon import validate_and_canonicalize
from sieve.profile import SieveProfile, load_profile
from sieve.store import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_NORMAL, Candidate, SieveStore

logger = logging.getLogger(__name__)

CT_LOG_LIST_URL = "https://www.gstatic.com/ct/log_list/v3/log_list.json"
DEFAULT_RFC6962_LOGS = (
    "https://ct.cloudflare.com/logs/nimbus2026/",
    "https://ct.cloudflare.com/logs/nimbus2027/",
)
TILE_WIDTH = 256
USER_AGENT = "domain-sieve/0.2 (CT monitor)"

_DIGIT_MIX_RE = re.compile(r"(?:[a-z]+\d{2,}|\d{2,}[a-z]+)")
_PARKING_SUBDOMAIN_RE = re.compile(r"^ww\d+\.")
_ASSET_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|gif|webp|svg|ico|css|js|mjs|woff2?|ttf|eot|mp4|webm|pdf|zip|rss|atom|xml)$",
    re.IGNORECASE,
)
_SHORT_SLDS = frozenset(
    {"co", "com", "net", "org", "gov", "edu", "ac", "go", "or", "ne", "gob", "nic", "mil", "sch", "biz", "info"}
)


def registrable_domain(host: str) -> str:
    """Approximate eTLD+1 (handles `example.co.uk`-style suffixes) without a Public Suffix List."""
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SHORT_SLDS:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _strip_www(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def clean_hostname(raw: str) -> str | None:
    """Normalize a SAN/CN/list entry to a lowercase hostname, or None if it is not a plain hostname."""
    host = raw.strip().lower().rstrip(".")
    if host.startswith("*."):
        host = host[2:]
    if not host or len(host) > 253 or "." not in host or any(ch in host for ch in ":/@ \t*"):
        return None
    return host


def _host_from_candidate(raw: str) -> str | None:
    if "://" in raw or "/" in raw:
        canon = validate_and_canonicalize(raw)
        return canon.host if canon else None
    return clean_hostname(raw)


def _suffixes(host: str) -> Iterable[str]:
    labels = host.split(".")
    for i in range(len(labels) - 1):
        yield ".".join(labels[i:])


def is_benign_platform(host: str, profile: SieveProfile) -> bool:
    """True for allowlisted platform roots (any suffix match) and institutional TLD suffixes."""
    if host.endswith(profile.benign_tld_suffixes):
        return True
    return any(suffix in profile.benign_root_domains for suffix in _suffixes(host))


def passes_structural_filters(host: str, profile: SieveProfile) -> bool:
    """Reject allowlisted platforms, registrar parking hosts, and mail/cPanel infrastructure labels."""
    if is_benign_platform(host, profile) or _PARKING_SUBDOMAIN_RE.match(host):
        return False
    labels = _strip_www(host).split(".")
    return not (len(labels) > 2 and labels[0] in profile.infra_subdomains)


def matches_lexical_signals(host: str, profile: SieveProfile) -> bool:
    """Language-agnostic hostname signals: risky TLDs, multilingual tokens, IDN labels, digit mixing."""
    bare = _strip_www(host)
    first_label = bare.split(".", 1)[0]
    return bool(
        bare.rsplit(".", 1)[-1] in profile.suspicious_tlds
        or profile.suspect_tokens_re.search(bare)
        or profile.bounded_tokens_re.search(bare)
        or any(label.startswith("xn--") for label in bare.split("."))
        or _DIGIT_MIX_RE.search(first_label)
        or (first_label.count("-") >= 2 and any(ch.isdigit() for ch in first_label))
    )


def is_suspect_domain(domain: str, profile: SieveProfile | None = None) -> bool:
    """High-recall, zero-network Stage 1 check for CT SANs, NRD dumps, and keyword sweeps."""
    prof = profile or load_profile()
    host = _host_from_candidate(domain)
    return bool(
        host
        and passes_structural_filters(host, prof)
        and matches_lexical_signals(host, prof)
        and validate_and_canonicalize(host) is not None
    )


class TrancoIndex:
    """Tranco rank tiers stored as sorted 64-bit BLAKE2b hashes (about 8 MB per million domains)."""

    DROP = "drop"
    DEMOTE = "demote"
    UNRANKED = "unranked"

    def __init__(self, drop_hashes: array, demote_hashes: array) -> None:
        self._drop = drop_hashes
        self._demote = demote_hashes

    def __len__(self) -> int:
        return len(self._drop) + len(self._demote)

    @staticmethod
    def _hash(domain: str) -> int:
        return int.from_bytes(hashlib.blake2b(domain.encode("utf-8"), digest_size=8).digest(), "big")

    @staticmethod
    def _contains(arr: array, value: int) -> bool:
        idx = bisect_left(arr, value)
        return idx < len(arr) and arr[idx] == value

    @classmethod
    def from_domains(
        cls, ranked: Iterable[tuple[int, str]], *, drop_top: int = 50_000, demote_top: int = 1_000_000
    ) -> TrancoIndex:
        drop: list[int] = []
        demote: list[int] = []
        for rank, domain in ranked:
            if rank > demote_top:
                continue
            (drop if rank <= drop_top else demote).append(cls._hash(_strip_www(domain.strip().lower().rstrip("."))))
        return cls(array("Q", sorted(drop)), array("Q", sorted(demote)))

    @classmethod
    def from_csv(cls, path: Path, *, drop_top: int = 50_000, demote_top: int = 1_000_000) -> TrancoIndex:
        """Load a Tranco `rank,domain` CSV (or a plain one-domain-per-line list ranked by line order)."""

        def _rows() -> Iterable[tuple[int, str]]:
            with path.open("r", encoding="utf-8", errors="ignore") as fh:
                for line_no, line in enumerate(fh, start=1):
                    rank_str, sep, domain = line.strip().partition(",")
                    if not sep:
                        domain, rank_str = rank_str, ""
                    if domain:
                        yield (int(rank_str) if rank_str.isdigit() else line_no), domain

        return cls.from_domains(_rows(), drop_top=drop_top, demote_top=demote_top)

    def tier(self, host: str, *, paas_exempt_roots: frozenset[str] = frozenset()) -> str:
        """Rank tier for a hostname; subdomains of shared PaaS roots only match on their exact host."""
        for depth, suffix in enumerate(_suffixes(_strip_www(host))):
            if depth > 0 and suffix in paas_exempt_roots:
                return self.UNRANKED
            hashed = self._hash(suffix)
            if self._contains(self._drop, hashed):
                return self.DROP
            if self._contains(self._demote, hashed):
                return self.DEMOTE
        return self.UNRANKED


@dataclass
class DomainGate:
    """Zero-network admission gate mapping a discovered hostname to a queue priority (or None to drop)."""

    profile: SieveProfile
    tranco: TrancoIndex | None = None
    stats: Counter[str] = field(default_factory=Counter)

    def _rank(self, host: str, admitted_priority: int) -> int | None:
        if self.tranco is not None:
            tier = self.tranco.tier(host, paas_exempt_roots=self.profile.paas_exempt_roots)
            if tier == TrancoIndex.DROP:
                self.stats["tranco_dropped"] += 1
                return None
            if tier == TrancoIndex.DEMOTE:
                self.stats["tranco_demoted"] += 1
                return PRIORITY_LOW
        self.stats["admitted"] += 1
        return admitted_priority

    def admit(self, raw: str) -> int | None:
        """Full Stage 1 for passively discovered names: structure, lexical signals, then rank tiers."""
        host = _host_from_candidate(raw)
        if host is None or validate_and_canonicalize(host) is None:
            self.stats["invalid"] += 1
            return None
        if not passes_structural_filters(host, self.profile):
            self.stats["structural_rejected"] += 1
            return None
        if not matches_lexical_signals(host, self.profile):
            self.stats["lexical_rejected"] += 1
            return None
        return self._rank(host, PRIORITY_NORMAL)

    def admit_sibling(self, raw: str) -> int | None:
        """Admission for SAN siblings of a confirmed hit: skip lexical signals, keep allowlists and rank drop."""
        host = _host_from_candidate(raw)
        if host is None or validate_and_canonicalize(host) is None:
            return None
        if not passes_structural_filters(host, self.profile):
            return None
        return self._rank(host, PRIORITY_HIGH)


class SanClusterIndex:
    """Bounded TTL index of focused SAN certificates, used to promote siblings of confirmed hits.

    Certificates with more than `max_sans` names or `max_apexes` registrable domains are treated as
    multi-tenant (CDN, shared hosting) and never indexed, so one hit cannot flood the crawl queue.
    """

    def __init__(
        self,
        *,
        max_hosts: int = 100_000,
        max_sans: int = 20,
        max_apexes: int = 10,
        per_apex_cap: int = 2,
        ttl_s: float = 48 * 3600,
        max_promotions_per_min: int = 120,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_hosts = max_hosts
        self.max_sans = max_sans
        self.max_apexes = max_apexes
        self.per_apex_cap = per_apex_cap
        self.ttl_s = ttl_s
        self.rate_per_s = max_promotions_per_min / 60.0
        self.capacity = float(max_promotions_per_min)
        self._clock = clock
        self._tokens = self.capacity
        self._refilled_at = clock()
        self._clusters: OrderedDict[str, tuple[tuple[str, ...], float]] = OrderedDict()
        self.stats: Counter[str] = Counter()

    def __len__(self) -> int:
        return len(self._clusters)

    def register(self, hosts: Iterable[str]) -> bool:
        by_key: dict[str, str] = {}
        for raw in hosts:
            host = clean_hostname(raw)
            if host:
                by_key.setdefault(_strip_www(host), host)
        cluster = tuple(by_key.values())
        if len(cluster) < 2:
            return False
        if len(cluster) > self.max_sans or len({registrable_domain(k) for k in by_key}) > self.max_apexes:
            self.stats["multi_tenant_skipped"] += 1
            return False
        expires = self._clock() + self.ttl_s
        for key in by_key:
            self._clusters[key] = (cluster, expires)
            self._clusters.move_to_end(key)
        while len(self._clusters) > self.max_hosts:
            self._clusters.popitem(last=False)
        self.stats["clusters_indexed"] += 1
        return True

    def _take_budget(self, wanted: int) -> int:
        now = self._clock()
        self._tokens = min(self.capacity, self._tokens + (now - self._refilled_at) * self.rate_per_s)
        self._refilled_at = now
        granted = min(wanted, int(self._tokens))
        self._tokens -= granted
        return granted

    def take_siblings(self, host: str) -> list[str]:
        """Pop the cluster containing `host` and return rate-limited siblings (at most per_apex_cap per apex)."""
        cleaned = clean_hostname(host)
        entry = self._clusters.pop(_strip_www(cleaned), None) if cleaned else None
        if entry is None:
            return []
        cluster, expires = entry
        for sib in cluster:
            self._clusters.pop(_strip_www(sib), None)
        if expires < self._clock():
            self.stats["expired"] += 1
            return []
        per_apex: Counter[str] = Counter()
        siblings: list[str] = []
        for sib in cluster:
            if _strip_www(sib) == _strip_www(cleaned or ""):
                continue
            apex = registrable_domain(_strip_www(sib))
            if per_apex[apex] < self.per_apex_cap:
                per_apex[apex] += 1
                siblings.append(sib)
        granted = self._take_budget(len(siblings))
        self.stats["promoted"] += granted
        self.stats["budget_deferred"] += len(siblings) - granted
        return siblings[:granted]


def ingest_host_groups(
    store: SieveStore,
    host_groups: Iterable[Sequence[str]],
    *,
    source: str,
    gate: DomainGate,
    san_index: SanClusterIndex | None = None,
) -> tuple[int, int]:
    """Gate each certificate's names, enqueue admitted hosts, and index SAN clusters that had a suspect."""
    candidates: list[Candidate] = []
    for hosts in host_groups:
        admitted_any = False
        for host in hosts:
            priority = gate.admit(host)
            if priority is not None:
                candidates.append((f"https://{host}", source, priority))
                admitted_any = True
        if admitted_any and san_index is not None:
            san_index.register(hosts)
    return store.enqueue_many(candidates) if candidates else (0, 0)


def extract_ring_candidates(
    *,
    source_category: str,
    source_host: str,
    outbound_links: Iterable[str],
    profile: SieveProfile | None = None,
    hop_depth: int = 0,
    max_hop_depth: int = 2,
    max_links: int = 15,
) -> list[str]:
    """Select cross-domain outbound links from confirmed illegal pages for bounded ring crawling."""
    prof = profile or load_profile()
    if source_category not in prof.illegal_categories or hop_depth >= max_hop_depth:
        return []
    accepted: list[str] = []
    seen: set[str] = set()
    for link in outbound_links:
        if not link or _ASSET_EXT_RE.search(link.split("?", 1)[0]):
            continue
        canon = validate_and_canonicalize(link)
        if canon is None or canon.host == source_host or canon.canonical_key in seen:
            continue
        if is_benign_platform(canon.host, prof):
            continue
        seen.add(canon.canonical_key)
        accepted.append(canon.fetch_url)
        if len(accepted) >= max_links:
            break
    return accepted


def generate_dnstwist_candidates(domain: str, max_variants: int = 40) -> list[str]:
    """Generate typo, homoglyph, and TLD-swap permutations of a confirmed illegal domain via dnstwist."""
    canon = validate_and_canonicalize(domain)
    if canon is None:
        return []
    import dnstwist

    fuzzer = dnstwist.Fuzzer(canon.host)
    fuzzer.generate()
    variants: list[str] = []
    for entry in fuzzer.domains:
        cand = str(entry.get("domain", "")).strip().lower()
        if cand and cand != canon.host and validate_and_canonicalize(cand) is not None:
            variants.append(f"https://{cand}")
            if len(variants) >= max_variants:
                break
    return variants


async def fetch_crtsh_candidates(
    keyword: str,
    *,
    gate: DomainGate,
    limit: int = 200,
    timeout_s: float = 20.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[Candidate]:
    """Query historical CT names from crt.sh for a keyword pattern and gate them."""
    async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
        resp = await client.get("https://crt.sh/", params={"q": f"%{keyword}%", "output": "json"})
        resp.raise_for_status()
        rows = resp.json()

    results: list[Candidate] = []
    seen: set[str] = set()
    for row in rows:
        for line in str(row.get("name_value", "")).splitlines():
            host = clean_hostname(line)
            if not host or host in seen:
                continue
            seen.add(host)
            priority = gate.admit(host)
            if priority is not None:
                results.append((f"https://{host}", "crtsh", priority))
                if len(results) >= limit:
                    return results
    return results


def ingest_list_file(
    path: Path,
    store: SieveStore,
    *,
    source: str,
    gate: DomainGate | None = None,
    cursor_name: str | None = None,
) -> tuple[int, int]:
    """Idempotently ingest a newline-delimited domain/URL list.

    `seed` lists are trusted and bypass the gate; any other source (e.g. `nrd`) is gated.
    """
    cursor = cursor_name or f"{source}:{path.name}"
    cursor_key = f"{path.name}:{path.stat().st_size}"
    if store.get_cursor(cursor) == cursor_key:
        return 0, 0

    candidates: list[Candidate] = []
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        entry = raw_line.strip()
        if not entry or entry.startswith("#"):
            continue
        entry = entry[2:] if entry.startswith("*.") else entry
        if source == "seed" or gate is None:
            candidates.append((entry, source))
            continue
        priority = gate.admit(entry)
        if priority is not None:
            candidates.append((entry, source, priority))

    result = store.enqueue_many(candidates)
    store.set_cursor(cursor, cursor_key)
    return result


def parse_certstream_hosts(message: dict[str, Any]) -> list[str]:
    """Extract cleaned SAN/CN hostnames from a CertStream `certificate_update` message."""
    if message.get("message_type") != "certificate_update":
        return []
    leaf = (message.get("data") or {}).get("leaf_cert") or {}
    names = list(leaf.get("all_domains") or [])
    cn = (leaf.get("subject") or {}).get("CN")
    if cn:
        names.append(str(cn))
    return list(dict.fromkeys(h for h in (clean_hostname(str(n)) for n in names) if h))


async def consume_certstream(
    ws_url: str,
    store: SieveStore,
    *,
    stop_event: asyncio.Event,
    gate: DomainGate,
    san_index: SanClusterIndex | None = None,
    max_messages: int | None = None,
    flush_every: int = 50,
) -> int:
    """Stream a CertStream-compatible WebSocket (e.g. certstream-server-go) into the queue until stopped."""
    total = 0
    seen_msgs = 0
    pending: list[list[str]] = []

    def _flush() -> None:
        nonlocal total
        if pending:
            total += ingest_host_groups(store, pending, source="certstream", gate=gate, san_index=san_index)[0]
            pending.clear()

    while not stop_event.is_set():
        try:
            async with websockets.connect(ws_url, ping_interval=20, ping_timeout=20) as ws:
                while not stop_event.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    except TimeoutError:
                        _flush()
                        continue
                    seen_msgs += 1
                    hosts = parse_certstream_hosts(json.loads(raw))
                    if hosts:
                        pending.append(hosts)
                    if len(pending) >= flush_every:
                        _flush()
                    if max_messages is not None and seen_msgs >= max_messages:
                        stop_event.set()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("CertStream connection error (%s): %s", ws_url, exc)
            if not stop_event.is_set():
                await asyncio.sleep(2.0)
    _flush()
    return total


def hosts_from_der(der: bytes) -> list[str]:
    """Return cleaned DNS SANs (falling back to CN) from a DER certificate or precertificate."""
    try:
        cert = x509.load_der_x509_certificate(der)
        try:
            names = list(cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName))
        except x509.ExtensionNotFound:
            names = []
        if not names:
            names = [str(a.value) for a in cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)]
    except (ValueError, x509.DuplicateExtension, x509.UnsupportedGeneralNameType):
        return []
    return list(dict.fromkeys(h for h in (clean_hostname(n) for n in names) if h))


def parse_rfc6962_entry(entry: dict[str, Any]) -> list[str]:
    """Parse an RFC 6962 `get-entries` item (x509 or precert) into SAN hostnames."""
    try:
        leaf = base64.b64decode(entry["leaf_input"])
        if len(leaf) < 15:
            return []
        entry_type = struct.unpack("!H", leaf[10:12])[0]
        if entry_type == 0:
            der = leaf[15 : 15 + int.from_bytes(leaf[12:15], "big")]
        elif entry_type == 1:
            extra = base64.b64decode(entry["extra_data"])
            der = extra[3 : 3 + int.from_bytes(extra[0:3], "big")]
        else:
            return []
    except (KeyError, ValueError, struct.error):
        return []
    return hosts_from_der(der)


def tile_path(index: int) -> str:
    """Encode a Static CT tile index as path elements (1234067 -> x001/x234/067)."""
    parts = [f"{index % 1000:03d}"]
    index //= 1000
    while index > 0:
        parts.append(f"x{index % 1000:03d}")
        index //= 1000
    return "/".join(reversed(parts))


def parse_checkpoint_size(text: str) -> int:
    """Return the tree size from a signed-note checkpoint (origin line, size line, root hash, ...)."""
    lines = text.splitlines()
    if len(lines) < 2 or not lines[1].strip().isdigit():
        raise ValueError("malformed checkpoint")
    return int(lines[1].strip())


def parse_tile_leaves(data: bytes) -> list[list[str]]:
    """Parse a Static CT data tile (sequence of TileLeaf) into per-certificate SAN host lists."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    out: list[list[str]] = []
    off = 0
    size = len(data)

    def _take(width: int) -> int:
        nonlocal off
        if off + width > size:
            raise ValueError("truncated tile")
        val = int.from_bytes(data[off : off + width], "big")
        off += width
        return val

    def _skip(length: int) -> bytes:
        nonlocal off
        if off + length > size:
            raise ValueError("truncated tile")
        chunk = data[off : off + length]
        off += length
        return chunk

    try:
        while off < size:
            _take(8)
            entry_type = _take(2)
            if entry_type == 0:
                der = _skip(_take(3))
            elif entry_type == 1:
                _skip(32)
                _skip(_take(3))
                der = b""
            else:
                raise ValueError(f"unknown entry type {entry_type}")
            _skip(_take(2))
            if entry_type == 1:
                der = _skip(_take(3))
            _skip(_take(2))
            out.append(hosts_from_der(der))
    except ValueError as exc:
        logger.debug("Stopped tile parse after %d leaves: %s", len(out), exc)
    return out


@dataclass(frozen=True, slots=True)
class CtLog:
    """A CT log endpoint: `rfc6962` (get-sth/get-entries) or `tiled` (Static CT checkpoint/tiles)."""

    url: str
    kind: str = "rfc6962"

    def __post_init__(self) -> None:
        if not self.url.endswith("/"):
            object.__setattr__(self, "url", f"{self.url}/")
        if self.kind not in ("rfc6962", "tiled"):
            raise ValueError(f"Unknown CT log kind: {self.kind}")

    @property
    def cursor_name(self) -> str:
        return f"ctlog:{self.url}" if self.kind == "rfc6962" else f"tiled:{self.url}"


class CtLogThrottled(Exception):
    """Raised on HTTP 429/5xx so the poller can back off that log only."""

    def __init__(self, status: int, retry_after: float | None) -> None:
        super().__init__(f"HTTP {status}")
        self.retry_after = retry_after


@dataclass
class LogHealth:
    """Per-log exponential backoff state honoring Retry-After."""

    failures: int = 0
    cooldown_until: float = 0.0
    base_s: float = 2.0
    cap_s: float = 300.0

    def ready(self, now: float) -> bool:
        return now >= self.cooldown_until

    def succeeded(self) -> None:
        self.failures = 0
        self.cooldown_until = 0.0

    def failed(self, now: float, retry_after: float | None = None) -> float:
        self.failures += 1
        if retry_after is not None:
            delay = min(self.cap_s, retry_after)
        else:
            delay = min(self.cap_s, self.base_s * 2 ** (self.failures - 1)) * random.uniform(1.0, 1.25)
        self.cooldown_until = now + delay
        return delay


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    value = resp.headers.get("retry-after", "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


async def _ct_get(client: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
    resp = await client.get(url, **kwargs)
    if resp.status_code == 429 or resp.status_code >= 500:
        raise CtLogThrottled(resp.status_code, _retry_after_seconds(resp))
    resp.raise_for_status()
    return resp


def _is_current_usable(info: dict[str, Any], now: datetime) -> bool:
    if "usable" not in (info.get("state") or {}):
        return False
    end = (info.get("temporal_interval") or {}).get("end_exclusive")
    if not end:
        return True
    try:
        return datetime.fromisoformat(str(end).replace("Z", "+00:00")) > now
    except ValueError:
        return True


async def _probe_log(client: httpx.AsyncClient, log: CtLog) -> bool:
    try:
        if log.kind == "tiled":
            resp = await _ct_get(client, f"{log.url}checkpoint", timeout=5.0)
            return parse_checkpoint_size(resp.text) > 0
        resp = await _ct_get(client, f"{log.url}ct/v1/get-sth", timeout=5.0)
        return int(resp.json().get("tree_size", 0)) > 0
    except (httpx.HTTPError, CtLogThrottled, ValueError):
        return False


async def discover_ct_logs(
    client: httpx.AsyncClient,
    *,
    max_tiled: int = 4,
    max_rfc6962: int = 2,
    now: datetime | None = None,
) -> list[CtLog]:
    """Resolve currently usable Static/Tiled and RFC 6962 logs from Google's v3 log list, then probe them."""
    current = now or datetime.now(UTC)
    candidates: list[CtLog] = []
    try:
        data = (await _ct_get(client, CT_LOG_LIST_URL, timeout=8.0)).json()
        for operator in data.get("operators", []):
            for info in operator.get("tiled_logs", []):
                if info.get("monitoring_url") and _is_current_usable(info, current):
                    candidates.append(CtLog(str(info["monitoring_url"]), "tiled"))
            for info in operator.get("logs", []):
                if info.get("url") and _is_current_usable(info, current):
                    candidates.append(CtLog(str(info["url"]), "rfc6962"))
    except (httpx.HTTPError, CtLogThrottled, ValueError) as exc:
        logger.warning("CT log list unavailable, using fallback RFC 6962 logs: %s", exc)
    candidates.extend(CtLog(u, "rfc6962") for u in DEFAULT_RFC6962_LOGS)
    unique = list(dict.fromkeys(candidates))

    healthy = await asyncio.gather(*(_probe_log(client, log) for log in unique))
    limits = {"tiled": max_tiled, "rfc6962": max_rfc6962}
    selected: list[CtLog] = []
    for log, ok in zip(unique, healthy, strict=True):
        if ok and limits[log.kind] > 0:
            limits[log.kind] -= 1
            selected.append(log)
    return selected


@dataclass
class _PollContext:
    store: SieveStore
    gate: DomainGate
    san_index: SanClusterIndex | None
    stop_event: asyncio.Event
    backfill_entries: int
    batch_entries: int
    max_queued: int
    on_batch: Callable[[int, int, int, CtLog], None] | None


@dataclass
class _PollResult:
    inserted: int = 0
    scanned: int = 0
    backpressure: bool = False


def _resolve_cursor(store: SieveStore, name: str, tree_size: int, backfill: int, snap_forward: bool) -> int:
    saved = store.get_cursor(name)
    fresh_floor = max(0, tree_size - backfill)
    cur = int(saved) if saved is not None else fresh_floor
    if snap_forward or cur < tree_size - backfill * 4:
        cur = max(cur, fresh_floor)
    return min(cur, tree_size)


def _ingest_batch(ctx: _PollContext, log: CtLog, host_groups: list[list[str]], result: _PollResult) -> None:
    ins, skip = ingest_host_groups(ctx.store, host_groups, source="ctlog", gate=ctx.gate, san_index=ctx.san_index)
    result.inserted += ins
    result.scanned += len(host_groups)
    if ctx.on_batch is not None:
        ctx.on_batch(len(host_groups), ins, skip, log)


async def _poll_rfc6962(client: httpx.AsyncClient, log: CtLog, ctx: _PollContext, snap: bool) -> _PollResult:
    result = _PollResult()
    tree_size = int((await _ct_get(client, f"{log.url}ct/v1/get-sth", timeout=8.0)).json().get("tree_size", 0))
    cur = _resolve_cursor(ctx.store, log.cursor_name, tree_size, ctx.backfill_entries, snap)
    while cur < tree_size and not ctx.stop_event.is_set():
        if ctx.store.count_queued() >= ctx.max_queued:
            result.backpressure = True
            break
        end = min(cur + ctx.batch_entries - 1, tree_size - 1)
        resp = await _ct_get(client, f"{log.url}ct/v1/get-entries", params={"start": cur, "end": end}, timeout=15.0)
        entries = resp.json().get("entries") or []
        if not entries:
            break
        _ingest_batch(ctx, log, [parse_rfc6962_entry(e) for e in entries], result)
        cur += len(entries)
        ctx.store.set_cursor(log.cursor_name, str(cur))
        await asyncio.sleep(0)
    return result


async def _poll_tiled(client: httpx.AsyncClient, log: CtLog, ctx: _PollContext, snap: bool) -> _PollResult:
    result = _PollResult()
    tree_size = parse_checkpoint_size((await _ct_get(client, f"{log.url}checkpoint", timeout=8.0)).text)
    full_tiles = tree_size // TILE_WIDTH
    cur = _resolve_cursor(ctx.store, log.cursor_name, full_tiles * TILE_WIDTH, ctx.backfill_entries, snap)
    tile_idx = cur // TILE_WIDTH
    while tile_idx < full_tiles and not ctx.stop_event.is_set():
        if ctx.store.count_queued() >= ctx.max_queued:
            result.backpressure = True
            break
        resp = await _ct_get(client, f"{log.url}tile/data/{tile_path(tile_idx)}", timeout=15.0)
        _ingest_batch(ctx, log, parse_tile_leaves(resp.content), result)
        tile_idx += 1
        ctx.store.set_cursor(log.cursor_name, str(tile_idx * TILE_WIDTH))
        await asyncio.sleep(0)
    return result


async def poll_ct_logs(
    store: SieveStore,
    *,
    stop_event: asyncio.Event,
    gate: DomainGate | None = None,
    san_index: SanClusterIndex | None = None,
    logs: Iterable[CtLog] | None = None,
    backfill_entries: int = 1536,
    batch_entries: int = 256,
    poll_interval_s: float = 2.0,
    max_queued: int = 3000,
    on_batch: Callable[[int, int, int, CtLog], None] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Poll Static/Tiled and RFC 6962 CT logs with per-log backoff, queue backpressure, and fresh-snap resume."""
    ctx = _PollContext(
        store=store,
        gate=gate or DomainGate(load_profile()),
        san_index=san_index,
        stop_event=stop_event,
        backfill_entries=backfill_entries,
        batch_entries=batch_entries,
        max_queued=max_queued,
        on_batch=on_batch,
    )
    total = 0
    async with httpx.AsyncClient(timeout=15.0, transport=transport, headers={"User-Agent": USER_AGENT}) as client:
        active = list(logs) if logs is not None else await discover_ct_logs(client)
        if not active:
            logger.warning("No responsive CT logs found")
            return 0
        logger.info("Polling CT logs: %s", ", ".join(f"{log.kind}:{log.url}" for log in active))
        health = {log: LogHealth() for log in active}
        paused = False

        while not stop_event.is_set():
            if store.count_queued() >= max_queued:
                paused = True
                await asyncio.sleep(5.0)
                continue

            progressed = False
            for log in active:
                if stop_event.is_set() or store.count_queued() >= max_queued:
                    break
                state = health[log]
                if not state.ready(clock()):
                    continue
                poller = _poll_tiled if log.kind == "tiled" else _poll_rfc6962
                try:
                    result = await poller(client, log, ctx, paused)
                except asyncio.CancelledError:
                    raise
                except CtLogThrottled as exc:
                    delay = state.failed(clock(), exc.retry_after)
                    logger.info("CT log %s throttled (%s); backing off %.1fs", log.url, exc, delay)
                    continue
                except (httpx.HTTPError, ValueError) as exc:
                    delay = state.failed(clock())
                    logger.debug("CT log %s error: %s; backing off %.1fs", log.url, exc, delay)
                    continue
                state.succeeded()
                total += result.inserted
                progressed = progressed or result.scanned > 0
                paused = paused or result.backpressure

            if paused and store.count_queued() < max_queued:
                paused = False
            if not stop_event.is_set():
                await asyncio.sleep(0.2 if progressed else poll_interval_s)

    return total
