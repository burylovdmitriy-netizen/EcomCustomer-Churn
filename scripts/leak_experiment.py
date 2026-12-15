"""Вариант B: намеренная утечка данных («подглядывание») — демонстрация завышенных метрик.

Скрипт строит заведомо «дырявый» пайплайн и показывает, как PR-AUC вырастает
с ~0.64 (честный вариант A) до ~0.99, если нарушить четыре правила:

* **L1** — добавить в признаки агрегаты из будущего окна (после `observation_date`):
  заказы/выручка за первые 30 дней, заказы/выручка за весь 90-дневный горизонт и
  «дней до следующей покупки» (это буквально источник метки);
* **L2** — заменить out-of-time split на случайный (`train_test_split`), из-за чего
  один и тот же клиент попадает и в train, и в test;
* **L3** — обучить препроцессинг (scaler / one-hot) на train+test;
* **L4** — выбрать модель и порог по тестовой выборке и на ней же отчитаться.

Пайплайн продакшена (`src/models/train.py`, `python -m src.models.train`) не меняется:
этот скрипт — учебный контрпример «как делать нельзя» и источник цифр для отчёта.

Запуск::

    python -m scripts.leak_experiment
    python -m scripts.leak_experiment --levels partial full --out reports/ab_B.json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin, clone
from sklearn.metrics import average_precision_score
from sklearn.model_selection import StratifiedKFold, train_test_split
from sklearn.pipeline import Pipeline

from src.config import settings
from src.data.etl import build_cleaned, default_observation_dates
from src.data.load_raw import read_source
from src.features.snapshot import build_labels, build_snapshot
from src.logging_conf import configure_logging
from src.models import datasets as ds
from src.models import evaluate, train

SEED = train.SEED
HORIZON_DAYS = int(settings.label_horizon_days)
LEVELS = ("random", "partial", "full")

PARTIAL_LEAK = [
    "leak_orders_next_30d",
    "leak_revenue_next_30d",
    "leak_active_days_next_30d",
]
FULL_LEAK = [
    *PARTIAL_LEAK,
    "leak_orders_next_90d",
    "leak_revenue_next_90d",
    "leak_days_to_next_purchase",
]
LEVEL_TITLES = {
    "random": "B-0: только случайный split + препроцессинг на train+test",
    "partial": "B-1: + подглядывание в первые 30 дней будущего",
    "full": "B-2: + всё окно метки (метка скопирована в признак)",
}


def leak_columns_for(level: str) -> list[str]:
    """Какие «дырявые» признаки включить на данном уровне утечки."""
    if level == "random":
        return []
    if level == "partial":
        return PARTIAL_LEAK
    if level == "full":
        return FULL_LEAK
    raise KeyError(f"неизвестный уровень утечки: {level}")


def load_invoices() -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Читает исходный CSV и повторяет очистку ETL (без БД)."""
    raw = read_source(settings.path(settings.raw_csv))
    sales, returns, _customers, stats = build_cleaned(raw)

    invoices = sales.copy()
    invoices["invoice_date"] = pd.to_datetime(invoices["invoice_date"])
    invoices["customer_id"] = pd.to_numeric(invoices["customer_id"], errors="coerce").astype("Int64")
    invoices["line_amount"] = pd.to_numeric(invoices["line_amount"], errors="coerce")

    returns = returns.copy()
    returns["invoice_date"] = pd.to_datetime(returns["invoice_date"])
    returns["customer_id"] = pd.to_numeric(returns["customer_id"], errors="coerce").astype("Int64")
    returns["refund_amount"] = pd.to_numeric(returns["refund_amount"], errors="coerce").abs()
    return invoices, returns, stats


