"""Метрики качества, подбор порога и артефакты отчёта (Блок 3.2).

Главные метрики: PR-AUC (устойчива к дисбалансу), Precision/Recall при рабочем
пороге, Lift@10% (сколько оттока ловим в топ-10% риска), Brier (калибровка).
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from sklearn.metrics import (  # noqa: E402
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
)

from src.config import settings  # noqa: E402
from src.logging_conf import get_logger  # noqa: E402

log = get_logger("src.models.evaluate")

plt.rcParams["font.family"] = "DejaVu Sans"
plt.rcParams["axes.unicode_minus"] = False


def compute_metrics(y_true: pd.Series, proba: np.ndarray, threshold: float) -> dict[str, float]:
    """Полный набор метрик при фиксированном пороге решения."""
    predicted = (proba >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y_true, predicted, labels=[0, 1]).ravel()
    base_rate = float(np.mean(y_true)) if len(y_true) else 0.0
    return {
        "pr_auc": round(float(average_precision_score(y_true, proba)), 4),
        "roc_auc": round(float(roc_auc_score(y_true, proba)), 4),
        "precision": round(float(precision_score(y_true, predicted, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true, predicted, zero_division=0)), 4),
        "f1": round(float(f1_score(y_true, predicted, zero_division=0)), 4),
        "brier": round(float(brier_score_loss(y_true, np.clip(proba, 0, 1))), 4),
        "threshold": round(float(threshold), 4),
        "base_rate": round(base_rate, 4),
        "lift_at_threshold": round(
            (tp / max(tp + fp, 1)) / base_rate, 3) if base_rate else 0.0,
        "tp": int(tp), "fp": int(fp), "fn": int(fn), "tn": int(tn),
        "n": int(len(y_true)),
    }


def tune_threshold(
    y_true: pd.Series,
    proba: np.ndarray,
    precision_floor: float | None = None,
    min_recall: float | None = None,
) -> tuple[float, dict[str, float]]:
    """Рабочий порог под бизнес-требования.

    Приоритеты:
    1. precision >= floor И recall >= min_recall -> максимум recall (ловим больше);
    2. иначе recall >= min_recall -> максимум precision (не размываем кампанию);
    3. иначе максимум F1 (если требования недостижимы — честно фиксируем это).
    """
    floor = settings.precision_floor if precision_floor is None else precision_floor
    recall_target = settings.target_recall if min_recall is None else min_recall
    grid = np.unique(np.round(np.quantile(proba, np.linspace(0.02, 0.98, 200)), 4))
    rows = []
    for threshold in grid:
        predicted = (proba >= threshold).astype(int)
        precision = float(precision_score(y_true, predicted, zero_division=0))
        recall = float(recall_score(y_true, predicted, zero_division=0))
        f1 = float(f1_score(y_true, predicted, zero_division=0))
        rows.append((float(threshold), precision, recall, f1))

    both = [row for row in rows if row[1] >= floor and row[2] >= recall_target]
    recall_ok = [row for row in rows if row[2] >= recall_target]
    if both:
        best = max(both, key=lambda row: row[2])
        strategy = f"precision >= {floor} и recall >= {recall_target}"
    elif recall_ok:
        best = max(recall_ok, key=lambda row: (row[1], row[3]))
        strategy = f"recall >= {recall_target}, максимум precision (floor {floor} недостижим)"
    else:
        best = max(rows, key=lambda row: row[3])
        strategy = "максимум F1 (требования недостижимы)"
    threshold, precision, recall, f1 = best
    log.info(
        "threshold tuned",
        extra={
            "extra_fields": {
                "threshold": threshold,
                "precision": round(precision, 4),
                "recall": round(recall, 4),
                "strategy": strategy,
            }
        },
    )
    return threshold, {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "strategy": strategy,
    }


def lift_at_fraction(y_true: pd.Series, proba: np.ndarray, fraction: float = 0.10) -> float:
    """Во сколько раз доля оттока в топ-fraction выше базовой."""
    frame = pd.DataFrame({"y": np.asarray(y_true), "p": proba}).sort_values("p", ascending=False)
    top = frame.head(max(int(len(frame) * fraction), 1))
    base_rate = float(frame["y"].mean())
    if base_rate == 0:
        return 0.0
    return round(float(top["y"].mean()) / base_rate, 3)


def save_metrics_report(version: str, metrics: dict, extra: dict | None = None) -> Path:
    """Пишет reports/metrics_<version>.json."""
    payload = {"version": version, "metrics": metrics, **(extra or {})}
    path = settings.reports_path / f"metrics_{version}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def plot_pr_curve(
    y_true: pd.Series, proba: np.ndarray, threshold: float, version: str
) -> Path:
    """PR-кривая с отмеченным рабочим порогом."""
    precision, recall, _ = precision_recall_curve(y_true, proba)
    pr_auc = average_precision_score(y_true, proba)
    base_rate = float(np.mean(y_true))

    figure, axes = plt.subplots(figsize=(6.4, 4.8), dpi=140)
    axes.plot(recall, precision, color="#1f5fa9", linewidth=2, label=f"PR-AUC = {pr_auc:.3f}")
    axes.axhline(base_rate, color="#999999", linestyle=":", label=f"baseline = {base_rate:.3f}")
    predicted = (proba >= threshold).astype(int)
    axes.scatter(
        recall_score(y_true, predicted, zero_division=0),
        precision_score(y_true, predicted, zero_division=0),
        color="#c0392b", zorder=5, label=f"порог {threshold:.3f}",
    )
    axes.set_xlabel("Recall")
    axes.set_ylabel("Precision")
    axes.set_title(f"Precision-Recall, out-of-time ({version})")
    axes.legend(loc="upper right")
    axes.grid(alpha=0.3)
    path = settings.reports_path / f"pr_curve_{version}.png"
    figure.tight_layout()
    figure.savefig(path)
    plt.close(figure)
    return path
