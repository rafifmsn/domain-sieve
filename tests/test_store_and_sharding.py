"""Tests for SQLite WAL store O(1) dedup, priority tiers, legacy migration, and sharded artifacts."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from sieve.metrics import RunMetricsTracker, write_sharded_artifact
from sieve.profile import load_profile
from sieve.store import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_NORMAL, SieveStore


def test_store_o1_dedup_across_sources_and_rapid_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "sieve.db"
    with SieveStore(db_path) as store:
        inserted, skipped = store.enqueue_many(
            [
                ("https://www.RoyalSpin88.xyz/?utm=1", "certstream"),
                ("http://royalspin88.xyz/#top", "ring"),
                ("royalspin88.xyz/", "dnstwist"),
                ("https://royalspin88.xyz/Register", "ring"),
                ("https://royalspin88.xyz/register", "ring"),
                ("http://127.0.0.1/bad", "seed"),
            ]
        )
        assert inserted == 3
        assert skipped == 3

    with SieveStore(db_path) as reopened:
        assert "royalspin88.xyz" in reopened.seen_keys
        assert "royalspin88.xyz/Register" in reopened.seen_keys
        assert "royalspin88.xyz/register" in reopened.seen_keys
        inserted2, skipped2 = reopened.enqueue_many(
            [
                ("https://www.royalspin88.xyz", "nrd"),
                ("https://apuestas-latam.win/", "nrd"),
            ]
        )
        assert inserted2 == 1
        assert skipped2 == 1


def test_priority_ordering_and_crash_resume(tmp_path: Path) -> None:
    db_path = tmp_path / "sieve.db"
    with SieveStore(db_path) as store:
        store.enqueue_many(
            [
                ("https://demoted.example.com", "ctlog", PRIORITY_LOW),
                ("https://normal.example.com", "ctlog", PRIORITY_NORMAL),
                ("https://cluster-sib.example.com", "san_cluster", PRIORITY_HIGH),
                ("https://dead.example.com", "seed", PRIORITY_HIGH),
                ("https://done.example.com", "seed", PRIORITY_HIGH),
            ]
        )
        store.mark_dead("dead.example.com")
        store.mark_classified(
            "done.example.com",
            category="gambling",
            target_match=False,
            confidence=0.95,
            classifier_id="bge-m3-zeroshot-v2.0",
            artifact_path="2026-11-28/gambling/ab/abcd.json",
        )

    with SieveStore(db_path) as resumed:
        queued = resumed.claim_queued_batch(limit=10)
        assert [rec.canonical_key for rec in queued] == [
            "cluster-sib.example.com",
            "normal.example.com",
            "demoted.example.com",
        ]


def test_legacy_schema_migration_renames_and_maps_categories(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE urls (
            canonical_key TEXT PRIMARY KEY,
            canonical_hash TEXT NOT NULL,
            raw_url TEXT NOT NULL,
            source TEXT NOT NULL,
            status TEXT NOT NULL,
            http_status INTEGER,
            category TEXT,
            is_id_targeted INTEGER,
            confidence REAL,
            classifier_id TEXT,
            artifact_path TEXT,
            export_batch TEXT,
            discovered_at TEXT NOT NULL,
            crawled_at TEXT,
            classified_at TEXT
        );
        INSERT INTO urls VALUES (
            'slot88.xyz', 'aa', 'https://slot88.xyz', 'seed', 'classified',
            200, 'judol', 1, 0.92, 'nli', 'a.json', NULL, '2026-11-26T00:00:00', NULL, NULL
        );
        """
    )
    conn.close()

    prof = load_profile("default")
    with SieveStore(db_path, category_aliases=prof.category_aliases) as store:
        rec = store.get_url("slot88.xyz")
        assert rec is not None
        assert rec.category == "gambling"
        assert rec.target_match == 1
        assert rec.priority == PRIORITY_HIGH


def test_sharded_artifact_layout_and_run_metrics(tmp_path: Path) -> None:
    scraped_root = tmp_path / "scraped"
    runs_dir = tmp_path / "runs"
    db_path = tmp_path / "sieve.db"

    canonical_hash = "ab" + "0" * 62
    relpath = write_sharded_artifact(
        scraped_root,
        canonical_key="royalspin.bet",
        canonical_hash=canonical_hash,
        raw_url="https://royalspin.bet",
        source="ctlog",
        http_status=200,
        headers={"content-type": "text/html"},
        title="RoyalSpin Casino",
        markdown="# RoyalSpin\nPlay slots now",
        category="gambling",
        target_match=False,
        detected_lang="en",
        confidence=0.94,
        classifier_id="bge-m3-zeroshot-v2.0",
        latency_ms=32.5,
        run_date="2026-11-28",
    )

    assert relpath == Path("2026-11-28/gambling/ab") / f"{canonical_hash}.json"
    saved = json.loads((scraped_root / relpath).read_text(encoding="utf-8"))
    assert saved["canonical_key"] == "royalspin.bet"
    assert saved["detected_lang"] == "en"
    assert saved["target_match"] is False

    with SieveStore(db_path) as store:
        tracker = RunMetricsTracker(
            runs_dir=runs_dir,
            run_id="run-test-1",
            mode="batch",
            dns_mode="system",
            classifier_id="bge-m3-zeroshot-v2.0",
            store=store,
            run_date="2026-11-28",
        )
        tracker.inc("discovered", 5)
        tracker.inc("dns_checked", 4)
        tracker.inc("dns_passed", 2)
        tracker.record_crawl_latency(420.0)
        tracker.record_classify_latency(25.0)
        tracker.log_error("crawler", "bad.example.com", "timeout")
        snap = tracker.snapshot(ended=True)

        assert snap["counts"]["errors"] == 1
        assert snap["dns_pass_rate"] == 0.5
        assert tracker.metrics_path.is_file()
        assert tracker.errors_path.is_file()