def future_features(
    invoices: pd.DataFrame, observation: pd.Timestamp, horizon: int = HORIZON_DAYS
) -> pd.DataFrame:
    """L1: агрегаты по будущему окну `(observation; observation + horizon]`.

    В проде этих чисел на дату скоринга не существует — именно поэтому метрики
    с ними не имеют отношения к реальному качеству модели.
    """
    window_end = observation + pd.Timedelta(days=horizon)
    future = invoices[
        (invoices["invoice_date"] > observation) & (invoices["invoice_date"] <= window_end)
    ]
    per_invoice = (
        future.groupby(["customer_id", "invoice_no"], observed=True)
        .agg(date=("invoice_date", "min"), amount=("line_amount", "sum"))
        .reset_index()
    )
    first_30 = per_invoice[per_invoice["date"] <= observation + pd.Timedelta(days=30)]
    all_by_customer = per_invoice.groupby("customer_id", observed=True)
    first_30_by_customer = first_30.groupby("customer_id", observed=True)

    out = pd.DataFrame(
        {
            "leak_orders_next_30d": first_30_by_customer.size(),
            "leak_revenue_next_30d": first_30_by_customer["amount"].sum(),
            "leak_active_days_next_30d": first_30_by_customer["date"].nunique(),
            "leak_orders_next_90d": all_by_customer.size(),
            "leak_revenue_next_90d": all_by_customer["amount"].sum(),
        }
    )
    days_to_next = (all_by_customer["date"].min() - observation).dt.days
    out["leak_days_to_next_purchase"] = days_to_next.fillna(horizon + 1)
    return out.fillna(0.0)


def build_frame(invoices: pd.DataFrame, returns: pd.DataFrame) -> pd.DataFrame:
    """Снапшоты + метки на всех датах наблюдения, плюс L1-признаки из будущего."""
    frames = []
    for value in default_observation_dates():
        observation = pd.Timestamp(value).normalize()
        snapshot = build_snapshot(observation, invoices=invoices, returns=returns)
        labels = build_labels(observation, invoices=invoices)
        frame = snapshot.merge(
            labels[["customer_id", "days_to_next_purchase", "is_churned"]],
            on="customer_id",
            how="inner",
        )
        frame["observation_date"] = observation.date().isoformat()
        frame["target"] = frame["is_churned"].astype(int)
        frame = frame.merge(
            future_features(invoices, observation),
            left_on="customer_id",
            right_index=True,
            how="left",
        )
        frames.append(frame)
    rows = pd.concat(frames, ignore_index=True)
    rows[FULL_LEAK] = rows[FULL_LEAK].astype("float64").fillna(0.0)
    return rows


def build_dataset(rows: pd.DataFrame, level: str) -> ds.Dataset:
    """Матрица X/y: честные признаки + «дырявые» колонки выбранного уровня."""
    columns = [*ds.feature_columns(rows), *leak_columns_for(level)]
    return ds.to_dataset(rows, columns)


class FrozenPreprocessor(BaseEstimator, TransformerMixin):
    """Уже обученный препроцессор: L3 — статистики посчитаны на train+test.

    `fit()` намеренно ничего не делает: scaler и one-hot «подсмотрели» тест
    до начала обучения.
    """

    def __init__(self, transformer: BaseEstimator) -> None:
        self.transformer = transformer

    def fit(self, X: pd.DataFrame, y: pd.Series | None = None) -> FrozenPreprocessor:
        return self

    def transform(self, X: pd.DataFrame) -> np.ndarray:
        return self.transformer.transform(X)

    def get_feature_names_out(self, input_features=None) -> np.ndarray:
        return self.transformer.get_feature_names_out(input_features)


def random_split(
    dataset: ds.Dataset, seed: int = SEED, test_size: float = 0.3
) -> tuple[ds.Dataset, ds.Dataset]:
    """L2: случайное деление вместо out-of-time — клиенты попадают в оба набора."""
    index = np.arange(len(dataset))
    fit_idx, test_idx = train_test_split(
        index, test_size=test_size, stratify=dataset.y, random_state=seed
    )

    def take(rows: np.ndarray) -> ds.Dataset:
        return ds.Dataset(
            X=dataset.X.iloc[rows],
            y=dataset.y.iloc[rows],
            ids=dataset.ids.iloc[rows],
            observation_date=dataset.observation_date,
            features=list(dataset.features),
        )

    return take(fit_idx), take(test_idx)


def cv_pr_auc(
    preprocessor: BaseEstimator,
    model: BaseEstimator,
    X: pd.DataFrame,
    y: pd.Series,
    folds: int = 5,
    seed: int = SEED,
) -> tuple[float, float]:
    """Кросс-валидация поверх «замороженного» препроцессинга (тоже видела тест)."""
    splitter = StratifiedKFold(n_splits=folds, shuffle=True, random_state=seed)
    scores: list[float] = []
    for fit_idx, val_idx in splitter.split(X, y):
        pipeline = Pipeline([("prep", FrozenPreprocessor(preprocessor)), ("model", clone(model))])
        pipeline.fit(X.iloc[fit_idx], y.iloc[fit_idx])
        proba = pipeline.predict_proba(X.iloc[val_idx])[:, 1]
        scores.append(float(average_precision_score(y.iloc[val_idx], proba)))
    return round(float(np.mean(scores)), 4), round(float(np.std(scores)), 4)


