"""Локальные объяснения предсказания: топ-K вклад признаков (Блок 3.3).

TreeSHAP для LightGBM (`pred_contrib=True`), коэффициенты для логрегрессии.
One-hot колонки агрегируются обратно в исходный признак (`country_*` -> `country`).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from src.features.snapshot import CATEGORICAL_FEATURES
from src.logging_conf import get_logger

log = get_logger("src.models.explain")

#: человекочитаемые названия признаков для UI и отчёта
FEATURE_LABELS = {
    "recency_days": "давность последней покупки, дней",
    "tenure_days": "стаж клиента, дней",
    "n_invoices_total": "всего счетов",
    "n_invoices_30d": "счетов за 30 дней",
    "n_invoices_90d": "счетов за 90 дней",
    "n_invoices_180d": "счетов за 180 дней",
    "n_invoices_365d": "счетов за 365 дней",
    "n_invoices_prev30d": "счетов за предыдущие 30 дней",
    "n_invoices_prev90d": "счетов за предыдущие 90 дней",
    "n_lines_90d": "позиций в счетах за 90 дней",
    "n_active_days_90d": "активных дней за 90 дней",
    "revenue_total": "выручка за всё время",
    "revenue_90d": "выручка за 90 дней",
    "revenue_365d": "выручка за 365 дней",
    "revenue_prev90d": "выручка за предыдущие 90 дней",
    "avg_order_value_90d": "средний чек за 90 дней",
    "avg_line_amount_90d": "средняя стоимость позиции",
    "avg_basket_lines_90d": "средняя глубина корзины",
    "max_invoice_amount": "максимальный счёт",
    "n_unique_skus_90d": "уникальных SKU за 90 дней",
    "avg_days_between_orders": "средний интервал между счетами",
    "return_share": "доля возвратов",
    "cancel_share": "доля отмен",
    "orders_growth_30d": "рост числа счетов 30д/пред.30д",
    "revenue_trend_90d": "тренд выручки 90д/пред.90д",
    "is_new_customer": "новый клиент",
    "is_wholesale": "оптовый клиент",
    "is_uk": "клиент из UK",
    "country": "страна",
    "recency_ratio": "просроченность (recency / обычный интервал)",
    "invoices_ratio_30_90": "интенсивность: счета 30д / 90д",
    "revenue_per_day": "выручка в день стажа",
    "active_share": "доля активных дней за 90 дней",
    "skus_per_invoice": "уникальных SKU на счёт",
}


def _base_name(column: str, features: list[str]) -> str:
    """Возвращает исходный признак для колонки пайплайна.

    `num__recency_days` -> `recency_days`, `country_Germany` -> `country`.
    """
    name = column.split("__", 1)[1] if "__" in column else column
    if name in features:
        return name
    for prefix in ("country_", "top_category_"):
        if name.startswith(prefix):
            return prefix.rstrip("_")
    return name


def _contributions(payload: dict, row: pd.DataFrame) -> tuple[np.ndarray, list[str]]:
    """Вклад признаков в логит: SHAP для деревьев, coef*x для линейных моделей."""
    pipeline = payload["model"]
    transformer = pipeline.named_steps["prep"]
    estimator = pipeline.named_steps["model"]
    matrix = transformer.transform(row)
    names = list(transformer.get_feature_names_out())

    if hasattr(estimator, "booster_"):  # LightGBM
        contrib = estimator.predict(matrix, pred_contrib=True)
        return np.asarray(contrib)[0][:-1], names
    if hasattr(estimator, "get_booster"):  # XGBoost
        contrib = estimator.get_booster().predict(matrix, pred_contribs=True)
        return np.asarray(contrib)[0][:-1], names
    if hasattr(estimator, "coef_"):
        return np.asarray(estimator.coef_)[0] * np.asarray(matrix)[0], names
    if hasattr(estimator, "feature_importances_"):
        log.warning("fallback to global importances for explanations")
        return np.asarray(estimator.feature_importances_, dtype="float64"), names
    return np.zeros(len(names)), names


def top_features(payload: dict, features_row: dict, k: int | None = None) -> list[dict]:
    """Топ-K признаков по абсолютному вкладу с человекочитаемыми названиями."""
    k = k or 5
    features = payload["features"]
    row = pd.DataFrame([{name: features_row.get(name) for name in features}])
    # категориальные колонки определяем по списку, а не по dtype: в pandas 3
    # строки имеют dtype "str", и проверка на object их пропускает
    categorical = [c for c in features if c in CATEGORICAL_FEATURES]
    numeric = [c for c in features if c not in categorical]
    for column in categorical:
        row[column] = row[column].astype("string").fillna("Unknown")
    if numeric:
        row[numeric] = row[numeric].apply(pd.to_numeric, errors="coerce").astype("float64")
        row[numeric] = row[numeric].fillna(0.0)

    try:
        values, names = _contributions(payload, row)
    except Exception as exc:  # noqa: BLE001 - объяснение не должно ломать инференс
        log.warning("explain failed", extra={"extra_fields": {"error": repr(exc)}})
        return []

    aggregated: dict[str, float] = {}
    for name, value in zip(names, values, strict=False):
        base = _base_name(str(name), features)
        aggregated[base] = aggregated.get(base, 0.0) + float(value)

    ordered = sorted(aggregated.items(), key=lambda item: abs(item[1]), reverse=True)[:k]
    return [
        {
            "feature": name,
            "label": FEATURE_LABELS.get(name, name),
            "value": _to_python(features_row.get(name)),
            "impact": round(impact, 4),
            "direction": "риск ↑" if impact > 0 else "риск ↓",
        }
        for name, impact in ordered
    ]


def _to_python(value: object) -> float | int | str | None:
    """numpy-скаляры -> Python-типы (Pydantic не принимает numpy напрямую)."""
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    if isinstance(value, str | int | float) or value is None:
        return value  # type: ignore[return-value]
    return str(value)
