"""SQLite WAL persistence layer with O(1) in-memory duplicate suppression and priority queueing."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sieve.canon import validate_and_canonicalize
from sieve.config import now_iso

PRIORITY_HIGH = 0
PRIORITY_NORMAL = 1
PRIORITY_LOW = 2

SOURCE_PRIORITY: dict[str, int] = {
    "seed": PRIORITY_HIGH,
    "ring": PRIORITY_HIGH,
    "san_cluster": PRIORITY_HIGH,
    "dnstwist": PRIORITY_HIGH,
}

VALID_SOURCES = ("ctlog", "certstream", "nrd", "crtsh", "seed", "ring", "san_cluster", "dnstwist")
VALID_STATUSES = ("queued", "dead", "crawled", "classified", "benign", "error", "exported")

Candidate = tuple[str, str] | tuple[str, str, int]


@dataclass(frozen=True, slots=True)
class UrlRecord:
    """Row representation from the urls table."""

    canonical_key: str
    canonical_hash: str
    raw_url: str
    source: str
    status: str
    priority: int
    http_status: int | None
    category: str | None
    target_match: int | None
    confidence: float | None
    classifier_id: str | None
    artifact_path: str | None
    export_batch: str | None
    discovered_at: str
    crawled_at: str | None
    classified_at: str | None


_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS urls (
    canonical_key   TEXT PRIMARY KEY,
    canonical_hash  TEXT NOT NULL,
    raw_url         TEXT NOT NULL,
    source          TEXT NOT NULL,
    status          TEXT NOT NULL,
    priority        INTEGER NOT NULL DEFAULT 1,
    http_status     INTEGER,
    category        TEXT,
    target_match    INTEGER,
    confidence      REAL,
    classifier_id   TEXT,
    artifact_path   TEXT,
    export_batch    TEXT,
    discovered_at   TEXT NOT NULL,
    crawled_at      TEXT,
    classified_at   TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    run_id          TEXT PRIMARY KEY,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    mode            TEXT NOT NULL,
    dns_mode        TEXT NOT NULL,
    classifier_id   TEXT NOT NULL,
    counts_json     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eval_runs (
    eval_id         TEXT PRIMARY KEY,
    created_at      TEXT NOT NULL,
    dataset_path    TEXT NOT NULL,
    classifier_id   TEXT NOT NULL,
    metrics_json    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_cursors (
    source_name     TEXT PRIMARY KEY,
    cursor_value    TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
"""

_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_urls_queue
    ON urls (status, priority, discovered_at DESC);

CREATE INDEX IF NOT EXISTS idx_urls_export_priority
    ON urls (status, target_match DESC, confidence DESC);