def lgbm_importance(dataset: ds.Dataset, seed: int = SEED, top: int = 5) -> list[dict]:
    """Важности LightGBM (gain) на всех данных: train+test — ещё один слой L3/L4."""
    pipeline = train.build_candidates(list(dataset.features), seed=seed)["lgbm"]
    preprocessor = pipeline.named_steps["prep"]
    preprocessor.fit(dataset.X)
    pipeline.steps[0] = ("prep", FrozenPreprocessor(preprocessor))
    pipeline.fit(dataset.X, dataset.y)
    names = list(preprocessor.get_feature_names_out())
    gains = np.asarray(
        pipeline.named_steps["model"].booster_.feature_importance(importance_type="gain"),
        dtype=float,
    )
    total = float(gains.sum()) or 1.0
    order = np.argsort(gains)[::-1][:top]
    return [
        {"feature": names[index], "gain_share": round(float(gains[index] / total), 4)}
        for index in order
    ]


def correlations(dataset: ds.Dataset, top: int = 5) -> list[dict]:
    """Топ-корреляций признаков с таргетом: |corr| > 0.8 — красный флаг утечки."""
    numeric = dataset.X.select_dtypes(include=[np.number])
    target = dataset.y.astype(float)
    scores = numeric.apply(lambda column: column.corr(target)).dropna()
    order = scores.abs().sort_values(ascending=False).index[:top]
    return [{"feature": name, "corr": round(float(scores[name]), 4)} for name in order]


def overlap(fit_ds: ds.Dataset, test_ds: ds.Dataset) -> dict:
    """Сколько клиентов теста модель уже видела в обучении (L2 в цифрах)."""
    fit_ids = {int(value) for value in fit_ds.ids}
    test_ids = test_ds.ids.astype("int64")
    shared_rows = test_ids.isin(fit_ids)
    return {
        "fit_rows": len(fit_ds),
        "test_rows": len(test_ds),
        "test_customers": int(test_ids.nunique()),
        "shared_customers": len(fit_ids & {int(value) for value in test_ids}),
        "share_test_rows_with_known_customer": round(float(shared_rows.mean()), 4)
        if len(test_ds)
        else 0.0,
    }


def evaluate_level(
    dataset: ds.Dataset,
    level: str,
    algorithms: tuple[str, ...] = ("lgbm", "logreg", "hgb"),
    seed: int = SEED,
    fold_count: int = 5,
) -> dict:
    """Полный «дырявый» цикл одного уровня: L2 + L3 + L4 и все метрики на тесте."""
    fit_ds, test_ds = random_split(dataset, seed=seed)
    candidates = train.build_candidates(list(dataset.features), seed=seed)
    pipelines: dict[str, Pipeline] = {}
    for name in algorithms:
        pipeline = candidates[name]
        preprocessor = pipeline.named_steps["prep"]
        preprocessor.fit(pd.concat([fit_ds.X, test_ds.X], axis=0))  # L3
        pipeline.steps[0] = ("prep", FrozenPreprocessor(preprocessor))
        pipeline.fit(fit_ds.X, fit_ds.y)
        pipelines[name] = pipeline

    test_probas = {
        name: pipeline.predict_proba(test_ds.X)[:, 1] for name, pipeline in pipelines.items()
    }
    candidate_scores = {
        name: round(float(average_precision_score(test_ds.y, proba)), 4)
        for name, proba in test_probas.items()
    }
    best = max(candidate_scores, key=lambda key: candidate_scores[key])  # L4: выбор по тесту
    proba = test_probas[best]
    threshold, at_threshold = evaluate.tune_threshold(
        test_ds.y, proba
    )  # L4: порог тоже подогнан по тесту
    metrics = evaluate.compute_metrics(test_ds.y, proba, threshold)
    metrics["lift_at_10"] = evaluate.lift_at_fraction(test_ds.y, proba, 0.10)
    metrics["lift_at_20"] = evaluate.lift_at_fraction(test_ds.y, proba, 0.20)
    at_half = evaluate.compute_metrics(test_ds.y, proba, 0.5)
    at_half["lift_at_10"] = evaluate.lift_at_fraction(test_ds.y, proba, 0.10)

    best_prep = pipelines[best].named_steps["prep"]
    cv_mean, cv_std = cv_pr_auc(
        best_prep.transformer,
        pipelines[best].named_steps["model"],
        fit_ds.X,
        fit_ds.y,
        folds=fold_count,
        seed=seed,
    )
    return {
        "level": level,
        "title": LEVEL_TITLES[level],
        "algorithm": best,
        "n_features": len(dataset.features),
        "features": list(dataset.features),
        "leak_features": leak_columns_for(level),
        "candidate_test_pr_auc": candidate_scores,
        "cv_pr_auc": cv_mean,
        "cv_pr_auc_std": cv_std,
        "metrics": metrics,
        "at_0.5": at_half,
        "at_threshold": at_threshold,
        "importance": lgbm_importance(dataset, seed=seed),
        "correlations": correlations(dataset),
        "overlap": overlap(fit_ds, test_ds),
        "_y": test_ds.y.to_numpy(),
        "_proba": proba,
    }


