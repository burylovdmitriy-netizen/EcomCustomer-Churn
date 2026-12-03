"""Pydantic-схемы API скоринга (контракт, который видят клиенты)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class PredictRequest(BaseModel):
    """Запрос скоринга одного клиента."""

    customer_id: int = Field(..., ge=1, description="идентификатор клиента")
    observation_date: str | None = Field(
        None, description="дата наблюдения YYYY-MM-DD (по умолчанию — из кэша)"
    )
    explain: bool = Field(True, description="вернуть топ-K вкладов признаков")
    source: str = Field("api", description="источник запроса для журнала предсказаний")


class BatchPredictRequest(BaseModel):
    """Батч-скоринг (для CRM-выгрузок)."""

    customer_ids: list[int] = Field(..., min_length=1, max_length=500)
    observation_date: str | None = None
    explain: bool = False
    source: str = "api-batch"


class FeatureImpact(BaseModel):
    """Вклад одного признака в риск."""

    feature: str
    label: str
    value: float | str | None = None
    impact: float
    direction: str


class PredictionOut(BaseModel):
    """Результат скоринга клиента."""

    customer_id: int
    churn_probability: float = Field(..., ge=0, le=1)
    threshold: float
    predicted_label: int = Field(..., ge=0, le=1)
    segment: str
    risk_level: str
    model_version: str
    feature_source: str
    observation_date: str | None = None
    top_features: list[FeatureImpact] = Field(default_factory=list)
    latency_ms: float


class BatchPredictionOut(BaseModel):
    """Результат батч-скоринга."""

    model_version: str
    n_requested: int
    n_scored: int
    n_missing: int
    missing_customer_ids: list[int] = Field(default_factory=list)
    predictions: list[PredictionOut]
    latency_ms: float


class HealthOut(BaseModel):
    """Состояние сервиса (liveness + зависимости)."""

    status: str
    model_version: str
    model_loaded: bool
    decision_threshold: float
    database: str
    feature_store: str
    started_at: datetime
    uptime_seconds: float


class ModelInfoOut(BaseModel):
    """Информация об активной модели."""

    model_version: str
    algorithm: str
    trained_at: str | None = None
    decision_threshold: float
    observation_date_train: str | None = None
    observation_date_test: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    n_features: int
    features: list[str]


class VersionOut(BaseModel):
    """Строка реестра моделей."""

    model_version: str
    algorithm: str
    trained_at: str | None = None
    decision_threshold: float | None = None
    is_active: bool = False
    metrics: dict[str, Any] = Field(default_factory=dict)


class ErrorOut(BaseModel):
    """Ошибка в едином формате."""

    detail: str
    request_id: str | None = None
