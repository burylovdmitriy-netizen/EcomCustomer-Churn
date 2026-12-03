"""Единая конфигурация проекта: все настройки читаются только здесь.

Значения берутся из `.env` (шаблон — `.env.example`). Если `DATABASE_URL`
не задан, проект поднимается в локальном режиме без Docker: SQLite вместо
PostgreSQL и файловый кэш вместо Redis (см. `docs/07_local_mode.md`).
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """Настройки приложения: имя переменной окружения = имя поля в UPPER_CASE."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- PostgreSQL / локальная БД ---
    database_url: str | None = None
    postgres_user: str = "churn"
    postgres_password: str = "churn"
    postgres_db: str = "churn"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    local_db_path: str = "data/local.db"

    # --- Redis (online feature store) ---
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_key_prefix: str = "fs:cust:"
    redis_ttl_seconds: int = 2_592_000

    # --- Kafka ---
    kafka_bootstrap: str = "localhost:9094"
    kafka_topic_invoices: str = "retail.invoices.v1"
    kafka_topic_dlq: str = "retail.invoices.dlq"
    kafka_group_features: str = "churn-feature-updater"
    kafka_topic_alerts: str = "retail.churn.alerts.v1"

    # --- данные и разметка ---
    raw_csv: str = "data/raw/data.csv"
    observation_date_train: date = date(2011, 6, 1)
    observation_date_test: date = date(2011, 9, 1)
    backfill_start: date = date(2011, 3, 1)
    backfill_step_days: int = 30
    label_horizon_days: int = 90

    # --- модель и инференс ---
    model_dir: str = "models"
    model_version: str = "churn_lgbm_v1"
    score_threshold: float = 0.55
    explain_top_k: int = 5
    precision_floor: float = 0.70
    target_recall: float = 0.65

    # --- API ---
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_log_level: str = "INFO"

    @field_validator("database_url", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    # --- вычисляемые пути и DSN ---
    @property
    def root(self) -> Path:
        return ROOT

    def path(self, relative: str | Path) -> Path:
        candidate = Path(relative)
        return candidate if candidate.is_absolute() else ROOT / candidate

    @property
    def db_url(self) -> str:
        """DSN для SQLAlchemy: PostgreSQL из .env либо локальный SQLite."""
        if self.database_url:
            return self.database_url
        db_file = self.path(self.local_db_path)
        db_file.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{db_file.as_posix()}"

    @property
    def local_mode(self) -> bool:
        """True, если работаем без Docker (SQLite + файловый кэш)."""
        return self.db_url.startswith("sqlite")

    @property
    def model_path(self) -> Path:
        directory = self.path(self.model_dir)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    @property
    def reports_path(self) -> Path:
        directory = ROOT / "reports"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    @property
    def cache_path(self) -> Path:
        """Файловый «Redis» локального режима."""
        return self.path("data/processed/feature_cache.json")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Кэшированный экземпляр настроек (один на процесс)."""
    return Settings()


settings = get_settings()