def honest_baseline(
    rows: pd.DataFrame,
    algorithms: tuple[str, ...] = ("lgbm", "logreg", "hgb"),
    seed: int = SEED,
    fold_count: int = 5,
) -> dict:
    """Вариант A для сравнения: out-of-time split, порог только по validation."""
    test_date = settings.observation_date_test.isoformat()
    columns = ds.feature_columns(rows)
    train_raw = rows[rows["observation_date"] < test_date]
    test_raw = rows[rows["observation_date"] == test_date]
    if train_raw.empty or test_raw.empty:
        raise RuntimeError(f"нет строк до/на тестовую дату {test_date}")
    val_date = sorted(train_raw["observation_date"].unique())[-1]
    fit_raw = train_raw[train_raw["observation_date"] < val_date]
    val_raw = train_raw[train_raw["observation_date"] == val_date]

    fit_ds = ds.to_dataset(fit_raw, columns)
    val_ds = ds.to_dataset(val_raw, columns)
    test_ds = ds.to_dataset(test_raw, columns)
    fit_ds, val_ds = ds.winsorize(fit_ds, val_ds)  # type: ignore[misc]
    fit_ds, test_ds = ds.winsorize(fit_ds, test_ds)  # type: ignore[misc]

    candidates = train.build_candidates(fit_ds.features, seed=seed)
    scores: dict[str, dict] = {}
    for name in algorithms:
        model = clone(candidates[name]).fit(fit_ds.X, fit_ds.y)
        proba = model.predict_proba(val_ds.X)[:, 1]
        threshold, _ = evaluate.tune_threshold(val_ds.y, proba)
        scores[name] = {
            "val_pr_auc": round(float(average_precision_score(val_ds.y, proba)), 4),
            "val_threshold": round(float(threshold), 4),
        }
    best = max(scores, key=lambda key: scores[key]["val_pr_auc"])

    train_ds = ds.to_dataset(train_raw, columns)
    train_ds, _ = ds.winsorize(fit_ds, train_ds)  # type: ignore[misc]
    model = clone(candidates[best]).fit(train_ds.X, train_ds.y)
    proba = model.predict_proba(test_ds.X)[:, 1]
    threshold = float(scores[best]["val_threshold"])
    metrics = evaluate.compute_metrics(test_ds.y, proba, threshold)
    metrics["lift_at_10"] = evaluate.lift_at_fraction(test_ds.y, proba, 0.10)
    metrics["lift_at_20"] = evaluate.lift_at_fraction(test_ds.y, proba, 0.20)
    at_half = evaluate.compute_metrics(test_ds.y, proba, 0.5)
    at_half["lift_at_10"] = evaluate.lift_at_fraction(test_ds.y, proba, 0.10)

    oof = train.oof_predictions(clone(candidates[best]), train_ds.X, train_ds.y, folds=fold_count)
    return {
        "level": "honest",
        "title": f"A: честный out-of-time (test {test_date})",
        "algorithm": best,
        "n_features": len(columns),
        "features": list(columns),
        "candidate_val_pr_auc": scores,
        "cv_pr_auc": round(float(average_precision_score(train_ds.y, oof)), 4),
        "metrics": metrics,
        "at_0.5": at_half,
        "val_date": val_date,
        "test_date": test_date,
        "_y": test_ds.y.to_numpy(),
        "_proba": proba,
    }


