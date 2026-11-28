"""Text-only single-classifier interface with NLI GPU and Jev API backends."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from sieve.profile import BENIGN_CATEGORY, SieveProfile, load_profile

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[a-zA-ZÀ-ÿ]+")
_LANG_STOPWORDS: dict[str, frozenset[str]] = {
    "en": frozenset({"the", "and", "for", "with", "this", "that", "from", "your", "login", "account", "free", "play"}),
    "es": frozenset({"para", "con", "los", "las", "del", "una", "por", "como", "apuestas", "dinero", "gratis", "cuenta"}),
    "pt": frozenset({"para", "com", "dos", "das", "uma", "por", "como", "apostas", "dinheiro", "gratis", "conta", "voce"}),
    "id": frozenset({"yang", "dan", "untuk", "dengan", "dari", "ini", "atau", "daftar", "sekarang", "cepat", "resmi", "akun"}),
    "vi": frozenset({"cua", "cho", "nhung", "cac", "nay", "dang", "ky", "tien", "ngay", "mien", "phi"}),
    "tr": frozenset({"icin", "ile", "bir", "olan", "veya", "giris", "hemen", "ucretsiz", "kazan", "bonus"}),
    "fr": frozenset({"pour", "avec", "les", "des", "une", "dans", "par", "compte", "gratuit", "jouer"}),
    "de": frozenset({"und", "mit", "fur", "für", "der", "die", "das", "ein", "eine", "konto", "kostenlos", "jetzt"}),
}


def detect_language_hint(text: str) -> str:
    """Return a lightweight ISO-639-1 language hint using Unicode scripts and Latin stopwords."""
    sample = text[:2000]
    if not sample.strip():
        return "unknown"
    if re.search(r"[\u0400-\u04FF]", sample):
        return "ru"
    if re.search(r"[\u0600-\u06FF]", sample):
        return "ar"
    if re.search(r"[\u3040-\u30FF]", sample):
        return "ja"
    if re.search(r"[\uAC00-\uD7AF]", sample):
        return "ko"
    if re.search(r"[\u4E00-\u9FFF]", sample):
        return "zh"
    if re.search(r"[\u0E00-\u0E7F]", sample):
        return "th"

    tokens = {w.lower() for w in _WORD_RE.findall(sample)}
    if not tokens:
        return "unknown"
    best_lang = "unknown"
    best_hits = 1
    for lang, words in _LANG_STOPWORDS.items():
        hits = len(tokens & words)
        if hits > best_hits:
            best_hits = hits
            best_lang = lang
    return best_lang


@dataclass(frozen=True, slots=True)
class ClassifyInput:
    """Normalized page input for classification."""

    url: str
    markdown: str
    title: str = ""


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    """Calibrated classifier verdict."""

    category: str
    target_match: bool
    detected_lang: str
    confidence: float
    classifier_id: str
    latency_ms: float
    est_cost_usd: float = 0.0


class Classifier(Protocol):
    """Single swappable zero-shot classifier protocol."""

    classifier_id: str

    def classify_batch(self, items: Sequence[ClassifyInput]) -> list[ClassificationResult]: ...


class NliClassifier:
    """Local FP16 NLI zero-shot classifier using MoritzLaurer/bge-m3-zeroshot-v2.0."""

    def __init__(
        self,
        model_id: str = "MoritzLaurer/bge-m3-zeroshot-v2.0",
        batch_size: int = 16,
        device: str | None = None,
        max_length: int = 512,
        profile: SieveProfile | None = None,
    ) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self.profile = profile or load_profile()
        self.model_id = model_id
        self.classifier_id = model_id.split("/")[-1]
        self.batch_size = batch_size
        self.max_length = max_length
        self._torch = torch

        if device is not None:
            self.device = device
        elif torch.cuda.is_available():
            self.device = "cuda"
        else:
            self.device = "cpu"

        self._dtype = torch.float16 if self.device.startswith("cuda") else torch.float32
        logger.info("Loading NLI model %s on %s (%s)", model_id, self.device, self._dtype)
        self.tokenizer = AutoTokenizer.from_pretrained(model_id)
        self.model = AutoModelForSequenceClassification.from_pretrained(model_id, dtype=self._dtype)
        self.model.to(self.device)
        self.model.eval()

        label2id = {str(k).lower(): int(v) for k, v in self.model.config.label2id.items()}
        self._entailment_idx = label2id.get("entailment", 0)
        self._non_entailment_idx = next(
            (idx for name, idx in label2id.items() if name != "entailment"),
            1,
        )

    def _score_pairs(self, premises: list[str], hypotheses: list[str]) -> list[float]:
        torch = self._torch
        scores: list[float] = []
        with torch.inference_mode():
            for start in range(0, len(premises), self.batch_size):
                encoded = self.tokenizer(
                    premises[start : start + self.batch_size],
                    hypotheses[start : start + self.batch_size],
                    truncation=True,
                    max_length=self.max_length,
                    padding=True,
                    return_tensors="pt",
                )
                encoded = {k: v.to(self.device) for k, v in encoded.items()}
                logits = self.model(**encoded).logits.float()
                if logits.shape[-1] == 1:
                    scores.extend(float(x) for x in logits[:, 0].detach().cpu().tolist())
                elif logits.shape[-1] == 2:
                    log_odds = logits[:, self._entailment_idx] - logits[:, self._non_entailment_idx]
                    scores.extend(float(x) for x in log_odds.detach().cpu().tolist())
                else:
                    contradiction_idx = next(
                        (
                            idx
                            for name, idx in self.model.config.label2id.items()
                            if "contradiction" in str(name).lower()
                        ),
                        self._non_entailment_idx,
                    )
                    log_odds = logits[:, self._entailment_idx] - logits[:, contradiction_idx]
                    scores.extend(float(x) for x in log_odds.detach().cpu().tolist())
        return scores

    def classify_batch(self, items: Sequence[ClassifyInput]) -> list[ClassificationResult]:
        if not items:
            return []
        t0 = time.perf_counter()
        categories = list(self.profile.categories)
        hypotheses_list = [self.profile.hypotheses[cat] for cat in categories]

        premises: list[str] = []
        hypotheses: list[str] = []
        normalized_texts: list[str] = []

        for item in items:
            combined = f"{item.title}\n{item.markdown}".strip()
            norm = self.profile.normalize_text(combined)
            normalized_texts.append(norm)
            for hyp in hypotheses_list:
                premises.append(norm)
                hypotheses.append(hyp)

        raw_log_odds = self._score_pairs(premises, hypotheses)
        per_item_ms = ((time.perf_counter() - t0) * 1000.0) / len(items)

        torch = self._torch
        results: list[ClassificationResult] = []
        num_cats = len(categories)
        for idx, item in enumerate(items):
            lo_vec = torch.tensor(raw_log_odds[idx * num_cats : (idx + 1) * num_cats])
            probs = torch.softmax(lo_vec, dim=0).tolist()
            best_pos = max(range(num_cats), key=lambda i: probs[i])
            results.append(
                ClassificationResult(
                    category=categories[best_pos],
                    target_match=self.profile.matches_target(item.url, normalized_texts[idx]),
                    detected_lang=detect_language_hint(normalized_texts[idx]),
                    confidence=round(float(probs[best_pos]), 6),
                    classifier_id=self.classifier_id,
                    latency_ms=round(per_item_ms, 2),
                    est_cost_usd=0.0,
                )
            )
        return results


class JevClassifier:
    """TypeSafe jev-1.14.0 HTTP API zero-shot decision client."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.typesafe.ai/v1",
        model: str = "jev-1.14.0",
        timeout_s: float = 15.0,
        price_per_1m_input_tokens: float = 0.20,
        profile: SieveProfile | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("TYPESAFE_API_KEY is required for JevClassifier")
        self.profile = profile or load_profile()
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.classifier_id = model
        self.timeout_s = timeout_s
        self.price_per_1m_input_tokens = price_per_1m_input_tokens
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            timeout=timeout_s,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def _classify_one(self, item: ClassifyInput) -> ClassificationResult:
        t0 = time.perf_counter()
        text = self.profile.normalize_text(f"{item.title}\n{item.markdown}".strip())[:4000]
        payload: dict[str, Any] = {
            "model": self.classifier_id,
            "input": f"URL: {item.url}\n\n{text}",
            "instruction": (
                "Classify this multilingual website content into the single best matching "
                "abuse-triage or benign category."
            ),
            "options": list(self.profile.categories),
        }
        resp = self._client.post("/decisions", json=payload)
        resp.raise_for_status()
        data = resp.json()
        latency_ms = (time.perf_counter() - t0) * 1000.0

        raw_choice = str(data.get("choice") or data.get("decision") or BENIGN_CATEGORY)
        choice = self.profile.normalize_category(raw_choice)
        if choice not in self.profile.categories:
            choice = BENIGN_CATEGORY

        probs = data.get("probabilities") or {}
        if isinstance(probs, dict) and raw_choice in probs:
            confidence = float(probs[raw_choice])
        elif isinstance(probs, dict) and choice in probs:
            confidence = float(probs[choice])
        else:
            confidence = float(data.get("confidence", 0.5))

        usage = data.get("usage") or {}
        input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        est_cost = (input_tokens / 1_000_000.0) * self.price_per_1m_input_tokens

        return ClassificationResult(
            category=choice,
            target_match=self.profile.matches_target(item.url, text),
            detected_lang=detect_language_hint(text),
            confidence=round(confidence, 6),
            classifier_id=self.classifier_id,
            latency_ms=round(latency_ms, 2),
            est_cost_usd=round(est_cost, 8),
        )

    def classify_batch(self, items: Sequence[ClassifyInput]) -> list[ClassificationResult]:
        return [self._classify_one(item) for item in items]


def build_classifier(
    backend: str,
    *,
    profile: SieveProfile | None = None,
    nli_model_id: str = "MoritzLaurer/bge-m3-zeroshot-v2.0",
    nli_batch_size: int = 16,
    typesafe_api_key: str = "",
    typesafe_base_url: str = "https://api.typesafe.ai/v1",
) -> Classifier:
    """Instantiate the configured single classifier backend."""
    normalized = backend.strip().lower()
    if normalized == "nli":
        return NliClassifier(model_id=nli_model_id, batch_size=nli_batch_size, profile=profile)
    if normalized == "jev":
        return JevClassifier(
            api_key=typesafe_api_key,
            base_url=typesafe_base_url,
            profile=profile,
        )
    raise ValueError(f"Unsupported classifier backend: {backend!r} (expected 'nli' or 'jev')")
