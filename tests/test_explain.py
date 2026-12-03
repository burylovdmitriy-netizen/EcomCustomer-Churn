"""Объяснения предсказаний: агрегация one-hot, метки, устойчивость к ошибкам."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from src.models import explain
from src.models.predict import ChurnModel

FEATURES = ["recency_days", "n_invoices_90d", "country"]


@pytest.fixture(scope="module")
def artifact() -> dict:
    """Настоящий пайплайн (prep + logreg) на синтетических данных."""
    rng = np.random.default_rng(0)
    frame = pd.DataFrame(
        {
            "recency_days": rng.integers(1, 200, 80).astype(float),
            "n_invoices_90d": rng.integers(0, 10, 80).astype(float),
            "country": rng.choice(["United Kingdom", "Germany"], 80),
        }
    )
    target = ((frame["recency_days"] > 100) | (frame["n_invoices_90d"] == 0)).astype(int)
    prep = ColumnTransformer(
        [
            ("num", StandardScaler(), ["recency_days", "n_invoices_90d"]),
            ("cat", OneHotEncoder(handle_unknown="ignore"), ["country"]),
        ]
    )
    pipeline = Pipeline([("prep", prep), ("model", LogisticRegression(max_iter=500))])
    pipeline.fit(frame, target)
    return {
        "version": "test_explain",
        "algorithm": "logreg",
        "model": pipeline,
        "features": FEATURES,
        "threshold": 0.5,
        "metrics": {"pr_auc": 0.8},
    }


def test_top_features_use_base_names_and_labels(artifact: dict) -> None:
    row = {"recency_days": 150.0, "n_invoices_90d": 2.0, "country": "Germany"}
    top = explain.top_features(artifact, row, k=3)

    assert len(top) == 3
    names = {item["feature"] for item in top}
    assert names == set(FEATURES)  # country_* агрегирован обратно в country
    assert all(item["label"] for item in top)
    assert all(item["direction"] in {"риск ↑", "риск ↓"} for item in top)
    assert isinstance(top[0]["impact"], float)
    assert isinstance(top[0]["value"], (int, float, str))


def test_top_features_k_and_order(artifact: dict) -> None:
    row = {"recency_days": 150.0, "n_invoices_90d": 2.0, "country": "Germany"}
    top = explain.top_features(artifact, row, k=2)
    impacts = [abs(item["impact"]) for item in top]
    assert len(top) == 2
    assert impacts == sorted(impacts, reverse=True)


def test_churn_model_score_with_explanation(artifact: dict) -> None:
    model = ChurnModel(artifact)
    row = {"recency_days": 150.0, "n_invoices_90d": 2.0, "country": "Germany"}

    result = model.score(row, with_explanation=True)
    assert 0.0 <= result["churn_probability"] <= 1.0
    assert result["top_features"]
    assert result["latency_ms"] >= 0

    without = model.score(row, with_explanation=False)
    assert without["top_features"] == []


def test_explain_returns_empty_on_broken_pipeline() -> None:
    broken = {
        "model": Pipeline([("prep", ColumnTransformer([])), ("model", LogisticRegression())]),
        "features": ["recency_days"],
    }
    assert explain.top_features(broken, {"recency_days": 10.0}) == []


def test_base_name_and_python_casts() -> None:
    assert explain._base_name("country_Germany", FEATURES) == "country"
    assert explain._base_name("recency_days", FEATURES) == "recency_days"
    assert explain._base_name("weird_column", FEATURES) == "weird_column"

    assert explain._to_python(np.float64(1.5)) == 1.5
    assert explain._to_python(np.int64(3)) == 3
    assert explain._to_python("United Kingdom") == "United Kingdom"
    assert explain._to_python(None) is None