def summary_table(levels: dict[str, dict], honest: dict) -> pd.DataFrame:
    """Плоская таблица «режим → все метрики» для консоли и слайда."""
    merged = {**levels, "honest": honest}
    order = ["honest", *[name for name in LEVELS if name in levels]]
    rows = []
    for name in order:
        result = merged.get(name)
        if not result:
            continue
        metrics = result["metrics"]
        half = result.get("at_0.5", {})
        rows.append(
            {
                "режим": "A (честный)" if name == "honest" else name,
                "модель": result["algorithm"],
                "фич": result["n_features"],
                "PR-AUC": metrics["pr_auc"],
                "ROC-AUC": metrics["roc_auc"],
                "Precision": metrics["precision"],
                "Recall": metrics["recall"],
                "F1": metrics["f1"],
                "Lift@10%": metrics["lift_at_10"],
                "порог": metrics["threshold"],
                "P@0.5": half.get("precision"),
                "R@0.5": half.get("recall"),
                "CV PR-AUC": result["cv_pr_auc"],
            }
        )
    return pd.DataFrame(rows)


def plot_curves(curves: dict[str, tuple[np.ndarray, np.ndarray, float]], path: Path) -> Path:
    """PR-кривые A и уровней B на одном графике — главный слайд демонстрации."""
    import matplotlib.pyplot as plt
    from sklearn.metrics import precision_recall_curve

    colors = {
        "honest": "#1f5fa9",
        "random": "#7f8c8d",
        "partial": "#e67e22",
        "full": "#c0392b",
    }
    labels = {
        "honest": "A: честный out-of-time",
        "random": "B-0: случайный split",
        "partial": "B-1: + 30 дней будущего",
        "full": "B-2: + метка в признаке",
    }
    figure, axes = plt.subplots(figsize=(7.0, 5.2), dpi=150)
    for name, (y_true, proba, pr_auc) in curves.items():
        precision, recall, _ = precision_recall_curve(y_true, proba)
        axes.plot(
            recall,
            precision,
            linewidth=2,
            color=colors.get(name),
            label=f"{labels.get(name, name)}: PR-AUC {pr_auc:.3f}",
        )
    axes.set_xlabel("Recall")
    axes.set_ylabel("Precision")
    axes.set_title("Вариант B: как утечка «улучшает» PR-AUC")
    axes.legend(loc="lower left", fontsize=8)
    axes.grid(alpha=0.3)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path)
    plt.close(figure)
    return path


def build_evidence(levels: dict[str, dict], honest: dict) -> dict:
    """Сводка «почему этим цифрам нельзя верить»."""
    honest_pr = honest["metrics"]["pr_auc"]
    full = levels.get("full") or next(iter(levels.values()))
    return {
        "pr_auc_gain_vs_honest": {
            name: round(result["metrics"]["pr_auc"] - honest_pr, 4)
            for name, result in levels.items()
        },
        "cv_minus_honest_test": {
            name: round(result["cv_pr_auc"] - honest_pr, 4) for name, result in levels.items()
        },
        "top_importance": full["importance"][:1],
        "train_test_overlap": {name: result["overlap"] for name, result in levels.items()},
        "top_correlations": full["correlations"],
        "leaky_features_count": len(full["leak_features"]),
        "production_verdict": (
            "модель B нельзя запустить в проде: признаки leak_* считаются из будущего окна "
            "и на дату скоринга неизвестны"
        ),
    }


