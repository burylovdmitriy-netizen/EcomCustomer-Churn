"""Чтение витрины `features.ml_training_set` и подготовка матриц X/y.

Ключевая идея: снапшот уже «заморожен» на дату наблюдения, поэтому сплит
делается по `observation_date` — out-of-time. Никаких случайных перемешиваний
между датами: тест всегда позже обучения.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.config import settings
from src.db import read_table
from src.features.snapshot import (
    CATEGORICAL_FEATURES,
    DERIVED_FEATURES,
    ENRICHED_FEATURES,
    FEATURE_COLUMNS,
    add_derived_features,
)
from src.logging_conf import get_logger

log = get_logger("src.models.datasets")

TARGET = "target"
SERVICE_COLUMNS = {
    "customer_id",
    "observation_date",
    "label_window_end",
    "days_to_next_purchase",
    "is_churned",
    "target",
    "built_at",
}


@dataclass
class Dataset:
    """Матрица признаков + метка + идентификаторы клиентов."""

    X: pd.DataFrame
    y: pd.Series
    ids: pd.Series
    observation_date: str
    features: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.X)

    @property
    def positive_rate(self) -> float:
        return float(self.y.mean()) if len(self.y) else 0.0


def load_training_set() -> pd.DataFrame:
    """Читает витрину и приводит типы."""
    frame = read_table("features", "ml_training_set")
    if frame.empty:
        raise RuntimeError(
            "Витрина features.ml_training_set пуста: выполните python -m src.data.etl --step features"
        )
    frame["observation_date"] = frame["observation_date"].astype(str)
    frame[TARGET] = frame[TARGET].astype(int)
    return frame


def feature_columns(frame: pd.DataFrame) -> list[str]:
    """Список признаков: базовые + производные + (если есть) обогащение."""
    columns = [c for c in FEATURE_COLUMNS if c in frame.columns]
    columns += [c for c in ENRICHED_FEATURES if c in frame.columns and frame[c].notna().any()]
    return columns


def to_dataset(frame: pd.DataFrame, columns: list[str] | None = None) -> Dataset:
    """Превращает строки витрины в Dataset (X без служебных колонок)."""
    frame = add_derived_features(frame)
    features = list(columns or feature_columns(frame)) + [
        c for c in DERIVED_FEATURES if c not in (columns or [])
    ]
    features = [c for c in dict.fromkeys(features) if c in frame.columns]
    X = frame[features].copy()
    categorical = [c for c in CATEGORICAL_FEATURES if c in X.columns]
    for column in categorical:
        X[column] = X[column].astype("string").fillna("Unknown")
    numeric = [c for c in features if c not in categorical]
    X[numeric] = X[numeric].astype("float64").fillna(0.0)
    dates = sorted(frame["observation_date"].astype(str).unique())
    return Dataset(
        X=X,
        y=frame[TARGET].astype(int),
        ids=frame["customer_id"].astype("int64"),
        observation_date=dates[0] if len(dates) == 1 else ",".join(dates),
        features=features,
    )


def split_by_observation_date(
    frame: pd.DataFrame,
    train_date: str | None = None,
    test_date: str | None = None,
) -> tuple[Dataset, Dataset]:
    """Делит витрину на train и out-of-time test по датам наблюдения.

    По умолчанию train — все даты раньше `OBSERVATION_DATE_TEST` (бэкфилл-панель),
    test — сама тестовая дата. Явные `train_date`/`test_date` фиксируют одну дату.
    """
    test_date = test_date or settings.observation_date_test.isoformat()
    dates = sorted(frame["observation_date"].astype(str).unique())
    if test_date not in dates:
        raise RuntimeError(
            f"В витрине нет тестовой даты {test_date}; есть: {dates}. "
            "Выполните python -m src.data.etl --step features"
        )
    if train_date:
        train = frame[frame["observation_date"] == train_date]
        if train.empty:
            raise RuntimeError(f"В витрине нет обучающей даты {train_date}; есть: {dates}")
    else:
        train = frame[frame["observation_date"] < test_date]
        if train.empty:
            raise RuntimeError("Нет обучающих снапшотов раньше тестовой даты")
    test = frame[frame["observation_date"] == test_date]

    leaked = [d for d in train["observation_date"].unique() if d >= test_date]
    if leaked:
        raise RuntimeError(f"Утечка: обучающие даты не раньше теста: {leaked}")

    columns = feature_columns(frame)
    log.info(
        "dataset split",
        extra={
            "extra_fields": {
                "train_rows": len(train),
                "test_rows": len(test),
                "train_positive_rate": round(float(train[TARGET].mean()), 4),
                "test_positive_rate": round(float(test[TARGET].mean()), 4),
            }
        },
    )
    return to_dataset(train, columns), to_dataset(test, columns)


def winsorize(
    train: Dataset, other: Dataset | None = None, quantile: float = 0.99
) -> tuple[Dataset, Dataset | None]:
    """Обрезает тяжёлый хвост денежных признаков по квантилю train (без утечки)."""
    money = [
        c
        for c in ("revenue_total", "revenue_90d", "revenue_365d", "max_invoice_amount",
                  "avg_order_value_90d", "avg_line_amount_90d")
        if c in train.X.columns
    ]
    caps = {column: float(np.quantile(train.X[column], quantile)) for column in money}
    for column, cap in caps.items():
        train.X[column] = train.X[column].clip(upper=cap)
        if other is not None:
            other.X[column] = other.X[column].clip(upper=cap)
    log.info("winsorized", extra={"extra_fields": {"quantile": quantile, "caps": caps}})
    return train, other
