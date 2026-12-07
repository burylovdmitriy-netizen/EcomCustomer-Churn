"""Online feature store в локальном режиме: файловый кэш, типы, деградация."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from src.feature_store import online

CACHE_PAYLOAD = {
    "observation_date": "2011-09-01",
    "customers": {
        "1001": {
            "customer_id": 1001,
            "recency_days": "57.0",
            "tenure_days": "195.0",
            "n_invoices_90d": "4.0",
            "n_invoices_30d": "1.0",
            "avg_days_between_orders": "30.0",
            "revenue_365d": "2000.0",
            "country": "United Kingdom",
            "observation_date": "2011-09-01",
        },
        "1002": {
            "customer_id": 1002,
            "recency_days": "400.0",
            "n_invoices_90d": "0.0",
            "country": "Germany",
            "observation_date": "2011-09-01",
        },
    },
}


@pytest.fixture()
def cache_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Подменяет путь кэша и сбрасывает memo модуля."""
    path = tmp_path / "feature_cache.json"
    path.write_text(json.dumps(CACHE_PAYLOAD), encoding="utf-8")
    monkeypatch.setattr(online, "cache_file", lambda: path)
    monkeypatch.setitem(online._cache, "mtime", None)
    monkeypatch.setitem(online._cache, "data", {})
    return path


def test_cache_lookup_casts_numeric(cache_file: Path) -> None:
    features, source = online.get_online_features(1001)

    assert source == "cache"
    assert isinstance(features["recency_days"], float)
    assert features["recency_days"] == pytest.approx(57.0)
    assert features["country"] == "United Kingdom"
    assert features["observation_date"] == "2011-09-01"
    # производные признаки считаются тем же кодом, что и при обучении
    assert "recency_ratio" in features
    assert isinstance(features["recency_ratio"], float)


def test_missing_customer_returns_empty(cache_file: Path) -> None:
    features, source = online.get_online_features(987654)
    assert features == {}
    assert source == "missing"


def test_batch_skips_unknown_customers(cache_file: Path) -> None:
    batch = online.get_features_batch([1001, 1002, 987654])

    assert set(batch) == {1001, 1002}
    assert {source for _, source in batch.values()} == {"cache"}
    assert batch[1002][0]["country"] == "Germany"


def test_feature_store_status_reports_cache(cache_file: Path) -> None:
    assert online.feature_store_status() in {"local-cache", "redis"}


def test_cache_key_uses_prefix() -> None:
    assert online.cache_key(42).endswith("42")


def test_redis_payload_without_offline_fields_falls_back(
    cache_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Хэш только с `rt_*`-полями consumer'а не должен подменять offline-признаки."""

    class _RealtimeOnlyRedis:
        def hgetall(self, _key: str) -> dict[str, str]:
            return {"rt_orders_90d": "3", "rt_last_event_id": "evt-1"}

    monkeypatch.setattr(online, "redis_client", lambda: _RealtimeOnlyRedis())
    features, source = online.get_online_features(1001)

    assert source == "cache"
    assert features["recency_days"] == pytest.approx(57.0)
    assert features["observation_date"] == "2011-09-01"