def run(
    levels: list[str] | tuple[str, ...],
    seed: int = SEED,
    algorithms: tuple[str, ...] = ("lgbm", "logreg", "hgb"),
    fold_count: int = 5,
    out: Path = Path("reports/ab_B.json"),
) -> dict:
    """Собирает датасет, прогоняет уровни утечки, честный baseline и пишет артефакты."""
    invoices, returns, cleaning_stats = load_invoices()
    rows = build_frame(invoices, returns)
    base_rate = round(float(rows["target"].mean()), 4)

    print(
        f"\nвитрина B: {len(rows)} строк · {rows['customer_id'].nunique()} клиентов · "
        f"{rows['observation_date'].nunique()} дат наблюдения · доля оттока {base_rate:.4f}"
    )
    print("каналы: L1 future-window · L2 random split · L3 prep на train+test · L4 выбор по тесту")

    results: dict[str, dict] = {}
    curves: dict[str, tuple[np.ndarray, np.ndarray, float]] = {}
    for level in levels:
        dataset = build_dataset(rows, level)
        result = evaluate_level(
            dataset, level, algorithms=algorithms, seed=seed, fold_count=fold_count
        )
        curves[level] = (result.pop("_y"), result.pop("_proba"), result["metrics"]["pr_auc"])
        results[level] = result
        metrics = result["metrics"]
        print(
            f"[{level:7s}] {result['algorithm']:6s} PR-AUC {metrics['pr_auc']:.4f} · "
            f"ROC-AUC {metrics['roc_auc']:.4f} · P {metrics['precision']:.3f} · "
            f"R {metrics['recall']:.3f} · Lift@10% {metrics['lift_at_10']:.2f}"
        )

    honest = honest_baseline(rows, algorithms=algorithms, seed=seed, fold_count=fold_count)
    curves["honest"] = (honest.pop("_y"), honest.pop("_proba"), honest["metrics"]["pr_auc"])

    table = summary_table(results, honest)
    print("\n=== Все метрики (A — out-of-time 2011-09-01, B — случайные 30 % строк) ===")
    print(table.to_string(index=False))

    evidence = build_evidence(results, honest)
    print("\n=== Доказательства, что это подглядывание ===")
    top = evidence["top_importance"][0]
    print(f"топ-признак: {top['feature']} — {top['gain_share']:.1%} важности (gain, LightGBM)")
    for name, delta in evidence["pr_auc_gain_vs_honest"].items():
        print(f"  {name}: ΔPR-AUC к честному A = {delta:+.4f}")
    for name, item in evidence["train_test_overlap"].items():
        share = item["share_test_rows_with_known_customer"]
        print(f"  {name}: {share:.1%} строк теста — клиенты, знакомые модели")
    for item in evidence["top_correlations"]:
        print(f"  corr({item['feature']}, target) = {item['corr']:+.3f}")

    chart = plot_curves(curves, settings.reports_path / "pr_curves_leak_vs_honest.png")

    payload = {
        "experiment": "Variant B: намеренная утечка данных (подглядывание)",
        "generated_at": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        "seed": seed,
        "label_horizon_days": HORIZON_DAYS,
        "observation_dates": default_observation_dates(),
        "rows": int(len(rows)),
        "customers": int(rows["customer_id"].nunique()),
        "base_rate": base_rate,
        "cleaning_stats": cleaning_stats,
        "leak_channels": {
            "L1": "будущее окно: leak_orders_next_30d/90d, leak_revenue_next_30d/90d, "
            "leak_active_days_next_30d, leak_days_to_next_purchase",
            "L2": "случайный train/test split (stratify по y) вместо out-of-time",
            "L3": "StandardScaler / OneHotEncoder обучены на train+test",
            "L4": "модель и порог выбраны по тесту, метрики — на нём же",
        },
        "levels": results,
        "honest_baseline_A": honest,
        "evidence": evidence,
        "chart": str(chart),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\nJSON: {out}\nграфик: {chart}")
    return payload


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Вариант B: намеренная утечка данных (учебный контрпример)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--levels",
        nargs="+",
        choices=list(LEVELS),
        default=list(LEVELS),
        help="уровни утечки: random / partial / full (по умолчанию все)",
    )
    parser.add_argument(
        "--algorithms",
        nargs="+",
        choices=["lgbm", "logreg", "hgb"],
        default=["lgbm", "logreg", "hgb"],
        help="кандидаты для L4-выбора по тесту",
    )
    parser.add_argument("--folds", type=int, default=5, help="фолдов CV (5)")
    parser.add_argument("--seed", type=int, default=SEED, help="сид (42)")
    parser.add_argument(
        "--out",
        default="reports/ab_B.json",
        help="куда писать JSON (по умолчанию reports/ab_B.json)",
    )
    args = parser.parse_args(argv)

    configure_logging("WARNING")
    try:
        run(
            levels=args.levels,
            seed=args.seed,
            algorithms=tuple(args.algorithms),
            fold_count=args.folds,
            out=Path(args.out),
        )
    except (RuntimeError, FileNotFoundError, ValueError) as exc:
        print(f"[!] вариант B не запустился: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
