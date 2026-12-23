"""Environment-driven configuration for the tire intelligence subsystem.

All variables are prefixed with ``TIRE_`` so this subsystem can coexist with
the Exelia bot in the same process/environment without collisions.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader: existing environment variables always win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_dotenv(PACKAGE_ROOT / ".env")
_load_dotenv(PROJECT_ROOT / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else default


def _channels(raw: str) -> tuple[str, ...]:
    for separator in (",", ";"):
        raw = raw.replace(separator, " ")
    return tuple(item.lstrip("@").strip() for item in raw.split() if item.lstrip("@").strip())


@dataclass(frozen=True)
class Settings:
    database_url: str
    channels: tuple[str, ...]
    llm_provider: str
    llm_model: str
    llm_base_url: str
    llm_api_key: str
    llm_timeout: float
    llm_max_retries: int
    extraction_concurrency: int
    confidence_threshold: float
    poll_interval_seconds: int
    backfill_limit: int
    session_path: Path
    report_dir: Path
    log_level: str
    prompt_version: str
    stale_listing_days: int
    collect_images: bool
    telegram_api_id: int | None
    telegram_api_hash: str
    telegram_phone: str

    @property
    def uses_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    default_db = PROJECT_ROOT / "data" / "tire_intel.db"
    default_reports = PROJECT_ROOT / "data" / "tire_reports"
    api_key = (
        os.getenv("TIRE_OPENAI_API_KEY")
        or os.getenv("TIRE_LLM_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    )
    return Settings(
        database_url=os.getenv("TIRE_DATABASE_URL", f"sqlite:///{default_db}"),
        channels=_channels(os.getenv("TIRE_CHANNELS", "")),
        llm_provider=os.getenv("TIRE_LLM_PROVIDER", "openai-compatible").strip().lower(),
        llm_model=os.getenv("TIRE_LLM_MODEL", "gpt-4o-mini"),
        llm_base_url=os.getenv("TIRE_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        llm_api_key=api_key,
        llm_timeout=_env_float("TIRE_LLM_TIMEOUT", 30.0),
        llm_max_retries=_env_int("TIRE_LLM_MAX_RETRIES", 3),
        extraction_concurrency=_env_int("TIRE_EXTRACTION_CONCURRENCY", 4),
        confidence_threshold=_env_float("TIRE_CONFIDENCE_THRESHOLD", 0.65),
        poll_interval_seconds=_env_int("TIRE_POLL_INTERVAL", 60),
        backfill_limit=_env_int("TIRE_BACKFILL_LIMIT", 500),
        session_path=Path(os.getenv("TIRE_SESSION_PATH", str(PROJECT_ROOT / "data" / "tire_session"))),
        report_dir=Path(os.getenv("TIRE_REPORT_DIR", str(default_reports))),
        log_level=os.getenv("TIRE_LOG_LEVEL", "INFO").upper(),
        prompt_version=os.getenv("TIRE_PROMPT_VERSION", "json-schema-v1"),
        stale_listing_days=_env_int("TIRE_STALE_LISTING_DAYS", 7),
        collect_images=_env_bool("TIRE_COLLECT_IMAGES", False),
        telegram_api_id=_env_int("TIRE_TELEGRAM_API_ID", 0) or None,
        telegram_api_hash=os.getenv("TIRE_TELEGRAM_API_HASH", ""),
        telegram_phone=os.getenv("TIRE_TELEGRAM_PHONE", ""),
    )


def reload_settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()
