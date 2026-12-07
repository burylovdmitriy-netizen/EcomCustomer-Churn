"""Online feature store: Redis в Docker-режиме, файловый кэш в локальном.

Порядок чтения (деградация вместо отказа, НФТ-3):
1. Redis `fs:cust:{id}` (основной путь; хэш, где есть только `rt_*`-поля consumer'а,
   готовым не считается — offline-признаков в нём ещё нет);
2. файловый кэш `data/processed/feature_cache.json` (локальный режим);
3. `features.customer_snapshot` в БД (последняя дата) — если клиента нет в кэше.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from src.config import settings
from src.db import read_df, table
from src.features.snapshot import DERIVED_FEATURES, FEATURE_COLUMNS, add_derived_features
from src.logging_conf import get_logger

log = get_logger("src.feature_store.online")

_redis_client: Any | None = None
_redis_checked = False
_cache: dict[str, Any] = {"mtime": None, "data": {}}


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    """Быстрая проверка доступности порта (не даёт API зависнуть без Redis)."""
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def redis_client() -> Any | None:
    """Ленивое подключение к Redis: None, если брокера нет (локальный режим)."""
    global _redis_client, _redis_checked
    if _redis_checked:
        return _redis_client
    _redis_checked = True
    if not _port_open(settings.redis_host, settings.redis_port):
        log.info("redis port closed", extra={"extra_fields": {"host": settings.redis_host}})
        _redis_client = None
        return None
    try:
        import redis

        client = redis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            db=settings.redis_db,
            socket_connect_timeout=0.3,
            socket_timeout=0.3,
            decode_responses=True,
        )
        client.ping()
        _redis_client = client
        log.info("redis available", extra={"extra_fields": {"host": settings.redis_host}})
    except Exception as exc:  # noqa: BLE001 - отсутствие Redis штатно для локального режима
        _redis_client = None
        log.info("redis unavailable", extra={"extra_fields": {"reason": repr(exc)[:120]}})
    return _redis_client


def cache_key(customer_id: int) -> str:
    return f"{settings.redis_key_prefix}{customer_id}"


def cache_file() -> Path:
    """Путь файлового кэша (в тестах подменяется)."""
    return settings.cache_path


def _load_cache() -> dict[str, Any]:
    """Читает файловый кэш с проверкой mtime (чтобы не парсить JSON на каждый запрос)."""
    path = cache_file()
    if not path.exists():
        return {}
    mtime = path.stat().st_mtime
    if _cache["mtime"] == mtime:
        return _cache["data"]
    payload = json.loads(path.read_text(encoding="utf-8"))
    _cache["mtime"] = mtime
    _cache["data"] = payload
    return payload


def _from_redis(customer_id: int) -> dict[str, Any] | None:
    client = redis_client()
    if client is None:
        return None
    try:
        payload = client.hgetall(cache_key(customer_id))
    except Exception as exc:  # noqa: BLE001 - сбой Redis не должен ронять API
        log.warning("redis read failed", extra={"extra_fields": {"error": repr(exc)[:120]}})
        return None
    if payload and "observation_date" not in payload:
        # в хэше только realtime-зеркало consumer'а (`rt_*`) до материализации:
        # offline-признаков нет, иначе модель получила бы нули вместо профиля клиента
        log.info(
            "redis payload without offline features",
            extra={"extra_fields": {"customer_id": customer_id}},
        )
        return None
    return payload or None


def _from_cache(customer_id: int) -> dict[str, Any] | None:
    payload = _load_cache()
    customers = payload.get("customers", {}) if payload else {}
    return customers.get(str(customer_id))


def _from_db(customer_id: int, observation_date: str | None = None) -> dict[str, Any] | None:
    query = f"SELECT * FROM {table('features', 'customer_snapshot')} WHERE customer_id = :cid"
    if observation_date:
        query += " AND observation_date = :obs"
    query += " ORDER BY observation_date DESC LIMIT 1"
    params = {"cid": customer_id, "obs": observation_date}
    try:
        frame = read_df(query, params)
    except Exception as exc:  # noqa: BLE001 - недоступная БД не должна ронять скоринг
        log.warning("db fallback failed", extra={"extra_fields": {"error": repr(exc)[:160]}})
        return None
    if frame.empty:
        return None
    row = frame.iloc[0].to_dict()
    row["observation_date"] = str(row.get("observation_date"))[:10]
    return row


def _add_derived_many(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Векторный вариант `_add_derived` для батча: один DataFrame на все строки."""
    if not payloads:
        return []
    row = pd.DataFrame([{column: p.get(column) for column in FEATURE_COLUMNS} for p in payloads])
    row["country"] = row["country"].astype("string").fillna("Unknown")
    numeric = [c for c in FEATURE_COLUMNS if c != "country"]
    row[numeric] = row[numeric].apply(pd.to_numeric, errors="coerce").astype("float64").fillna(0.0)
    derived = add_derived_features(row)[DERIVED_FEATURES]

    records: list[dict[str, Any]] = []
    for index in range(len(row)):
        record: dict[str, Any] = {
            column: (str(row.at[index, column]) if column == "country" else float(row.at[index, column]))
            for column in FEATURE_COLUMNS
        }
        record.update({name: float(derived.at[index, name]) for name in DERIVED_FEATURES})
        records.append(record)
    return records


def _add_derived(payload: dict[str, Any]) -> dict[str, Any]:
    """Добавляет производные признаки тем же кодом, что и при обучении.

    Числовые значения приводятся к float: в Redis/JSON всё хранится строками,
    а модель и объяснения ожидают числа.
    """
    return _add_derived_many([payload])[0]


def get_online_features(
    customer_id: int, observation_date: str | None = None
) -> tuple[dict[str, Any], str]:
    """Признаки клиента и источник: redis | cache | db (None, если клиента нет)."""
    payload = _from_redis(customer_id)
    source = "redis"
    if payload is None:
        payload = _from_cache(customer_id)
        source = "cache"
    if payload is None:
        payload = _from_db(customer_id, observation_date)
        source = "db"
    if payload is None:
        return {}, "missing"
    enriched = _add_derived(payload)
    enriched["observation_date"] = str(payload.get("observation_date", ""))[:10]
    return enriched, source


def get_features_batch(
    customer_ids: list[int], observation_date: str | None = None
) -> dict[int, tuple[dict[str, Any], str]]:
    """Батч-чтение: один проход по источникам и один векторный расчёт производных."""
    found: list[tuple[int, dict[str, Any], str]] = []
    for customer_id in customer_ids:
        payload = _from_redis(customer_id)
        source = "redis"
        if payload is None:
            payload = _from_cache(customer_id)
            source = "cache"
        if payload is None:
            payload = _from_db(customer_id, observation_date)
            source = "db"
        if payload is not None:
            found.append((customer_id, payload, source))

    enriched = _add_derived_many([payload for _, payload, _ in found])
    result: dict[int, tuple[dict[str, Any], str]] = {}
    for (customer_id, payload, source), features in zip(found, enriched, strict=True):
        features["observation_date"] = str(payload.get("observation_date", ""))[:10]
        result[customer_id] = (features, source)
    return result


def feature_store_status() -> str:
    """Куда реально пишутся онлайн-признаки (для /health)."""
    if redis_client() is not None:
        return "redis"
    return "local-cache" if cache_file().exists() else "empty"
