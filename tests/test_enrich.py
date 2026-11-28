"""Tests for out-of-band OpenAI-compatible CSV enricher."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import httpx

from sieve.enrich import enrich_candidates_csv


def test_enrich_candidates_csv_truncates_and_logs(tmp_path: Path) -> None:
    scraped_root = tmp_path / "scraped"
    art_path = scraped_root / "2026-11-28/gambling/aa/aabb.json"
    art_path.parent.mkdir(parents=True, exist_ok=True)
    art_path.write_text(
        json.dumps({"title": "RoyalSpin Casino", "markdown": "Deposit crypto and play slots"}),
        encoding="utf-8",
    )

    cand_csv = tmp_path / "candidates.csv"
    with cand_csv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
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
        w.writerow(
            [
                "royalspin.bet",
                "https://royalspin.bet",
                "gambling",
                "0",
                "0.9500",
                "bge-m3-zeroshot-v2.0",
                "ctlog",
                "2026-11-28/batch_0001.txt",
                "2026-11-28/gambling/aa/aabb.json",
            ]
        )

    long_note = (
        "Online gambling portal offering real-money slot machines, live roulette tables, "
        "and instant crypto deposits without visible licensing disclosures anywhere on site."
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"note": long_note, "mechanism_tag": "crypto_slot_casino"}
                            )
                        }
                    }
                ]
            },
        )

    out_csv = tmp_path / "enriched.csv"
    audit_log = tmp_path / "enrichment_audit.jsonl"
    count = enrich_candidates_csv(
        candidates_csv=cand_csv,
        scraped_root=scraped_root,
        output_csv=out_csv,
        audit_log_path=audit_log,
        base_url="https://api.example.test/v1",
        api_key="test-key",
        model="test-model",
        transport=httpx.MockTransport(handler),
    )
    assert count == 1
    rows = list(csv.DictReader(out_csv.open("r", encoding="utf-8")))
    assert len(rows) == 1
    assert len(rows[0]["note"]) <= 140
    assert rows[0]["mechanism_tag"] == "crypto_slot_casino"
    assert audit_log.is_file()
