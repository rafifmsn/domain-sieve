"""Environment-driven runtime settings and UTC time helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sieve.profile import SieveProfile, load_profile


def now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def utc_date() -> str:
    """Return the current UTC date as YYYY-MM-DD for artifact partitioning."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _load_dotenv(dotenv_path: Path) -> None:
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    """Runtime settings resolved from environment variables and CLI overrides."""

    data_dir: Path
    profile: SieveProfile
    certstream_url: str
    classifier_backend: str
    nli_model_id: str
    typesafe_api_key: str
    typesafe_base_url: str
    enrich_base_url: str
    enrich_api_key: str
    enrich_model: str
    tranco_path: Path | None = None
    tranco_drop_top: int = 50_000
    tranco_demote_top: int = 1_000_000
    doh_enabled: bool = False
    crawl_concurrency: int = 14
    per_ip_concurrency: int = 2
    memory_threshold_pct: float = 70.0
    nli_batch_size: int = 16
    hit_threshold: float = 0.70

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sieve.db"

    @property
    def scraped_dir(self) -> Path:
        return self.data_dir / "scraped"

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def eval_dir(self) -> Path:
        return self.data_dir / "eval"

    @property
    def dns_mode(self) -> str:
        return "doh" if self.doh_enabled else "system"

    @classmethod
    def from_env(
        cls,
        *,
        data_dir: Path | None = None,
        doh_enabled: bool = False,
        classifier_backend: str | None = None,
        profile_name: str | None = None,
        tranco_path: Path | None = None,
    ) -> Settings:
        _load_dotenv(Path.cwd() / ".env")
        env = os.environ
        tranco_env = env.get("TRANCO_PATH", "").strip()
        return cls(
            data_dir=data_dir or Path(env.get("DATA_DIR", "data")),
            profile=load_profile(profile_name or env.get("SIEVE_PROFILE", "default")),
            certstream_url=env.get("CERTSTREAM_URL", "ws://127.0.0.1:8080/"),
            classifier_backend=classifier_backend or env.get("SIEVE_CLASSIFIER", "nli"),
            nli_model_id=env.get("NLI_MODEL_ID", "MoritzLaurer/bge-m3-zeroshot-v2.0"),
            typesafe_api_key=env.get("TYPESAFE_API_KEY", ""),
            typesafe_base_url=env.get("TYPESAFE_BASE_URL", "https://api.typesafe.ai/v1"),
            enrich_base_url=env.get("ENRICH_BASE_URL", ""),
            enrich_api_key=env.get("ENRICH_API_KEY", ""),
            enrich_model=env.get("ENRICH_MODEL", ""),
            tranco_path=tranco_path or (Path(tranco_env) if tranco_env else None),
            tranco_drop_top=int(env.get("TRANCO_DROP_TOP", "50000")),
            tranco_demote_top=int(env.get("TRANCO_DEMOTE_TOP", "1000000")),
            doh_enabled=doh_enabled,
        )