"""


class SieveStore:
    """SQLite WAL state store with a preloaded O(1) seen_keys set."""

    def __init__(self, db_path: Path, *, category_aliases: Mapping[str, str] | None = None) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA busy_timeout=5000;")
        self.conn.executescript(_TABLES_SQL)
        self._migrate(category_aliases or {})
        self.conn.executescript(_INDEXES_SQL)
        self.conn.commit()
        self.seen_keys: set[str] = {
            row["canonical_key"] for row in self.conn.execute("SELECT canonical_key FROM urls")
        }

    def _migrate(self, category_aliases: Mapping[str, str]) -> None:
        """Upgrade pre-profile schemas in place: column renames, queue priority, and category aliases."""
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(urls)")}
        high_sources = tuple(SOURCE_PRIORITY)
        with self.conn:
            if "is_id_targeted" in cols and "target_match" not in cols:
                self.conn.execute("ALTER TABLE urls RENAME COLUMN is_id_targeted TO target_match")
            if "priority" not in cols:
                self.conn.execute("ALTER TABLE urls ADD COLUMN priority INTEGER NOT NULL DEFAULT 1")
                self.conn.execute(
                    f"UPDATE urls SET priority = {PRIORITY_HIGH} "
                    f"WHERE source IN ({','.join('?' * len(high_sources))})",
                    high_sources,
                )
            self.conn.execute("DROP INDEX IF EXISTS idx_urls_status_discovered")
            for old, new in category_aliases.items():
                self.conn.execute("UPDATE urls SET category = ? WHERE category = ?", (new, old))

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> SieveStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> UrlRecord:
        return UrlRecord(**{field: row[field] for field in UrlRecord.__slots__})

    def enqueue_many(self, candidates: Iterable[Candidate]) -> tuple[int, int]:
        """Validate, canonicalize, and insert new URLs with O(1) dedup.

        Each candidate is `(raw_url, source)` or `(raw_url, source, priority)`; without an explicit
        priority, `SOURCE_PRIORITY` decides (seed/ring/san_cluster/dnstwist first, everything else normal).

        Returns:
            Tuple of (inserted_count, deduped_or_invalid_count).
        """
        now = now_iso()
        rows: list[tuple[str, str, str, str, str, int, str]] = []
        pending: set[str] = set()
        skipped = 0

        for cand in candidates:
            raw_url, source = cand[0], cand[1]
            priority = cand[2] if len(cand) > 2 else SOURCE_PRIORITY.get(source, PRIORITY_NORMAL)
            canon = validate_and_canonicalize(raw_url)
            if canon is None or canon.canonical_key in self.seen_keys or canon.canonical_key in pending:
                skipped += 1
                continue
            pending.add(canon.canonical_key)
            rows.append(
                (canon.canonical_key, canon.canonical_hash, canon.fetch_url, source, "queued", priority, now)
            )

        if rows:
            with self.conn:
                self.conn.executemany(
                    """
                    INSERT OR IGNORE INTO urls (
                        canonical_key, canonical_hash, raw_url, source, status, priority, discovered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
            self.seen_keys.update(pending)

        return len(rows), skipped

    def claim_queued_batch(self, limit: int = 100, exclude_keys: set[str] | None = None) -> list[UrlRecord]:
        """Fetch queued URLs by priority then freshness, without altering status before processing."""
        if limit <= 0:
            return []
        excluded = exclude_keys or set()
        rows = self.conn.execute(
            """
            SELECT * FROM urls
            WHERE status = 'queued'
            ORDER BY priority ASC, discovered_at DESC
            LIMIT ?
            """,
            (limit + len(excluded),),
        ).fetchall()
        results = [self._row_to_record(r) for r in rows if r["canonical_key"] not in excluded]
        return results[:limit]

    def mark_dead(self, canonical_key: str, http_status: int | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE urls SET status = 'dead', http_status = COALESCE(?, http_status) WHERE canonical_key = ?",
                (http_status, canonical_key),
            )

    def mark_crawled(self, canonical_key: str, http_status: int | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE urls SET status = 'crawled', http_status = ?, crawled_at = ? WHERE canonical_key = ?",
                (http_status, now_iso(), canonical_key),
            )

    def mark_classified(
        self,
        canonical_key: str,
        *,
        category: str,
        target_match: bool,
        confidence: float,
        classifier_id: str,
        artifact_path: str,
        http_status: int | None = None,
        benign_category: str = "benign",
    ) -> None:
        status = "benign" if category == benign_category else "classified"
        now = now_iso()
        with self.conn:
            self.conn.execute(
                """
                UPDATE urls
                SET status = ?,
                    http_status = COALESCE(?, http_status),
                    category = ?,
                    target_match = ?,
                    confidence = ?,
                    classifier_id = ?,
                    artifact_path = ?,
                    crawled_at = COALESCE(crawled_at, ?),
                    classified_at = ?
                WHERE canonical_key = ?
                """,
                (
                    status,
                    http_status,
                    category,
                    1 if target_match else 0,
                    confidence,
                    classifier_id,
                    artifact_path,
                    now,
                    now,
                    canonical_key,
                ),
            )

    def mark_error(self, canonical_key: str, *, http_status: int | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE urls SET status = 'error', http_status = COALESCE(?, http_status) WHERE canonical_key = ?",
                (http_status, canonical_key),
            )

    def get_export_candidates(self, *, min_confidence: float = 0.70, limit: int | None = None) -> list[UrlRecord]:
        sql = """
            SELECT * FROM urls
            WHERE status = 'classified' AND confidence >= ?
            ORDER BY target_match DESC, confidence DESC, discovered_at ASC
        """
        params: list[Any] = [min_confidence]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [self._row_to_record(r) for r in self.conn.execute(sql, params).fetchall()]

    def mark_exported(self, canonical_keys: Sequence[str], export_batch: str) -> int:
        if not canonical_keys:
            return 0
        with self.conn:
            cur = self.conn.executemany(
                "UPDATE urls SET status = 'exported', export_batch = ? WHERE canonical_key = ? AND status = 'classified'",
                [(export_batch, key) for key in canonical_keys],
            )
            return cur.rowcount

    def get_url(self, canonical_key: str) -> UrlRecord | None:
        row = self.conn.execute("SELECT * FROM urls WHERE canonical_key = ?", (canonical_key,)).fetchone()
        return self._row_to_record(row) if row is not None else None

    def count_queued(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS cnt FROM urls WHERE status = 'queued'").fetchone()
        return int(row["cnt"])

    def count_by_status(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT status, COUNT(*) AS cnt FROM urls GROUP BY status").fetchall()
        return {row["status"]: int(row["cnt"]) for row in rows}

    def record_run_start(
        self, *, run_id: str, mode: str, dns_mode: str, classifier_id: str, counts: dict[str, int]
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO runs (run_id, started_at, mode, dns_mode, classifier_id, counts_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, now_iso(), mode, dns_mode, classifier_id, json.dumps(counts)),
            )

    def record_run_update(self, *, run_id: str, counts: dict[str, Any], ended: bool = False) -> None:
        with self.conn:
            if ended:
                self.conn.execute(
                    "UPDATE runs SET ended_at = ?, counts_json = ? WHERE run_id = ?",
                    (now_iso(), json.dumps(counts), run_id),
                )
            else:
                self.conn.execute(
                    "UPDATE runs SET counts_json = ? WHERE run_id = ?", (json.dumps(counts), run_id)
                )

    def record_eval_run(
        self, *, eval_id: str, dataset_path: str, classifier_id: str, metrics: dict[str, Any]
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO eval_runs (eval_id, created_at, dataset_path, classifier_id, metrics_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (eval_id, now_iso(), dataset_path, classifier_id, json.dumps(metrics)),
            )

    def get_cursor(self, source_name: str) -> str | None:
        row = self.conn.execute(
            "SELECT cursor_value FROM source_cursors WHERE source_name = ?", (source_name,)
        ).fetchone()
        return str(row["cursor_value"]) if row is not None else None

    def set_cursor(self, source_name: str, cursor_value: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO source_cursors (source_name, cursor_value, updated_at) VALUES (?, ?, ?)",
                (source_name, cursor_value, now_iso()),
            )
