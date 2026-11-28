"""Generic batch exporter producing URL list batches, candidates.csv, and hits.jsonl."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from sieve.canon import validate_and_canonicalize
from sieve.config import Settings, utc_date
from sieve.store import SieveStore, UrlRecord

DEFAULT_BATCH_SIZE = 20


def export_batches(
    store: SieveStore,
    *,
    exports_root: Path,
    min_confidence: float = 0.70,
    batch_size: int = DEFAULT_BATCH_SIZE,
    run_date: str | None = None,
) -> dict[str, object]:
    """Export unexported high-confidence hits into URL batches, candidates.csv, and hits.jsonl."""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    date_part = run_date or utc_date()
    out_dir = exports_root / date_part
    out_dir.mkdir(parents=True, exist_ok=True)

    candidates = store.get_export_candidates(min_confidence=min_confidence)
    valid_records: list[tuple[UrlRecord, str]] = []
    for rec in candidates:
        canon = validate_and_canonicalize(rec.raw_url)
        if canon is None or canon.canonical_key != rec.canonical_key:
            continue
        valid_records.append((rec, canon.canonical_url))

    if not valid_records:
        return {
            "export_dir": str(out_dir),
            "batches": [],
            "exported_count": 0,
            "candidates_csv": None,
            "hits_jsonl": None,
        }

    existing_batches = sorted(out_dir.glob("batch_*.txt"))
    next_idx = len(existing_batches) + 1
    batch_files: list[str] = []
    exported_rows: list[tuple[UrlRecord, str, str]] = []

    for start in range(0, len(valid_records), batch_size):
        chunk = valid_records[start : start + batch_size]
        batch_name = f"batch_{next_idx:04d}.txt"
        next_idx += 1
        batch_path = out_dir / batch_name
        batch_rel = f"{date_part}/{batch_name}"

        batch_path.write_text("\n".join(url for _, url in chunk) + "\n", encoding="utf-8")
        store.mark_exported([rec.canonical_key for rec, _ in chunk], batch_rel)
        batch_files.append(str(batch_path))
        for rec, url in chunk:
            exported_rows.append((rec, url, batch_rel))

    csv_path = out_dir / "candidates.csv"
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        if write_header:
            writer.writerow(
                [
                    "canonical_key",
                    "url",
                    "category",
                    "target_match",
                    "confidence",
                    "classifier_id",
                    "source",
                    "export_batch",
                    "artifact_path",
                ]
            )
        for rec, url, batch_rel in exported_rows:
            writer.writerow(
                [
                    rec.canonical_key,
                    url,
                    rec.category or "",
                    rec.target_match or 0,
                    f"{rec.confidence:.4f}" if rec.confidence is not None else "",
                    rec.classifier_id or "",
                    rec.source,
                    batch_rel,
                    rec.artifact_path or "",
                ]
            )

    jsonl_path = out_dir / "hits.jsonl"
    with jsonl_path.open("a", encoding="utf-8") as jfh:
        for rec, url, batch_rel in exported_rows:
            jfh.write(
                json.dumps(
                    {
                        "canonical_key": rec.canonical_key,
                        "url": url,
                        "category": rec.category,
                        "target_match": bool(rec.target_match),
                        "confidence": rec.confidence,
                        "classifier_id": rec.classifier_id,
                        "source": rec.source,
                        "export_batch": batch_rel,
                        "artifact_path": rec.artifact_path,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    return {
        "export_dir": str(out_dir),
        "batches": batch_files,
        "exported_count": len(exported_rows),
        "candidates_csv": str(csv_path),
        "hits_jsonl": str(jsonl_path),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Export classified URL batches, CSV, and JSONL")
    parser.add_argument("--min-confidence", type=float, default=0.70)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    with SieveStore(settings.db_path, category_aliases=settings.profile.category_aliases) as store:
        result = export_batches(
            store,
            exports_root=settings.exports_dir,
            min_confidence=args.min_confidence,
            batch_size=args.batch_size,
        )
    print(f"Exported {result['exported_count']} URLs into {len(result['batches'])} batch file(s)")


if __name__ == "__main__":
    main()
