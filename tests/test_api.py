"""Тесты API: контракт ответов, деградация при промахе кэша, батч."""
from __future__ import annotations

import api.main as api_main
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from src.models.predict import ChurnModel, segment_for

FEATURES = ["recency_days", "n_invoices_90d", "revenue_90d", "country"]


class FakePipeline:
    """Заглушка модели: вероятность зависит от recency (детерминированно)."""

    def predict_proba(self, frame: pd.DataFrame) -> np.ndarray:
        recency = frame["recency_days"].astype(float).to_numpy()
        probability = np.clip(recency / 200.0, 0.0, 0.99)
        return np.column_stack([1 - probability, probability])


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    artifact = {
        "version": "test_v1",
        "algorithm": "fake",
        "model": FakePipeline(),
        "features": FEATURES,
        "threshold": 0.5,
        "metrics": {"pr_auc": 0.5},
        "trained_at": "2026-01-01T00:00:00+00:00",
    }
    monkeypatch.setattr(api_main, "load_default", lambda: ChurnModel(artifact))

    def fake_online(customer_id: int, observation_date: str | None = None):
        if customer_id == 999:
            return {}, "missing"
        return (
            {
                "recency_days": float(customer_id % 200),
                "n_invoices_90d": 3.0,
                "revenue_90d": 500.0,
                "country": "United Kingdom",
                "observation_date": "2011-09-01",
            },
            "cache",
        )

    monkeypatch.setattr(api_main.online, "get_online_features", fake_online)
    monkeypatch.setattr(
        api_main.online,
        "get_features_batch",
        lambda customer_ids, observation_date=None: {
            cid: fake_online(cid, observation_date)
            for cid in customer_ids
            if fake_online(cid, observation_date)[0]
        },
    )
    monkeypatch.setattr(api_main.online, "feature_store_status", lambda: "local-cache")
    with TestClient(api_main.app) as test_client:
        yield test_client


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["model_version"] == "test_v1"
    assert body["feature_store"] == "local-cache"


def test_predict_returns_contract(client: TestClient) -> None:
    response = client.post("/predict", json={"customer_id": 180, "explain": False})
    assert response.status_code == 200
    body = response.json()
    assert 0.0 <= body["churn_probability"] <= 1.0
    assert body["predicted_label"] in (0, 1)
    assert body["segment"] in {"critical", "high", "medium", "low"}
    assert body["feature_source"] == "cache"
    assert body["latency_ms"] >= 0
    assert "x-request-id" in {key.lower() for key in response.headers}


def test_predict_unknown_customer_returns_404(client: TestClient) -> None:
    response = client.post("/predict", json={"customer_id": 999})
    assert response.status_code == 404
    assert "feature store" in response.json()["detail"]


def test_batch_counts_missing(client: TestClient) -> None:
    response = client.post("/predict/batch", json={"customer_ids": [10, 20, 999]})
    assert response.status_code == 200
    body = response.json()
    assert body["n_requested"] == 3
    assert body["n_scored"] == 2
    assert body["n_missing"] == 1
    assert body["missing_customer_ids"] == [999]


def test_metrics_endpoint_exposes_prometheus(client: TestClient) -> None:
    client.post("/predict", json={"customer_id": 30, "explain": False})
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "churn_predictions_total" in response.text


def test_model_info(client: TestClient) -> None:
    body = client.get("/model").json()
    assert body["model_version"] == "test_v1"
    assert body["n_features"] == len(FEATURES)


def test_segment_boundaries() -> None:
    assert segment_for(0.9, 0.5) == "critical"
    assert segment_for(0.6, 0.5) == "high"
    assert segment_for(0.4, 0.5) == "medium"
    assert segment_for(0.1, 0.5) == "low"
