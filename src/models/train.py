"""Обучение модели оттока: кандидаты, кросс-валидация, порог, реестр (Блок 3).

Схема: обучение на снапшоте A (2011-06-01), проверка на out-of-time снапшоте B
(2011-09-01). Кандидаты сравниваются по PR-AUC на кросс-валидации внутри A,
порог подбирается по OOF-предсказаниям, метрики пишутся в реестр.

Запуск:
    python -m src.models.train                 # 3 кандидата, 5 фолдов
    python -m src.models.train --trials 30     # + Optuna для LightGBM
    python -m src.models.train --select logreg --no-register
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from src.config import settings
from src.features.snapshot import CATEGORICAL_FEATURES
from src.logging_conf import configure_logging, get_logger
from src.models import datasets as ds
from src.models import evaluate, registry

log = get_logger("src.models.train")
SEED = 42


def build_preprocessor(features: list[str], scale: bool = False) -> ColumnTransformer:
    """Числовые признаки как есть (или со стандартизацией), страна — one-hot."""
    categorical = [c for c in features if c in CATEGORICAL_FEATURES]
    numeric = [c for c in features if c not in categorical]
    return ColumnTransformer(
        [
            ("num", StandardScaler() if scale else "passthrough", numeric),
            (
                "cat",
                OneHotEncoder(handle_unknown="ignore", min_frequency=0.01, sparse_output=False),
                categorical,
            ),
        ],
        remainder="drop",
        verbose_feature_names_out=False,
    )


def build_candidates(features: list[str], seed: int = SEED) -> dict[str, Pipeline]:
    """Три кандидата: LightGBM (основной), логрегрессия (baseline), HistGBM (fallback)."""
    return {
        "lgbm": Pipeline(
            [
                ("prep", build_preprocessor(features)),
                (
                    "model",
                    LGBMClassifier(
                        n_estimators=300,
                        learning_rate=0.03,
                        num_leaves=15,
                        min_child_samples=60,
                        subsample=0.8,
                        subsample_freq=1,
                        colsample_bytree=0.7,
                        reg_lambda=5.0,
                        random_state=seed,
                        n_jobs=-1,
                        verbosity=-1,
                    ),
                ),
            ]
        ),
        "logreg": Pipeline(
            [
                ("prep", build_preprocessor(features, scale=True)),
                (
                    "model",
                    LogisticRegression(
                        C=0.1, max_iter=4000, class_weight="balanced", random_state=seed
                    ),
                ),
            ]
        ),
        "hgb": Pipeline(
            [
                ("prep", build_preprocessor(features)),
                (
                    "model",
                    HistGradientBoostingClassifier(
                        max_depth=6,
                        learning_rate=0.06,
                        max_iter=300,
                        l2_regularization=1.0,
                        random_state=seed,
                    ),
                ),
            ]
        ),
    }


def oof_predictions(
    pipeline: Pipeline,
    X: pd.DataFrame,
    y: pd.Series,
    folds: int = 5,
    groups: pd.Series | None = None,
) -> np.ndarray:
    """Out-of-fold вероятности.

    Если переданы `groups` (customer_id), используется StratifiedGroupKFold:
    один клиент не попадает одновременно в train и validation — иначе метрика
    завышается, потому что снапшоты одного клиента почти дубликаты.
    """
    oof = np.zeros(len(y), dtype="float64")
    if groups is not None:
        from sklearn.model_selection import StratifiedGroupKFold

        splitter = StratifiedGroupKFold(n_splits=folds, shuffle=True, random_state=SEED)
        splits = splitter.split(X, y, groups=groups)
    else:
        splitter = StratifiedKFold(n_splits=folds, shuffle=True, random_state=SEED)
        splits = splitter.split(X, y)

    for fold, (train_idx, valid_idx) in enumerate(splits, start=1):
        model = clone(pipeline)
        model.fit(X.iloc[train_idx], y.iloc[train_idx])
        oof[valid_idx] = model.predict_proba(X.iloc[valid_idx])[:, 1]
        log.info("fold done", extra={"extra_fields": {"fold": fold, "rows": int(len(valid_idx))}})
    return oof


def tune_lgbm(train: ds.Dataset, trials: int, folds: int = 3) -> dict:
    """Optuna-подбор гиперпараметров LightGBM по PR-AUC (опционально)."""
    import optuna

    optuna.logging.set_verbosity(optuna.logging.WARNING)

    def objective(trial: optuna.Trial) -> float:
        params = {
            "n_estimators": trial.suggest_int("n_estimators", 200, 900, step=100),
            "learning_rate": trial.suggest_float("learning_rate", 0.01, 0.15, log=True),
            "num_leaves": trial.suggest_int("num_leaves", 15, 63),
            "min_child_samples": trial.suggest_int("min_child_samples", 10, 60),
            "subsample": trial.suggest_float("subsample", 0.6, 1.0),
            "colsample_bytree": trial.suggest_float("colsample_bytree", 0.6, 1.0),
            "reg_lambda": trial.suggest_float("reg_lambda", 1e-3, 10.0, log=True),
        }
        pipeline = Pipeline(
            [
                ("prep", build_preprocessor(train.features)),
                ("model", LGBMClassifier(**params, subsample_freq=1, random_state=SEED, verbosity=-1)),
            ]
        )
        oof = oof_predictions(pipeline, train.X, train.y, folds=folds)
        return float(evaluate.compute_metrics(train.y, oof, 0.5)["pr_auc"])

    study = optuna.create_study(direction="maximize", study_name="churn_lgbm")
    study.optimize(objective, n_trials=trials, show_progress_bar=False)
    log.info("optuna finished", extra={"extra_fields": dict(study.best_params)})
    return dict(study.best_params)


def train_and_register(
    folds: int = 5,
    trials: int = 0,
    select: str | None = None,
    register: bool = True,
    train_date: str | None = None,
    test_date: str | None = None,
) -> dict:
    """Полный цикл: данные -> кандидаты -> выбор -> порог -> тест -> реестр.

    Кандидаты сравниваются на **последней обучающей дате** (time-based validation):
    обучаем на более ранних снапшотах, валидируем на самом свежем, который
    всё ещё раньше теста. Это честнее случайной кросс-валидации: модель
    проверяется на будущем, а не на «соседних» строках.

    `train_date` — верхняя граница обучающей истории (включительно), `test_date` —
    out-of-time срез. По умолчанию `test_date` берётся из `OBSERVATION_DATE_TEST`,
    а `train_date` не ограничивает историю (используются все срезы раньше теста).
    """
    frame = ds.load_training_set()
    test_date = test_date or settings.observation_date_test.isoformat()
    test_frame = frame[frame["observation_date"] == test_date]
    if test_frame.empty:
        dates = sorted(frame["observation_date"].unique())
        raise RuntimeError(
            f"В витрине нет тестовой даты {test_date}; есть: {dates}. "
            "Выполните python -m src.data.etl --step features"
        )
    # `train_date` — верхняя граница обучающей истории (включительно): срезы
    # позже неё не участвуют ни в fit, ни в валидации, тест берётся отдельно.
    train_frame = frame[frame["observation_date"] < test_date]
    if train_date:
        train_frame = train_frame[train_frame["observation_date"] <= train_date]
        if train_frame.empty:
            dates = sorted(frame["observation_date"].unique())
            raise RuntimeError(
                f"Нет обучающих снапшотов до {train_date}; есть: {dates}"
            )
    train_dates = sorted(train_frame["observation_date"].unique())
    if len(train_dates) < 2:
        raise RuntimeError(
            "Нужно минимум две обучающие даты для time-based валидации; "
            f"есть: {train_dates}. Выполните python -m src.data.etl --step features"
        )
    val_date = str(train_dates[-1])
    fit_frame = train_frame[train_frame["observation_date"] < val_date]
    val_frame = train_frame[train_frame["observation_date"] == val_date]

    columns = ds.feature_columns(frame)
    fit_ds = ds.to_dataset(fit_frame, columns)
    val_ds = ds.to_dataset(val_frame, columns)
    test_ds = ds.to_dataset(test_frame, columns)
    fit_ds, val_ds = ds.winsorize(fit_ds, val_ds)
    fit_ds, test_ds = ds.winsorize(fit_ds, test_ds)
    log.info(
        "datasets ready",
        extra={
            "extra_fields": {
                "fit_rows": len(fit_ds),
                "val_rows": len(val_ds),
                "test_rows": len(test_ds),
                "val_date": val_date,
                "test_date": test_date,
                "features": len(columns),
            }
        },
    )

    candidates = build_candidates(fit_ds.features)
    if trials > 0:
        best_params = tune_lgbm(fit_ds, trials, folds=min(folds, 3))
        candidates["lgbm"].set_params(**{f"model__{key}": value for key, value in best_params.items()})
    else:
        best_params = {}
    if select:
        candidates = {select: candidates[select]}

    scores: dict[str, dict] = {}
    for name, pipeline in candidates.items():
        model = clone(pipeline).fit(fit_ds.X, fit_ds.y)
        val_proba = model.predict_proba(val_ds.X)[:, 1]
        pr_auc = evaluate.compute_metrics(val_ds.y, val_proba, 0.5)["pr_auc"]
        threshold, at_threshold = evaluate.tune_threshold(val_ds.y, val_proba)
        scores[name] = {
            "val_pr_auc": pr_auc,
            "val_roc_auc": evaluate.compute_metrics(val_ds.y, val_proba, threshold)["roc_auc"],
            "val_threshold": threshold,
            "val_at_threshold": at_threshold,
            "val_lift_at_10": evaluate.lift_at_fraction(val_ds.y, val_proba, 0.10),
        }
        log.info("candidate scored", extra={"extra_fields": {"name": name, **scores[name]}})

    best_name = max(scores, key=lambda key: scores[key]["val_pr_auc"])
    threshold = float(scores[best_name]["val_threshold"])

    # финальная модель учится на ВСЕХ обучающих датах (fit + validation), тест не участвует
    train_ds = ds.to_dataset(train_frame, columns)
    _, train_ds = ds.winsorize(fit_ds, train_ds)
    best_pipeline = clone(candidates[best_name]).fit(train_ds.X, train_ds.y)

    proba_test = best_pipeline.predict_proba(test_ds.X)[:, 1]
    metrics = evaluate.compute_metrics(test_ds.y, proba_test, threshold)
    metrics["lift_at_10"] = evaluate.lift_at_fraction(test_ds.y, proba_test, 0.10)

    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M")
    version = f"{best_name}_{stamp}"
    payload = {
        "version": version,
        "algorithm": best_name,
        "model": best_pipeline,
        "features": train_ds.features,
        "threshold": threshold,
        "metrics": metrics,
        "validation": scores[best_name],
        "hyperparams": best_params or scores[best_name],
        "trained_at": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        "observation_date_train": f"{train_dates[0]}..{val_date}",
        "observation_date_test": test_date,
        "base_rate_train": round(fit_ds.positive_rate, 4),
        "base_rate_test": round(test_ds.positive_rate, 4),
    }
    artifact = registry.save_artifact(version, payload)
    if register:
        # В реестре колонка `observation_date_train` объявлена как date, поэтому
        # пишем самый ранний обучающий срез; полный диапазон остаётся в артефакте
        # (`payload["observation_date_train"]`) и в отчёте метрик.
        registry.register(
            version=version,
            algorithm=best_name,
            metrics=metrics,
            hyperparams={"validation": scores, "optuna": best_params},
            threshold=threshold,
            artifact=str(artifact),
            feature_list=train_ds.features,
            observation_date_train=str(train_dates[0]),
            observation_date_test=test_date,
        )
        registry.activate(version)

    report = evaluate.save_metrics_report(
        version,
        metrics,
        extra={
            "candidates": scores,
            "selected": best_name,
            "n_fit": len(fit_ds),
            "n_train_final": len(train_ds),
            "n_val": len(val_ds),
            "n_test": len(test_ds),
            "val_date": val_date,
            "test_date": test_date,
        },
    )
    chart = evaluate.plot_pr_curve(test_ds.y, proba_test, threshold, version)

    print("\n=== Кандидаты (валидация на снапшоте", val_date, ") ===")
    print(pd.DataFrame(scores).T.to_string())
    print("\n=== Out-of-time метрики (снапшот", test_date, ") ===")
    print(pd.DataFrame([metrics]).T.rename(columns={0: version}).to_string())
    print(f"\nверсия: {version}\nартефакт: {artifact}\nотчёт: {report}\nграфик: {chart}")
    return {"version": version, "metrics": metrics, "artifact": str(artifact), "candidates": scores}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Обучение модели оттока")
    parser.add_argument("--folds", type=int, default=5, help="фолдов кросс-валидации")
    parser.add_argument("--trials", type=int, default=0, help="итераций Optuna (0 = без подбора)")
    parser.add_argument("--select", choices=["lgbm", "logreg", "hgb"], default=None)
    parser.add_argument("--no-register", action="store_true", help="не писать в реестр")
    parser.add_argument("--train-date", default=None)
    parser.add_argument("--test-date", default=None)
    args = parser.parse_args(argv)

    configure_logging(settings.api_log_level)
    train_and_register(
        folds=args.folds,
        trials=args.trials,
        select=args.select,
        register=not args.no_register,
        train_date=args.train_date,
        test_date=args.test_date,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

