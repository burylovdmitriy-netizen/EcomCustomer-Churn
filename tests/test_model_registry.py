"""Реестр моделей: артефакты, регистрация версий, активация (Блоки 3.3, 5.1)."""
from __future__ import annotations

import pytest
from src.models import registry

ARTIFACT = {
    "version": "v1",
    "algorithm": "logreg",
    "model": "stub",
    "features": ["recency_days", "country"],
    "threshold": 0.55,
    "metrics": {"pr_auc": 0.6},
}


def test_save_and_load_artifact() -> None:
    path = registry.save_artifact("v1", dict(ARTIFACT))
    assert path.exists()

    loaded = registry.load_artifact("v1")
    assert loaded["version"] == "v1"
    assert loaded["threshold"] == pytest.approx(0.55)
    assert loaded["path"].endswith("v1.joblib")


def test_register_activate_and_list() -> None:
    common = {
        "algorithm": "logreg",
        "hyperparams": {"C": 0.1},
        "feature_list": ["recency_days", "country"],
        "observation_date_train": "2011-06-01",
        "observation_date_test": "2011-09-01",
    }
    registry.register("v1", metrics={"pr_auc": 0.60}, threshold=0.55, artifact="v1.joblib", **common)
    registry.register("v2", metrics={"pr_auc": 0.65}, threshold=0.60, artifact="v2.joblib", **common)
    registry.activate("v2")

    assert registry.get_active_version() == "v2"

    frame = registry.list_versions()
    assert {"v1", "v2"} <= set(frame["model_version"])
    active = frame.loc[frame["is_active"].astype(bool), "model_version"].tolist()
    assert active == ["v2"]
    metrics = frame.loc[frame["model_version"] == "v2", "metrics"].iloc[0]
    assert metrics["pr_auc"] == pytest.approx(0.65)


def test_register_is_idempotent() -> None:
    registry.register(
        "v3",
        algorithm="lgbm",
        metrics={"pr_auc": 0.7},
        hyperparams={"n_estimators": 300},
        threshold=0.6,
        artifact="v3.joblib",
        feature_list=["recency_days"],
    )
    registry.register(
        "v3",
        algorithm="lgbm",
        metrics={"pr_auc": 0.71},
        hyperparams={"n_estimators": 400},
        threshold=0.61,
        artifact="v3.joblib",
        feature_list=["recency_days"],
    )
    frame = registry.list_versions()
    rows = frame[frame["model_version"] == "v3"]
    assert len(rows) == 1
    assert rows["metrics"].iloc[0]["pr_auc"] == pytest.approx(0.71)


def test_register_keeps_trained_at_on_resync() -> None:
    """Повторная синхронизация не подменяет время обучения на «сейчас»."""
    common = {
        "algorithm": "logreg",
        "hyperparams": {},
        "feature_list": ["recency_days"],
        "artifact": "v5.joblib",
        "threshold": 0.5,
    }
    registry.register(
        "v5", metrics={"pr_auc": 0.5}, trained_at="2011-06-01T10:00:00+00:00", **common
    )
    registry.register("v5", metrics={"pr_auc": 0.51}, **common)

    frame = registry.list_versions()
    row = frame.loc[frame["model_version"] == "v5"].iloc[0]
    assert str(row["trained_at"]).startswith("2011-06-01")
    assert row["metrics"]["pr_auc"] == pytest.approx(0.51)


def test_activate_unknown_version_raises() -> None:
    with pytest.raises(KeyError):
        registry.activate("never_registered")


def test_load_artifact_falls_back_to_latest() -> None:
    registry.save_artifact("v9", {**ARTIFACT, "version": "v9"})
    loaded = registry.load_artifact()
    assert loaded["version"] in {"v1", "v9"}
