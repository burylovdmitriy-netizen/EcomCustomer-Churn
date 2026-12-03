"""Инференс: единая точка скоринга для API, стриминга и демо-скриптов.

Держит артефакт в памяти, гарантирует те же преобразования, что при обучении
(`add_derived_features` + one-hot внутри пайплайна).
"""
from __future__ import annotations

import time
from typing import Any

import pandas as pd

from src.features.snapshot import CATEGORICAL_FEATURES
from src.logging_conf import get_logger
from src.models import explain, registry

log = get_logger("src.models.predict")


def segment_for(probability: float, threshold: float) -> str:
    """Сегмент риска для CRM-кампании."""
    if probability >= max(threshold * 1.25, 0.80):
        return "critical"
    if probability >= threshold:
        return "high"
    if probability >= threshold * 0.70:
        return "medium"
    return "low"


class ChurnModel:
    """Обёртка над артефактом: предсказание, объяснение, сегмент."""

    def __init__(self, artifact: dict[str, Any]) -> None:
        self.artifact = artifact
        self.pipeline = artifact["model"]
        self.version: str = artifact["version"]
        self.threshold: float = float(artifact["threshold"])
        self.features: list[str] = list(artifact["features"])
        self.metrics: dict[str, Any] = artifact.get("metrics", {})

    def _frame_many(self, rows: list[dict[str, Any]]) -> pd.DataFrame:
        """Один DataFrame на весь батч: приведение типов и one-hot внутри пайплайна."""
        frame = pd.DataFrame([{name: row.get(name) for name in self.features} for row in rows])
        categorical = [c for c in self.features if c in CATEGORICAL_FEATURES]
        for column in categorical:
            frame[column] = frame[column].astype("string").fillna("Unknown")
        numeric = [c for c in self.features if c not in categorical]
        if numeric:
            frame[numeric] = (
                frame[numeric].apply(pd.to_numeric, errors="coerce").astype("float64").fillna(0.0)
            )
        return frame

    def _frame(self, features_row: dict[str, Any]) -> pd.DataFrame:
        return self._frame_many([features_row])

    def predict_proba(self, features_row: dict[str, Any]) -> float:
        """Вероятность оттока в [0; 1]."""
        return float(self.pipeline.predict_proba(self._frame(features_row))[0, 1])

    def predict_batch(self, rows: list[dict[str, Any]]) -> list[float]:
        """Батч-скоринг одним вызовом модели (быстрее, чем по одному)."""
        if not rows:
            return []
        probabilities = self.pipeline.predict_proba(self._frame_many(rows))[:, 1]
        return [float(value) for value in probabilities]

    def explain(self, features_row: dict[str, Any], k: int = 5) -> list[dict[str, Any]]:
        return explain.top_features(self.artifact, features_row, k=k)

    def score(self, features_row: dict[str, Any], with_explanation: bool = True) -> dict[str, Any]:
        """Полный результат скоринга: вероятность, решение, сегмент, топ-фичи."""
        started = time.perf_counter()
        probability = self.predict_proba(features_row)
        payload = {
            "churn_probability": round(probability, 6),
            "threshold": self.threshold,
            "predicted_label": int(probability >= self.threshold),
            "segment": segment_for(probability, self.threshold),
            "model_version": self.version,
            "top_features": self.explain(features_row, k=settings_top_k()) if with_explanation else [],
        }
        payload["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
        return payload


def settings_top_k() -> int:
    from src.config import settings

    return int(settings.explain_top_k)


def load_default() -> ChurnModel:
    """Активная версия из реестра (или последний артефакт в models/)."""
    return ChurnModel(registry.load_artifact())
