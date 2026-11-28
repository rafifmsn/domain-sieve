"""Tests for multilingual discovery gate, Tiered Tranco, SAN clusters, Tiled/RFC 6962 CT, and backoff."""

from __future__ import annotations

import asyncio
import base64
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from sieve.discover import (
    CtLog,
    DomainGate,
    SanClusterIndex,
    TrancoIndex,
    extract_ring_candidates,
    generate_dnstwist_candidates,
    ingest_list_file,
    is_suspect_domain,
    parse_certstream_hosts,
    parse_checkpoint_size,
    parse_rfc6962_entry,
    parse_tile_leaves,
    poll_ct_logs,
    tile_path,
)
from sieve.profile import load_profile
from sieve.store import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_NORMAL, SieveStore


def test_multilingual_domain_pre_sieve() -> None:
    prof_default = load_profile("default")
    prof_id = load_profile("id")

    # Multilingual suspect domains across EN, ES, PT, RU, VI, TR, FR, DE, ID, punycode
    for dom in (
        "royalspin-casino.bet",
        "apuestas-mx.com",
        "emprestimo-rapido.site",
        "kazino-online.org",
        "nhacai-uy-tin.com",
        "deneme-bonusu-bahis.xyz",
        "sofortkredit-schufa.top",
        "slotgacor88.xyz",
        "payday-cashadvance.net",
        "xn--casin-9ta.xyz",
    ):
        assert is_suspect_domain(dom, prof_default) is True

    # Regional ID banking tokens require the `id` overlay profile
    assert is_suspect_domain("brimo-verifikasi.com", prof_id) is True

    # Benign platforms, institutional suffixes, and infra subdomains must be rejected
    for benign in (
        "gov.uk",
        "stanford.edu",
        "docs.github.com",
        "bbc.com",
        "britishmuseum.org",
        "about-window.org",
        "carpool.org",
        "abc123.r2.cloudflarestorage.com",
        "ww17.ar15.bce-na.com",
        "webmail.casino-resort.com",
        "autodiscover.bet-corp.com",
        "cpanel.loan-bank.com",
    ):
        assert is_suspect_domain(benign, prof_default) is False


def test_tiered_tranco_and_paas_exemption(tmp_path: Path) -> None:
    tranco_csv = tmp_path / "top-1m.csv"
    lines = [
        "1,google.com",
        "500,pages.dev",
        "1200,blogspot.com",
        "10000,topbrand-slot.com",
        "120000,midtier-casino.com",
    ]
    tranco_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

    tranco = TrancoIndex.from_csv(tranco_csv, drop_top=50_000, demote_top=1_000_000)
    gate = DomainGate(profile=load_profile("default"), tranco=tranco)

    # Top-50k regular domain is hard-dropped
    assert gate.admit("topbrand-slot.com") is None
    # Subdomains on PaaS roots are NOT dropped even though the PaaS root is in Top 50k
    assert gate.admit("phish-verify.pages.dev") == PRIORITY_NORMAL
    assert gate.admit("slot88-promo.blogspot.com") == PRIORITY_NORMAL
    # 50k-1M domain is demoted, not dropped
    assert gate.admit("midtier-casino.com") == PRIORITY_LOW
    # Unranked suspect domain stays normal priority
    assert gate.admit("fresh-casino88.xyz") == PRIORITY_NORMAL


def test_san_cluster_focused_vs_multitenant_and_rate_budget() -> None:
    now = [1000.0]
    san = SanClusterIndex(
        max_sans=20,
        max_apexes=10,
        per_apex_cap=2,
        max_promotions_per_min=3,
        clock=lambda: now[0],
    )

    # Multi-tenant cert (> 10 apexes) must be rejected
    many_apexes = [f"tenant{i}.com" for i in range(12)]
    assert san.register(many_apexes) is False

    # Focused cert (2 apexes, 3 subdomains on shared-apex.xyz -> capped to 2 per apex)
    assert (
        san.register(
            [
                "hit1.xyz",
                "a.shared-apex.xyz",
                "b.shared-apex.xyz",
                "c.shared-apex.xyz",
                "other.vip",
            ]
        )
        is True
    )
    promoted = san.take_siblings("hit1.xyz")
    assert len(promoted) == 3
    assert "other.vip" in promoted

    # Budget is now exhausted; next immediate cluster yields 0 until clock advances
    assert san.register(["hit2.xyz", "sib-a.club", "sib-b.club"]) is True
    assert san.take_siblings("hit2.xyz") == []

    now[0] += 60.0
    assert san.register(["hit3.xyz", "sib-c.club"]) is True
    assert san.take_siblings("hit3.xyz") == ["sib-c.club"]


