"""Доступ к БД: PostgreSQL в Docker-режиме и SQLite в локальном режиме.

Схемы PostgreSQL (`raw`, `cleaned`, `features`, `enriched`, `ml`, `audit`) в
SQLite эмулируются префиксом таблицы: `cleaned.invoices` -> `cleaned__invoices`.
Весь остальной код работает через `read_table` / `write_df`, поэтому разницы
между режимами не видит.
"""
from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pandas as pd
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine

from src.config import settings
from src.logging_conf import get_logger

log = get_logger("src.db")

_engine: Engine | None = None


def get_engine() -> Engine:
    """Единственный движок SQLAlchemy на процесс."""
    global _engine
    if _engine is None:
        url = settings.db_url
        kwargs: dict[str, Any] = {"future": True, "pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        _engine = create_engine(url, **kwargs)
        if _engine.dialect.name == "sqlite":
            _apply_sqlite_pragmas(_engine)
        log.info("engine created", extra={"extra_fields": {"dialect": _engine.dialect.name}})
    return _engine


def _apply_sqlite_pragmas(engine: Engine) -> None:
    """WAL + synchronous=NORMAL: ускоряет запись и не блокирует читателей."""
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _set_pragmas(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


def dispose_engine() -> None:
    """Закрывает пул соединений (нужно в тестах и при смене DSN)."""
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None


def is_sqlite() -> bool:
    return get_engine().dialect.name == "sqlite"


def table(schema: str, name: str) -> str:
    """Полное имя таблицы для текущего диалекта."""
    return f"{schema}__{name}" if is_sqlite() else f"{schema}.{name}"


def is_view(schema: str, name: str) -> bool:
    """Существует ли объект как VIEW (в PostgreSQL витрины описаны в `sql/schema.sql`)."""
    if is_sqlite():
        return False
    inspector = inspect(get_engine())
    return inspector.has_table(name, schema=schema) and name in inspector.get_view_names(
        schema=schema
    )


def json_param(value: Any) -> str:
    """JSON-параметр: строка для SQLite, jsonb-cast для PostgreSQL."""
    return json.dumps(value, ensure_ascii=False, default=str)


def _json_expr(placeholder: str = ":details") -> str:
    return placeholder if is_sqlite() else f"CAST({placeholder} AS jsonb)"


def json_expr(placeholder: str = ":details") -> str:
    """Публичный алиас для JSON-параметра (используется в реестре моделей)."""
    return _json_expr(placeholder)


def read_df(query: str, params: dict[str, Any] | None = None) -> pd.DataFrame:
    """SELECT -> DataFrame."""
    with get_engine().connect() as conn:
        return pd.read_sql(text(query), conn, params=params or {})


def read_table(
    schema: str,
    name: str,
    where: str | None = None,
    params: dict[str, Any] | None = None,
) -> pd.DataFrame:
    """Читает таблицу слоя целиком или с фильтром."""
    query = f"SELECT * FROM {table(schema, name)}"
    if where:
        query += f" WHERE {where}"
    return read_df(query, params)


def write_df(
    df: pd.DataFrame,
    schema: str,
    name: str,
    if_exists: str = "replace",
    index: bool = False,
) -> int:
    """Пишет DataFrame в слой (в SQLite — с префиксом схемы в имени таблицы).

    Режимы:
    * `replace` — таблица пересоздаётся по типам pandas (локальный режим: DDL нет);
    * `truncate` — `TRUNCATE` + `INSERT` в таблицу, созданную `sql/schema.sql`:
      сохраняются `bigserial`, `CHECK`, `UNIQUE` и индексы (PostgreSQL). Если
      таблицы нет (SQLite / первый запуск), режим деградирует до `replace`.
    """
    if is_sqlite():
        target, schema_arg = f"{schema}__{name}", None
    else:
        target, schema_arg = name, schema

    if if_exists == "truncate":
        if is_sqlite() or not inspect(get_engine()).has_table(target, schema=schema_arg):
            if_exists = "replace"
        else:
            qualified = target if schema_arg is None else f"{schema_arg}.{target}"
            with get_engine().begin() as conn:
                conn.execute(text(f"TRUNCATE TABLE {qualified}"))
                df.to_sql(
                    target,
                    conn,
                    schema=schema_arg,
                    if_exists="append",
                    index=index,
                    chunksize=2000,
                )
            log.info(
                "table written",
                extra={
                    "extra_fields": {
                        "layer": f"{schema}.{name}",
                        "rows": len(df),
                        "mode": "truncate",
                    }
                },
            )
            return len(df)

    df.to_sql(
        target,
        get_engine(),
        schema=schema_arg,
        if_exists=if_exists,
        index=index,
        chunksize=2000,
    )
    log.info(
        "table written",
        extra={"extra_fields": {"layer": f"{schema}.{name}", "rows": len(df), "mode": if_exists}},
    )
    return len(df)


def execute(sql: str, params: dict[str, Any] | None = None) -> None:
    """DDL/DML без результата."""
    with get_engine().begin() as conn:
        conn.execute(text(sql), params or {})


def execute_many(sql: str, rows: Sequence[dict[str, Any]]) -> int:
    """Пакетный DML (executemany)."""
    if not rows:
        return 0
    with get_engine().begin() as conn:
        conn.execute(text(sql), list(rows))
    return len(rows)


def fetch_all(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with get_engine().connect() as conn:
        result = conn.execute(text(sql), params or {})
        return [dict(row._mapping) for row in result]


def fetch_one(sql: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


def upsert(
    schema: str,
    name: str,
    rows: Sequence[dict[str, Any]],
    key_cols: Sequence[str],
) -> int:
    """INSERT ... ON CONFLICT DO UPDATE (одинаково работает в PG и SQLite)."""
    if not rows:
        return 0
    columns = list(rows[0].keys())
    conflict = ", ".join(key_cols)
    updates = [col for col in columns if col not in set(key_cols)]
    if updates:
        tail = "DO UPDATE SET " + ", ".join(f"{col} = EXCLUDED.{col}" for col in updates)
    else:
        tail = "DO NOTHING"
    sql = (
        f"INSERT INTO {table(schema, name)} ({', '.join(columns)}) "
        f"VALUES ({', '.join(':' + col for col in columns)}) "
        f"ON CONFLICT ({conflict}) {tail}"
    )
    return execute_many(sql, rows)


# --------------------------------------------------------------- схема и аудит
def utcnow_iso() -> str:
    """UTC-время строкой: одинаково хранится в SQLite и PostgreSQL."""
    return datetime.now(tz=UTC).isoformat(timespec="seconds")


_SQLITE_SYSTEM_DDL = [
    """
    CREATE TABLE IF NOT EXISTS audit__load_runs (
        run_id       INTEGER PRIMARY KEY AUTOINCREMENT,
        stage        TEXT    NOT NULL,
        source       TEXT,
        started_at   TEXT    NOT NULL,
        finished_at  TEXT,
        status       TEXT    NOT NULL DEFAULT 'running',
        rows_read    INTEGER NOT NULL DEFAULT 0,
        rows_written INTEGER NOT NULL DEFAULT 0,
        details      TEXT    NOT NULL DEFAULT '{}'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS features__processed_events (
        event_id     TEXT PRIMARY KEY,
        customer_id  INTEGER NOT NULL,
        processed_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS features__customer_realtime (
        customer_id   INTEGER PRIMARY KEY,
        orders_7d     INTEGER NOT NULL DEFAULT 0,
        orders_30d    INTEGER NOT NULL DEFAULT 0,
        orders_90d    INTEGER NOT NULL DEFAULT 0,
        revenue_7d    REAL    NOT NULL DEFAULT 0,
        revenue_30d   REAL    NOT NULL DEFAULT 0,
        revenue_90d   REAL    NOT NULL DEFAULT 0,
        last_order_at TEXT,
        last_event_id TEXT,
        updated_at    TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ml__model_versions (
        model_version          TEXT PRIMARY KEY,
        algorithm              TEXT NOT NULL,
        trained_at             TEXT NOT NULL,
        observation_date_train TEXT,
        observation_date_test  TEXT,
        hyperparams            TEXT NOT NULL DEFAULT '{}',
        metrics                TEXT NOT NULL DEFAULT '{}',
        decision_threshold     REAL,
        artifact_path          TEXT NOT NULL,
        feature_list           TEXT NOT NULL DEFAULT '[]',
        is_active              INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ml__predictions (
        prediction_id      INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id        INTEGER NOT NULL,
        model_version      TEXT    NOT NULL,
        scored_at          TEXT    NOT NULL,
        churn_probability  REAL    NOT NULL,
        decision_threshold REAL    NOT NULL,
        predicted_label    INTEGER NOT NULL,
        segment            TEXT,
        top_features       TEXT    NOT NULL DEFAULT '[]',
        latency_ms         REAL,
        request_source     TEXT
    )
    """,
]


def ensure_schema() -> None:
    """Создаёт системные таблицы (в локальном режиме) и проверяет схему в PG."""
    if is_sqlite():
        with get_engine().begin() as conn:
            for ddl in _SQLITE_SYSTEM_DDL:
                conn.execute(text(ddl))
        return
    probe = fetch_one(
        "SELECT to_regclass('audit.load_runs') AS reg, to_regclass('ml.model_versions') AS reg2"
    )
    if not probe or probe.get("reg") is None or probe.get("reg2") is None:
        raise RuntimeError(
            "Схема PostgreSQL не создана. Примените sql/schema.sql: "
            "psql -U churn -d churn -f sql/schema.sql (или scripts/init_db.ps1)"
        )


@dataclass
class RunContext:
    """Контекст одного ETL-запуска (пишется в audit.load_runs)."""

    run_id: int | None
    stage: str
    source: str | None = None
    rows_read: int = 0
    rows_written: int = 0
    details: dict[str, Any] = field(default_factory=dict)


def _finalize(run: RunContext, status: str, error: str | None = None) -> None:
    payload = dict(run.details)
    if error:
        payload["error"] = error
    sql = (
        f"UPDATE {table('audit', 'load_runs')} SET finished_at = :finished, status = :status, "
        f"rows_read = :rows_read, rows_written = :rows_written, "
        f"details = {_json_expr()} WHERE run_id = :run_id"
    )
    execute(
        sql,
        {
            "finished": utcnow_iso(),
            "status": status,
            "rows_read": int(run.rows_read),
            "rows_written": int(run.rows_written),
            "details": json_param(payload),
            "run_id": run.run_id,
        },
    )


@contextmanager
def run_log(stage: str, source: str | None = None) -> Iterator[RunContext]:
    """Журналирует запуск стадии: running -> success | failed (с текстом ошибки)."""
    ensure_schema()
    run = RunContext(run_id=None, stage=stage, source=source)
    sql = (
        f"INSERT INTO {table('audit', 'load_runs')} "
        f"(stage, source, started_at, status, rows_read, rows_written, details) "
        f"VALUES (:stage, :source, :started, 'running', 0, 0, {_json_expr()}) RETURNING run_id"
    )
    with get_engine().begin() as conn:
        result = conn.execute(
            text(sql),
            {
                "stage": stage,
                "source": source,
                "started": utcnow_iso(),
                "details": json_param({}),
            },
        )
        run.run_id = int(result.scalar_one())
    try:
        yield run
    except Exception as exc:
        _finalize(run, "failed", repr(exc))
        log.error("stage failed", extra={"extra_fields": {"stage": stage, "error": repr(exc)}})
        raise
    _finalize(run, "success")
    log.info(
        "stage done",
        extra={
            "extra_fields": {
                "stage": stage,
                "rows_read": run.rows_read,
                "rows_written": run.rows_written,
            }
        },
    )
