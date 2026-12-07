"""Реестр версий моделей: `ml.model_versions` + артефакты joblib.

Инвариант: ровно одна активная версия (`is_active = true`), её и берёт API.
"""
from __future__ import annotations

import json
from typing import Any

import joblib
import pandas as pd
from sqlalchemy import text

from src.config import settings
from src.db import (
    ensure_schema,
    fetch_all,
    fetch_one,
    get_engine,
    is_sqlite,
    json_expr,
    table,
    utcnow_iso,
)
from src.logging_conf import get_logger

log = get_logger("src.models.registry")


def artifact_path(version: str):
    """Путь артефакта версии: models/<version>.joblib."""
    return settings.model_path / f"{version}.joblib"


def save_artifact(version: str, payload: dict[str, Any]):
    """Сохраняет модель + метаданные (порог, список фич, метрики)."""
    path = artifact_path(version)
    joblib.dump(payload, path, compress=3)
    log.info("artifact saved", extra={"extra_fields": {"version": version, "path": str(path)}})
    return path


def load_artifact(version: str | None = None) -> dict[str, Any]:
    """Загружает артефакт: указанной версии, активной из реестра или последней."""
    resolved = version or get_active_version()
    path = artifact_path(resolved) if resolved else None
    if path is None or not path.exists():
        candidates = sorted(
            settings.model_path.glob("*.joblib"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        if not candidates:
            raise FileNotFoundError(
                f"В {settings.model_path} нет артефактов: сначала обучите модель "
                "(python -m src.models.train)"
            )
        path = candidates[0]
    payload = joblib.load(path)
    payload.setdefault("path", str(path))
    return payload


def register(
    version: str,
    algorithm: str,
    metrics: dict[str, Any],
    hyperparams: dict[str, Any],
    threshold: float,
    artifact: str,
    feature_list: list[str],
    observation_date_train: str | None = None,
    observation_date_test: str | None = None,
    trained_at: str | None = None,
) -> None:
    """Пишет/обновляет запись о версии (идемпотентно по model_version).

    `trained_at` берётся из артефакта, если передан; иначе при вставке — текущее
    время. При повторной синхронизации уже известной версии время обучения не
    подменяется на «сейчас» (иначе история версий теряет порядок).
    """
    ensure_schema()
    exists = fetch_one(
        f"SELECT model_version FROM {table('ml', 'model_versions')} WHERE model_version = :v",
        {"v": version},
    )
    values = {
        "model_version": version,
        "algorithm": algorithm,
        "observation_date_train": observation_date_train,
        "observation_date_test": observation_date_test,
        "hyperparams": json.dumps(hyperparams, ensure_ascii=False, default=str),
        "metrics": json.dumps(metrics, ensure_ascii=False, default=str),
        "decision_threshold": float(threshold),
        "artifact_path": artifact,
        "feature_list": json.dumps(feature_list, ensure_ascii=False),
    }
    if trained_at or not exists:
        values["trained_at"] = trained_at or utcnow_iso()
    columns = ", ".join(values)
    placeholders = ", ".join(
        f"{json_expr(':' + key)}" if key in {"hyperparams", "metrics", "feature_list"} else f":{key}"
        for key in values
    )
    if exists:
        assignments = ", ".join(
            f"{key} = {json_expr(':' + key)}" if key in {"hyperparams", "metrics", "feature_list"}
            else f"{key} = :{key}"
            for key in values
            if key != "model_version"
        )
        sql = f"UPDATE {table('ml', 'model_versions')} SET {assignments} WHERE model_version = :model_version"
    else:
        sql = f"INSERT INTO {table('ml', 'model_versions')} ({columns}) VALUES ({placeholders})"
    with get_engine().begin() as conn:
        conn.execute(text(sql), values)
    log.info("model registered", extra={"extra_fields": {"version": version, "metrics": metrics}})


def activate(version: str) -> None:
    """Делает версию активной, снимая флаг с остальных (одной транзакцией)."""
    ensure_schema()
    target = table("ml", "model_versions")
    true_value, false_value = (1, 0) if is_sqlite() else ("TRUE", "FALSE")
    with get_engine().begin() as conn:
        present = conn.execute(
            text(f"SELECT COUNT(*) FROM {target} WHERE model_version = :v"), {"v": version}
        ).scalar_one()
        if not present:
            raise KeyError(f"Версия {version} не зарегистрирована")
        conn.execute(text(f"UPDATE {target} SET is_active = {false_value}"))
        conn.execute(
            text(f"UPDATE {target} SET is_active = {true_value} WHERE model_version = :v"),
            {"v": version},
        )
    log.info("model activated", extra={"extra_fields": {"version": version}})


def get_active_version() -> str | None:
    """Версия, помеченная активной (None, если реестр пуст)."""
    try:
        row = fetch_one(
            f"SELECT model_version FROM {table('ml', 'model_versions')} WHERE is_active"
        )
    except Exception:  # noqa: BLE001 - БД может быть ещё не создана
        return None
    if row is None:
        row = fetch_one(
            f"SELECT model_version FROM {table('ml', 'model_versions')} "
            "ORDER BY trained_at DESC LIMIT 1"
        )
    return row["model_version"] if row else None


def list_versions() -> pd.DataFrame:
    """История версий с распарсенными метриками."""
    rows = fetch_all(f"SELECT * FROM {table('ml', 'model_versions')} ORDER BY trained_at DESC")
    if not rows:
        return pd.DataFrame(columns=["model_version", "algorithm", "decision_threshold", "is_active"])
    frame = pd.DataFrame(rows)
    for column in ("metrics", "hyperparams", "feature_list"):
        if column in frame.columns:
            frame[column] = frame[column].map(
                lambda value: json.loads(value) if isinstance(value, str) else value
            )
    return frame