def test_ring_link_canonicalization_and_hop_cap() -> None:
    links = [
        "https://www.MirrorSlot88.xyz/?ref=home",
        "https://mirrorslot88.xyz/#top",
        "https://instagram.com/slotpromo",
        "https://cdn.example.com/logo.png",
        "http://127.0.0.1/panel",
        "https://source-casino.com/",
    ]
    accepted = extract_ring_candidates(
        source_category="gambling",
        source_host="source-casino.com",
        outbound_links=links,
        hop_depth=0,
        max_hop_depth=2,
    )
    assert accepted == ["https://www.mirrorslot88.xyz"]
    assert (
        extract_ring_candidates(
            source_category="benign",
            source_host="news.org",
            outbound_links=links,
            hop_depth=0,
            max_hop_depth=2,
        )
        == []
    )
    assert (
        extract_ring_candidates(
            source_category="gambling",
            source_host="source-casino.com",
            outbound_links=links,
            hop_depth=2,
            max_hop_depth=2,
        )
        == []
    )


def test_list_ingestion_cursor_idempotency(tmp_path: Path) -> None:
    nrd_file = tmp_path / "nrd_2026-11-28.txt"
    nrd_file.write_text(
        "# daily NRD\napuestas-latam.xyz\ncarpool.org\npayday-loan88.com\n",
        encoding="utf-8",
    )
    gate = DomainGate(profile=load_profile("default"))
    with SieveStore(tmp_path / "sieve.db") as store:
        ins1, _ = ingest_list_file(nrd_file, store, source="nrd", gate=gate)
        assert ins1 == 2  # carpool.org dropped by gate

        ins2, skip2 = ingest_list_file(nrd_file, store, source="nrd", gate=gate)
        assert ins2 == 0 and skip2 == 0


def test_parse_certstream_and_dnstwist() -> None:
    msg = {
        "message_type": "certificate_update",
        "data": {
            "leaf_cert": {
                "subject": {"CN": "*.casino777.vip"},
                "all_domains": ["*.casino777.vip", "google.com"],
            }
        },
    }
    assert parse_certstream_hosts(msg) == ["casino777.vip", "google.com"]

    variants = generate_dnstwist_candidates("slot88.xyz", max_variants=10)
    assert len(variants) > 0
    assert all(v.startswith("https://") for v in variants)


def _build_test_cert_der(dns_names: list[str]) -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, dns_names[0])])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name) for name in dns_names]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.DER)


def test_tiled_ct_tile_path_checkpoint_and_poller(tmp_path: Path) -> None:
    assert tile_path(0) == "000"
    assert tile_path(1234067) == "x001/x234/067"
    assert parse_checkpoint_size("sunlight.example/2026\n512\nYWJj\n") == 512

    der = _build_test_cert_der(["casino99.xyz", "partner-portal.org", "www.google.com"])
    # Build a Static CT TileLeaf: timestamp(8) + type=0(2) + len(3) + der + ext_len=0(2) + chain_len=0(2)
    tile_leaf = (
        (b"\x00" * 8)
        + struct.pack("!H", 0)
        + len(der).to_bytes(3, "big")
        + der
        + struct.pack("!H", 0)
        + struct.pack("!H", 0)
    )
    leaves = parse_tile_leaves(tile_leaf)
    assert leaves == [["casino99.xyz", "partner-portal.org", "www.google.com"]]

    # Also verify RFC 6962 parser
    rfc_leaf = b"\x00\x00" + (b"\x00" * 8) + struct.pack("!H", 0) + len(der).to_bytes(3, "big") + der
    assert parse_rfc6962_entry({"leaf_input": base64.b64encode(rfc_leaf).decode("ascii")}) == [
        "casino99.xyz",
        "partner-portal.org",
        "www.google.com",
    ]

    throttled_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "throttled.example.test":
            throttled_calls["n"] += 1
            return httpx.Response(429, headers={"Retry-After": "60"})
        if request.url.path.endswith("/checkpoint"):
            return httpx.Response(200, text="tiled.example.test/2026\n256\nYWJj\n")
        if request.url.path.endswith("/tile/data/000"):
            return httpx.Response(200, content=tile_leaf)
        return httpx.Response(404)

    async def _run() -> int:
        stop_event = asyncio.Event()
        san_index = SanClusterIndex()
        with SieveStore(tmp_path / "sieve.db") as store:
            def _on_batch(scanned: int, ins: int, skip: int, log: CtLog) -> None:
                assert log.kind == "tiled"
                assert scanned == 1
                assert ins == 1
                stop_event.set()

            gate = DomainGate(load_profile("default"))
            enq = await poll_ct_logs(
                store,
                stop_event=stop_event,
                gate=gate,
                san_index=san_index,
                logs=[
                    CtLog("https://throttled.example.test/log/", "rfc6962"),
                    CtLog("https://tiled.example.test/log/", "tiled"),
                ],
                backfill_entries=256,
                on_batch=_on_batch,
                transport=httpx.MockTransport(handler),
            )
            # Only casino99.xyz passes lexical gate; partner-portal.org is promoted via SAN cluster while google.com is filtered
            admitted_sibs = [
                s for s in san_index.take_siblings("casino99.xyz") if gate.admit_sibling(s) is not None
            ]
            assert admitted_sibs == ["partner-portal.org"]
            return enq

    assert asyncio.run(_run()) == 1
    assert throttled_calls["n"] == 1
