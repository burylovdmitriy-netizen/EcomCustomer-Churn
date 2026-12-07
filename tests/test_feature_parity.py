"""Parity offline vs online: значения в Redis совпадают со снапшотом (1e-6).

Тест интеграционный: требует запущенного Redis и материализованных признаков
(`docs/04_data_layers.md` §4, `docs/05_runbook.md` Этап 14). Если Redis недоступен
или снапшот не посчитан, тест честно пропускается с подсказкой, а не падает.
"""
from __future__ import annotations

import math

import pandas as pd
import pytest
from src.feature_store.materialize import load_snapshot, materialize
from src.feature_store.online import cache_key, get_features_batch, redis_client
from src.features.snapshot import FEATURE_COLUMNS

pytestmark = pytest.mark.integration

N_CUSTOMERS = 200
TOLERANCE = 1e-6


@pytest.fixture(scope="module")
def redis_conn():
    client = redis_client()
    if client is None:
        pytest.skip("Redis недоступен: поднимите docker compose up -d redis")
    client.ping()
    return client


def _snapshot() -> pd.DataFrame:
    """Свежий срез снапшота (или skip, если ETL ещё не выполнялся)."""
    try:
        return load_snapshot(limit=N_CUSTOMERS)
    except RuntimeError as exc:
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def materialized(redis_conn) -> pd.DataFrame:
    """Материализует 200 клиентов и возвращает их offline-строки."""
    frame = _snapshot()
    materialize(limit=N_CUSTOMERS)
    return frame


def _number(value: object) -> float:
    """Пустая строка из Redis = отсутствующее значение -> NaN."""
    if value is None or (isinstance(value, str) and value == ""):
        return math.nan
    return float(value)


def test_all_customers_materialized(materialized, redis_conn) -> None:
    """Каждый клиент среза присутствует в Redis (кэш прогрелся)."""
    missing = [
        int(customer_id)
        for customer_id in materialized["customer_id"]
        if not redis_conn.exists(cache_key(int(customer_id)))
    ]
    assert not missing, f"нет в Redis: {missing[:5]} (всего {len(missing)})"


def test_offline_equals_online(materialized) -> None:
    """Offline (PostgreSQL) и online (Redis) признаки совпадают с точностью 1e-6."""
    ids = [int(value) for value in materialized["customer_id"]]
    online = get_features_batch(ids)

    mismatches: list[str] = []
    for row in materialized.to_dict("records"):
        customer_id = int(row["customer_id"])
        features, source = online[customer_id]
        assert source == "redis", f"клиент {customer_id} прочитан из {source}"
        for column in FEATURE_COLUMNS:
            expected = row.get(column)
            actual = features.get(column)
            if column == "country":
                if str(expected) != str(actual):
                    mismatches.append(f"{customer_id}.{column}: {expected!r} != {actual!r}")
                continue
            left, right = _number(expected), _number(actual)
            if math.isnan(left) and math.isnan(right):
                continue
            if abs(left - right) > TOLERANCE:
                mismatches.append(f"{customer_id}.{column}: {left} != {right}")
        expected_date = str(row.get("observation_date"))[:10]
        if features.get("observation_date") != expected_date:
            mismatches.append(f"{customer_id}.observation_date: {expected_date} != {features.get('observation_date')}")

    assert not mismatches, f"расхождений {len(mismatches)}: {mismatches[:5]}"


def test_realtime_fields_do_not_break_parity(materialized, redis_conn) -> None:
    """Поля `rt_*` от consumer'а не влияют на offline-признаки (контракт §6.2)."""
    sample = materialized.to_dict("records")[0]
    customer_id = int(sample["customer_id"])
    key = cache_key(customer_id)
    before, _ = get_features_batch([customer_id])[customer_id]
    redis_conn.hset(key, mapping={"rt_orders_7d": "999", "rt_revenue_7d": "12345.67"})
    try:
        after, _ = get_features_batch([customer_id])[customer_id]
    finally:
        redis_conn.hdel(key, "rt_orders_7d", "rt_revenue_7d")
    for column in FEATURE_COLUMNS:
        assert after[column] == before[column], f"поле {column} изменилось из-за rt_*"
