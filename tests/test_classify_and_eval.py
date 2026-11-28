"""Tests for language detection, profile normalization, Jev HTTP client, and multilingual eval."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import httpx

from sieve.classify import (
    ClassificationResult,
    ClassifyInput,
    JevClassifier,
    detect_language_hint,
)
from sieve.eval import load_benchmark_set, run_ab_eval
from sieve.profile import load_profile
from sieve.store import SieveStore


class _StubClassifier:
    def __init__(self, classifier_id: str, fail_on_benign: bool = False) -> None:
        self.classifier_id = classifier_id
        self.fail_on_benign = fail_on_benign
        self.profile = load_profile("default")

    def classify_batch(self, items: Sequence[ClassifyInput]) -> list[ClassificationResult]:
        out: list[ClassificationResult] = []
        for item in items:
            text = f"{item.title} {item.markdown}".lower()
            if any(k in text for k in ("slot", "casino", "apuesta", "cassino", "казино", "togel")):
                cat = "gambling"
            elif any(k in text for k in ("loan", "payday", "prestamo", "emprestimo", "займ", "pinjol", "kredit")):
                cat = "predatory_loans"
            elif any(k in text for k in ("otp", "phishing", "seed phrase", "verify", "tarifa")):
                cat = "phishing_scam"
            elif any(k in text for k in ("porn", "bokep", "escort", "порно", "sexe")):
                cat = "explicit_adult"
            elif any(k in text for k in ("stealer", "counterfeit", "prescription", "диплом", "receta")):
                cat = "other_illegal"
            else:
                cat = "benign"
            if self.fail_on_benign and "wikipedia" in item.url:
                cat = "gambling"
            out.append(
                ClassificationResult(
                    category=cat,
                    target_match=self.profile.matches_target(item.url, text),
                    detected_lang=detect_language_hint(text),
                    confidence=0.9,
                    classifier_id=self.classifier_id,
                    latency_ms=12.0,
                )
            )
        return out


def test_language_detection_multilingual() -> None:
    assert detect_language_hint("Play slots and blackjack for real money with your account") == "en"
    assert detect_language_hint("Apuestas deportivas para ganar dinero gratis con tu cuenta") == "es"
    assert detect_language_hint("Онлайн казино и ставки на спорт") == "ru"
    assert detect_language_hint("Daftar sekarang untuk promo dan bonus akun resmi") == "id"
    assert detect_language_hint("Pour jouer avec votre compte gratuit") == "fr"


def test_id_profile_overlay_and_target_matching() -> None:
    prof_default = load_profile("default")
    prof_id = load_profile("id")

    raw = "Situs jud0l g4c0r m4xw1n anti rungkad bo togel depo QRIS open bo galbay"
    assert prof_default.normalize_text(raw) == raw
    assert prof_default.matches_target("https://slot88.xyz", raw) is False

    norm = prof_id.normalize_text(raw)
    assert "judi online" in norm
    assert "gacor slot judi" in norm
    assert "maxwin jackpot slot judi" in norm
    assert prof_id.matches_target("https://slot88.xyz", norm) is True
    assert (
        prof_id.matches_target(
            "https://royalspin.bet",
            "Play slots and table games. Instant USD deposit and withdraw.",
        )
        is False
    )


def test_jev_classifier_mock_transport() -> None:
    prof_default = load_profile("default")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/decisions"
        body = json.loads(request.content)
        assert body["model"] == "jev-1.14.0"
        assert "gambling" in body["options"]
        return httpx.Response(
            200,
            json={
                "choice": "gambling",
                "probabilities": {"gambling": 0.94, "benign": 0.06},
                "usage": {"input_tokens": 120},
            },
        )

    clf = JevClassifier(api_key="test-key", profile=prof_default, transport=httpx.MockTransport(handler))
    res = clf.classify_batch([ClassifyInput(url="https://royalspin.bet", markdown="Play slots for real money")])
    assert len(res) == 1
    assert res[0].category == "gambling"
    assert res[0].confidence == 0.94
    assert res[0].detected_lang == "en"
    assert res[0].est_cost_usd > 0
    clf.close()


def test_multilingual_benchmark_and_ab_eval(tmp_path: Path) -> None:
    dataset = Path("data/eval/benchmark_set.jsonl")
    samples = load_benchmark_set(dataset)
    assert len(samples) == 120
    langs = {s.lang for s in samples}
    assert {"en", "es", "pt", "ru", "id", "vi", "tr", "fr", "de"} <= langs

    reports_dir = tmp_path / "reports"
    with SieveStore(tmp_path / "sieve.db") as store:
        summary = run_ab_eval(
            dataset_path=dataset,
            reports_dir=reports_dir,
            classifiers=[_StubClassifier("stub-a"), _StubClassifier("stub-b", fail_on_benign=True)],
            store=store,
        )
        report_text = Path(summary["report_md"]).read_text(encoding="utf-8")
        assert "Per-Category F1" in report_text
        assert "Per-Language Breakdown" in report_text
        assert Path(summary["disagreements_csv"]).is_file()
        assert len(summary["metrics"]) == 2
        assert "en" in summary["metrics"][0].per_language_f1
        assert "es" in summary["metrics"][0].per_language_f1
