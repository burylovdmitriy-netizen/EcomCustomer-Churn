"""Материализация offline-признаков в online-хранилище (Redis или файловый кэш).

Идемпотентно: `HSET` перезаписывает поля, `EXPIRE` обновляет TTL. В локальном
режиме (без Redis) пишется `data/processed/feature_cache.json` атомарно.

Запуск:
    python -m src.feature_store.materialize --observation-date 2011-09-01
    python -m src.feature_store.materialize --observation-date 2011-09-01 --limit 1000
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from src.config import settings
from src.db import run_log, table, utcnow_iso
from src.feature_store.online import cache_key, redis_client
from src.features.snapshot import FEATURE_COLUMNS
from src.logging_conf import configure_logging, get_logger

log = get_logger("src.feature_store.materialize")

BATCH_SIZE = 1000


def cache_file() -> Path:
    """Путь файлового кэша локального режима (в тестах подменяется)."""
    return settings.cache_path


def load_snapshot(observation_date: str | None = None, limit: int | None = None) -> pd.DataFrame:
    """Читает снапшот: для указанной даты или самую свежую дату."""
    from src.db import read_df

    date_clause = ""
    params: dict[str, object] = {}
    if observation_date:
        date_clause = " WHERE observation_date = :obs"
        params["obs"] = observation_date
    else:
        date_clause = (
            " WHERE observation_date = (SELECT MAX(observation_date) "
            f"FROM {table('features', 'customer_snapshot')})"
        )
    query = f"SELECT * FROM {table('features', 'customer_snapshot')}{date_clause}"
    query += " ORDER BY customer_id"
    if limit:
        query += f" LIMIT {int(limit)}"
    try:
        frame = read_df(query, params)
    except Exception as exc:  # noqa: BLE001 - таблицы слоя может ещё не быть (до ETL)
        raise RuntimeError(
            "Нет данных для материализации: выполните python -m src.data.etl --step features"
        ) from exc
    if frame.empty:
        raise RuntimeError(
            "Нет данных для материализации: выполните python -m src.data.etl --step features"
        )
    frame["observation_date"] = frame["observation_date"].astype(str).str[:10]
    return frame


def to_payloads(frame: pd.DataFrame) -> dict[str, dict[str, str]]:
    """Строки снапшота -> payload'ы Redis (все значения строками)."""
    materialized_at = utcnow_iso()
    payloads: dict[str, dict[str, str]] = {}
    for row in frame.to_dict("records"):
        customer_id = str(int(row["customer_id"]))
        payload = {
            column: ("" if pd.isna(row[column]) else str(row[column]))
            for column in FEATURE_COLUMNS
            if column in row
        }
        payload["observation_date"] = str(row["observation_date"])[:10]
        payload["materialized_at"] = materialized_at
        payloads[customer_id] = payload
    return payloads


def purge_other_dates(client: object, observation_date: str, batch: int = BATCH_SIZE) -> int:
    """Удаляет offline-ключи, материализованные на другую дату наблюдения.

    В online-хранилище активна ровно одна дата наблюдения: иначе `/predict` без
    явной даты вернул бы устаревший профиль клиента. Хэши consumer'а без поля
    `observation_date` (только `rt_*`-агрегаты) не трогаем — они дополняются
    offline-признаками при следующей материализации.
    """
    prefix = settings.redis_key_prefix
    stale: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        with client.pipeline(transaction=False) as pipe:
            for key in buffer:
                pipe.hget(key, "observation_date")
            values = pipe.execute()
        stale.extend(
            key
            for key, value in zip(buffer, values, strict=True)
            if value and str(value) != observation_date
        )
        buffer.clear()

    for key in client.scan_iter(match=f"{prefix}*", count=batch):
        buffer.append(key)
        if len(buffer) >= batch:
            flush()
    if buffer:
        flush()
    if stale:
        client.delete(*stale)
    return len(stale)


def materialize(
    observation_date: str | None = None, limit: int | None = None, ttl: int | None = None
) -> dict[str, object]:
    """Пишет признаки в Redis (если есть) и в файловый кэш (всегда — как fallback)."""
    ttl_seconds = int(ttl or settings.redis_ttl_seconds)
    with run_log("feature_store.materialize", source=str(observation_date or "latest")) as run:
        frame = load_snapshot(observation_date, limit)
        payloads = to_payloads(frame)
        run.rows_read = len(frame)

        client = redis_client()
        written_redis = 0
        purged_redis = 0
        date_value = str(frame["observation_date"].iloc[0])[:10]
        if client is not None:
            try:
                with client.pipeline(transaction=False) as pipe:
                    for index, (customer_id, payload) in enumerate(payloads.items(), start=1):
                        pipe.hset(cache_key(int(customer_id)), mapping=payload)
                        pipe.expire(cache_key(int(customer_id)), ttl_seconds)
                        if index % BATCH_SIZE == 0:
                            pipe.execute()
                            written_redis += BATCH_SIZE
                    pipe.execute()
                written_redis = len(payloads)
                purged_redis = purge_other_dates(client, date_value)
            except Exception as exc:  # noqa: BLE001 - деградируем в файловый кэш
                log.warning("redis write failed", extra={"extra_fields": {"error": repr(exc)[:150]}})
                written_redis = 0

        path = cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, object] = {}
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                existing = {}
        merged = dict(existing.get("customers", {}))
        dates = set(existing.get("observation_dates", []))
        dates.add(str(frame["observation_date"].iloc[0]))
        merged.update(payloads)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "observation_dates": sorted(dates),
                    "materialized_at": utcnow_iso(),
                    "customers": merged,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        tmp.replace(path)

        run.rows_written = len(payloads)
        run.details = {
            "target": "redis" if written_redis else "local-cache",
            "customers": len(payloads),
            "observation_date": str(frame["observation_date"].iloc[0]),
            "ttl_seconds": ttl_seconds,
            "purged_keys": purged_redis,
            "cache_path": str(path),
        }
    log.info("materialized", extra={"extra_fields": run.details})
    return run.details


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Материализация признаков в online-хранилище")
    parser.add_argument("--observation-date", default=None, help="дата наблюдения (по умолчанию свежая)")
    parser.add_argument("--limit", type=int, default=None, help="ограничить число клиентов")
    parser.add_argument("--ttl", type=int, default=None, help="TTL ключа в секундах")
    args = parser.parse_args(argv)
    configure_logging(settings.api_log_level)
    details = materialize(args.observation_date, args.limit, args.ttl)
    print(json.dumps(details, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
