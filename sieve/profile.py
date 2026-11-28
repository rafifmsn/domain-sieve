"""TOML profiles holding taxonomy, discovery filters, content markers, and regional network rules."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_PROFILES_DIR = Path(__file__).resolve().parent.parent / "profiles"
BENIGN_CATEGORY = "benign"
_NEVER_MATCH = re.compile(r"(?!x)x")


@dataclass(frozen=True, slots=True)
class SieveProfile:
    """Compiled, immutable runtime profile."""

    name: str
    categories: tuple[str, ...]
    illegal_categories: tuple[str, ...]
    category_aliases: dict[str, str]
    hypotheses: dict[str, str]
    suspicious_tlds: frozenset[str]
    benign_tld_suffixes: tuple[str, ...]
    infra_subdomains: frozenset[str]
    paas_exempt_roots: frozenset[str]
    benign_root_domains: frozenset[str]
    suspect_tokens_re: re.Pattern[str]
    bounded_tokens_re: re.Pattern[str]
    parked_markers: tuple[str, ...]
    stub_titles: frozenset[str]
    sinkhole_ips: frozenset[str]
    blockpage_hosts: tuple[str, ...]
    blockpage_text_markers: tuple[str, ...]
    target_tlds: tuple[str, ...]
    target_re: re.Pattern[str] | None
    slang_replacements: tuple[tuple[re.Pattern[str], str], ...]

    @property
    def has_target_rules(self) -> bool:
        return bool(self.target_tlds) or self.target_re is not None

    def normalize_category(self, category: str) -> str:
        """Map legacy or alias category names onto canonical profile categories."""
        cleaned = category.strip().lower()
        return self.category_aliases.get(cleaned, cleaned)

    def normalize_text(self, text: str) -> str:
        """Expand obfuscated jargon using the profile's ordered pattern replacements."""
        out = text
        for pattern, repl in self.slang_replacements:
            out = pattern.sub(repl, out)
        return out

    def matches_target(self, url: str, text: str) -> bool:
        """Return True when the URL TLD or page text matches the profile's regional target rules."""
        host = url.lower().split("://", 1)[-1].split("/", 1)[0]
        if any(host.endswith(tld) for tld in self.target_tlds):
            return True
        return bool(self.target_re is not None and self.target_re.search(text))


def _token_pattern(tokens: list[str], *, bounded: bool) -> re.Pattern[str]:
    escaped = sorted({re.escape(t.strip().lower()) for t in tokens if t.strip()}, key=len, reverse=True)
    if not escaped:
        return _NEVER_MATCH
    joined = "|".join(escaped)
    if bounded:
        return re.compile(rf"(?:^|[.\-_0-9])(?:{joined})(?:$|[.\-_0-9])", re.IGNORECASE)
    return re.compile(rf"(?:{joined})", re.IGNORECASE)


def _merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in overlay.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], val)
        else:
            merged[key] = val
    return merged


def _read_with_parents(path: Path, root: Path, seen: frozenset[Path] = frozenset()) -> dict[str, Any]:
    if path in seen:
        raise ValueError(f"Circular profile inheritance at {path}")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    parent = raw.pop("extends", None)
    if not parent:
        return raw
    parent_path = root / f"{parent}.toml"
    if not parent_path.is_file():
        raise FileNotFoundError(f"Parent profile not found: {parent_path}")
    return _merge(_read_with_parents(parent_path, root, seen | {path}), raw)


def _strs(section: dict[str, Any], *keys: str) -> list[str]:
    out: list[str] = []
    for key in keys:
        out.extend(str(v) for v in (section.get(key) or []))
    return out


def _validate(categories: tuple[str, ...], illegal: tuple[str, ...], hypotheses: dict[str, str]) -> None:
    if BENIGN_CATEGORY not in categories:
        raise ValueError(f"Profile categories must include {BENIGN_CATEGORY!r}")
    if BENIGN_CATEGORY in illegal or not set(illegal) <= set(categories):
        raise ValueError("illegal_categories must be a subset of categories excluding 'benign'")
    missing = [c for c in categories if not hypotheses.get(c)]
    if missing:
        raise ValueError(f"Missing hypotheses for categories: {missing}")


@lru_cache(maxsize=8)
def load_profile(name: str = "default", profiles_dir: Path | None = None) -> SieveProfile:
    """Load a profile by name (or explicit .toml path), resolving `extends` inheritance."""
    root = profiles_dir or DEFAULT_PROFILES_DIR
    path = Path(name) if name.endswith(".toml") else root / f"{name}.toml"
    if not path.is_file():
        raise FileNotFoundError(f"Profile not found: {path}")
    data = _read_with_parents(path, path.parent if name.endswith(".toml") else root)

    disc = data.get("discovery") or {}
    content = data.get("content") or {}
    net = data.get("network") or {}
    norm = data.get("text_normalizers") or {}

    categories = tuple(str(c) for c in data.get("categories") or [])
    illegal = tuple(str(c) for c in data.get("illegal_categories") or [])
    hypotheses = {str(k): str(v) for k, v in (data.get("hypotheses") or {}).items()}
    _validate(categories, illegal, hypotheses)

    target_patterns = [p for p in _strs(net, "target_patterns") if p.strip()]
    slang = tuple(
        (re.compile(str(pair[0]), re.IGNORECASE), str(pair[1]))
        for pair in norm.get("slang") or []
        if isinstance(pair, list) and len(pair) == 2
    )

    return SieveProfile(
        name=str(data.get("name", path.stem)),
        categories=categories,
        illegal_categories=illegal,
        category_aliases={str(k).lower(): str(v) for k, v in (data.get("category_aliases") or {}).items()},
        hypotheses=hypotheses,
        suspicious_tlds=frozenset(t.lower() for t in _strs(disc, "suspicious_tlds")),
        benign_tld_suffixes=tuple(s.lower() for s in _strs(disc, "benign_tld_suffixes")),
        infra_subdomains=frozenset(s.lower() for s in _strs(disc, "infra_subdomains")),
        paas_exempt_roots=frozenset(s.lower() for s in _strs(disc, "paas_exempt_roots")),
        benign_root_domains=frozenset(
            s.lower() for s in _strs(disc, "benign_root_domains", "extra_benign_root_domains")
        ),
        suspect_tokens_re=_token_pattern(
            _strs(disc, "suspect_tokens", "extra_suspect_tokens"), bounded=False
        ),
        bounded_tokens_re=_token_pattern(
            _strs(disc, "bounded_tokens", "extra_bounded_tokens"), bounded=True
        ),
        parked_markers=tuple(m.lower() for m in _strs(content, "parked_markers", "extra_parked_markers")),
        stub_titles=frozenset(t.strip().lower() for t in _strs(content, "stub_titles")),
        sinkhole_ips=frozenset(_strs(net, "sinkhole_ips")),
        blockpage_hosts=tuple(h.lower() for h in _strs(net, "blockpage_hosts")),
        blockpage_text_markers=tuple(m.lower() for m in _strs(net, "blockpage_text_markers")),
        target_tlds=tuple(t.lower() for t in _strs(net, "target_tlds")),
        target_re=re.compile("(?:" + "|".join(target_patterns) + ")", re.IGNORECASE)
        if target_patterns
        else None,
        slang_replacements=slang,
    )
