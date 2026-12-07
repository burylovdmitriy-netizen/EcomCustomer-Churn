"""Point-in-time признаки `features.customer_snapshot` и метки `features.customer_labels`.

Правило №1 (защита от утечки): агрегаты считаются строго по данным
ДО `observation_date` — окно `[observation_date - N дней; observation_date)`.
Метка смотрит строго ПОСЛЕ: окно `(observation_date; observation_date + horizon]`.

Эквивалент SQL-функций `features.fn_build_customer_snapshot` / `fn_build_labels`
из `sql/layers.sql`, но на pandas — чтобы пайплайн работал и без PostgreSQL.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from src.config import settings
from src.db import is_view, read_table, run_log, write_df
from src.logging_conf import get_logger

log = get_logger("src.features.snapshot")

#: колонки витрины `features.ml_training_set` (порядок как в sql/schema.sql)
FEATURE_COLUMNS = [
    "recency_days",
    "tenure_days",
    "n_invoices_total",
    "n_invoices_30d",
    "n_invoices_90d",
    "n_invoices_180d",
    "n_invoices_365d",
    "n_invoices_prev30d",
    "n_invoices_prev90d",
    "n_lines_90d",
    "n_active_days_90d",
    "revenue_total",
    "revenue_90d",
    "revenue_365d",
    "revenue_prev90d",
    "avg_order_value_90d",
    "avg_line_amount_90d",
    "avg_basket_lines_90d",
    "max_invoice_amount",
    "n_unique_skus_90d",
    "avg_days_between_orders",
    "return_share",
    "cancel_share",
    "orders_growth_30d",
    "revenue_trend_90d",
    "is_new_customer",
    "is_wholesale",
    "is_uk",
    "country",
]

NUMERIC_FEATURES = [c for c in FEATURE_COLUMNS if c != "country"]
CATEGORICAL_FEATURES = ["country"]
ENRICHED_FEATURES = ["market_price_gap", "top_category", "top_category_share", "categories_diversity"]

#: производные признаки (считаются из базовых в одном месте -> parity train/serve)
DERIVED_FEATURES = [
    "recency_ratio",
    "invoices_ratio_30_90",
    "revenue_per_day",
    "active_share",
    "skus_per_invoice",
]


def add_derived_features(frame: pd.DataFrame) -> pd.DataFrame:
    """Доменные отношения: «просроченность», интенсивность, доля активных дней.

    Вызывается и при обучении, и при инференсе — иначе появится train/serve skew.
    """
    out = frame.copy()
    out["recency_ratio"] = out["recency_days"] / (out["avg_days_between_orders"].fillna(0) + 1.0)
    out["invoices_ratio_30_90"] = out["n_invoices_30d"] / (out["n_invoices_90d"].fillna(0) + 1.0)
    out["revenue_per_day"] = out["revenue_365d"] / (out["tenure_days"].fillna(0) + 1.0)
    out["active_share"] = out["n_active_days_90d"].fillna(0) / 90.0
    out["skus_per_invoice"] = out["n_unique_skus_90d"].fillna(0) / (
        out["n_invoices_90d"].fillna(0) + 1.0
    )
    out[DERIVED_FEATURES] = out[DERIVED_FEATURES].replace([np.inf, -np.inf], 0.0).fillna(0.0)
    return out


def _as_date(value: date | str) -> pd.Timestamp:
    return pd.Timestamp(value).normalize()


def _naive_invoice_date(series: pd.Series) -> pd.Series:
    """`invoice_date` без tz-метки.

    PostgreSQL хранит колонку как `timestamptz`, поэтому чтение возвращает
    tz-aware значения, а `observation_date` — naive `pd.Timestamp`: сравнение
    падало с `Invalid comparison between dtype=datetime64[us, UTC] and Timestamp`.
    """
    stamps = pd.to_datetime(series)
    if getattr(stamps.dtype, "tz", None) is not None:
        stamps = stamps.dt.tz_convert("UTC").dt.tz_localize(None)
    return stamps


def load_cleaned_invoices() -> pd.DataFrame:
    """Читает `cleaned.invoices` с приведением типов (SQLite хранит даты текстом)."""
    frame = read_table("cleaned", "invoices")
    if frame.empty:
        raise RuntimeError("Слой cleaned пуст: сначала выполните python -m src.data.etl --step clean")
    frame["invoice_date"] = _naive_invoice_date(frame["invoice_date"])
    frame["customer_id"] = pd.to_numeric(frame["customer_id"], errors="coerce").astype("Int64")
    frame["line_amount"] = pd.to_numeric(frame["line_amount"], errors="coerce")
    return frame


def load_cleaned_returns() -> pd.DataFrame:
    """Читает `cleaned.returns` (возвраты и отмены)."""
    frame = read_table("cleaned", "returns")
    if frame.empty:
        return pd.DataFrame(columns=["customer_id", "invoice_no", "invoice_date", "refund_amount"])
    frame["invoice_date"] = _naive_invoice_date(frame["invoice_date"])
    frame["customer_id"] = pd.to_numeric(frame["customer_id"], errors="coerce").astype("Int64")
    frame["refund_amount"] = pd.to_numeric(frame["refund_amount"], errors="coerce").abs()
    return frame


def _per_invoice(invoices: pd.DataFrame) -> pd.DataFrame:
    """Свёртка строк в счета: сумма, число позиций, дата."""
    return (
        invoices.groupby(["customer_id", "invoice_no"], observed=True)
        .agg(
            amount=("line_amount", "sum"),
            lines=("stock_code", "size"),
            date=("invoice_date", "min"),
        )
        .reset_index()
    )


def _stats_between(
    per_invoice: pd.DataFrame,
    invoices: pd.DataFrame,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> pd.DataFrame:
    """Агрегаты клиента по окну `[start; end)`: счета, выручка, позиции, SKU."""
    inv_window = per_invoice[(per_invoice["date"] >= start) & (per_invoice["date"] < end)]
    line_window = invoices[(invoices["invoice_date"] >= start) & (invoices["invoice_date"] < end)]
    grouped_inv = inv_window.groupby("customer_id", observed=True)
    grouped_lines = line_window.groupby("customer_id", observed=True)
    return pd.DataFrame(
        {
            "n_invoices": grouped_inv.size(),
            "revenue": grouped_inv["amount"].sum(),
            "n_lines": grouped_inv["lines"].sum(),
            "n_active_days": grouped_inv["date"].nunique(),
            "max_invoice_amount": grouped_inv["amount"].max(),
            "avg_basket_lines": grouped_inv["lines"].mean(),
            "n_unique_skus": grouped_lines["stock_code"].nunique(),
            "avg_line_amount": grouped_lines["line_amount"].mean(),
        }
    )


def _window_sum(returns: pd.DataFrame, window: tuple[pd.Timestamp, pd.Timestamp], column: str) -> pd.Series:
    """Сумма по окну из таблицы возвратов (пустая серия, если данных нет)."""
    if returns.empty:
        return pd.Series(dtype="float64")
    start, end = window
    mask = (returns["invoice_date"] >= start) & (returns["invoice_date"] < end)
    return returns.loc[mask].groupby("customer_id", observed=True)[column].sum()


def _window_cancels(returns: pd.DataFrame, window: tuple[pd.Timestamp, pd.Timestamp]) -> pd.Series:
    """Число отмен (InvoiceNo с префиксом C) в окне."""
    if returns.empty:
        return pd.Series(dtype="int64")
    start, end = window
    is_cancel = returns["invoice_no"].astype("string").str.upper().str.startswith("C", na=False)
    mask = (returns["invoice_date"] >= start) & (returns["invoice_date"] < end) & is_cancel.fillna(False)
    return returns.loc[mask].groupby("customer_id", observed=True).size()


def build_snapshot(
    observation_date: date | str,
    invoices: pd.DataFrame | None = None,
    returns: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Признаки всех клиентов на дату наблюдения (только история ДО даты)."""
    obs = _as_date(observation_date)
    invoices = load_cleaned_invoices() if invoices is None else invoices
    returns = load_cleaned_returns() if returns is None else returns

    history = invoices[invoices["invoice_date"] < obs].copy()
    if history.empty:
        raise RuntimeError(f"Нет продаж до {obs.date()} — снапшот построить нельзя")

    per_invoice = _per_invoice(history)
    grouped = per_invoice.groupby("customer_id", observed=True)
    base = grouped.agg(first_date=("date", "min"), last_date=("date", "max"))

    snapshot = pd.DataFrame(index=pd.Index(base.index, name="customer_id"))
    snapshot["recency_days"] = (obs - base["last_date"]).dt.days
    snapshot["tenure_days"] = (obs - base["first_date"]).dt.days
    snapshot["n_invoices_total"] = grouped.size()
    snapshot["revenue_total"] = grouped["amount"].sum()
    snapshot["max_invoice_amount"] = grouped["amount"].max()

    windows = {
        "30d": (obs - pd.Timedelta(days=30), obs),
        "90d": (obs - pd.Timedelta(days=90), obs),
        "180d": (obs - pd.Timedelta(days=180), obs),
        "365d": (obs - pd.Timedelta(days=365), obs),
        "prev30d": (obs - pd.Timedelta(days=60), obs - pd.Timedelta(days=30)),
        "prev90d": (obs - pd.Timedelta(days=180), obs - pd.Timedelta(days=90)),
    }
    stats = {key: _stats_between(per_invoice, history, *window) for key, window in windows.items()}

    snapshot["n_invoices_30d"] = stats["30d"]["n_invoices"]
    snapshot["n_invoices_90d"] = stats["90d"]["n_invoices"]
    snapshot["n_invoices_180d"] = stats["180d"]["n_invoices"]
    snapshot["n_invoices_365d"] = stats["365d"]["n_invoices"]
    snapshot["n_invoices_prev30d"] = stats["prev30d"]["n_invoices"]
    snapshot["n_invoices_prev90d"] = stats["prev90d"]["n_invoices"]
    snapshot["n_lines_90d"] = stats["90d"]["n_lines"]
    snapshot["n_active_days_90d"] = stats["90d"]["n_active_days"]
    snapshot["revenue_90d"] = stats["90d"]["revenue"]
    snapshot["revenue_365d"] = stats["365d"]["revenue"]
    snapshot["revenue_prev90d"] = stats["prev90d"]["revenue"]
    snapshot["avg_basket_lines_90d"] = stats["90d"]["avg_basket_lines"]
    snapshot["n_unique_skus_90d"] = stats["90d"]["n_unique_skus"]
    snapshot["avg_line_amount_90d"] = stats["90d"]["avg_line_amount"]

    n90 = snapshot["n_invoices_90d"].fillna(0)
    snapshot["avg_order_value_90d"] = snapshot["revenue_90d"].fillna(0) / n90.clip(lower=1)
    n_total = snapshot["n_invoices_total"].fillna(0).clip(lower=1)
    span = (base["last_date"] - base["first_date"]).dt.days / np.maximum(n_total - 1, 1)
    snapshot["avg_days_between_orders"] = span.replace([np.inf, -np.inf], np.nan)

    refund_365 = _window_sum(returns, windows["365d"], "refund_amount")
    cancels_365 = _window_cancels(returns, windows["365d"])
    revenue_365 = snapshot["revenue_365d"].fillna(0)
    snapshot["return_share"] = refund_365 / (revenue_365 + refund_365).clip(lower=1e-9)
    snapshot["cancel_share"] = cancels_365 / (
        snapshot["n_invoices_365d"].fillna(0) + cancels_365
    ).clip(lower=1e-9)
    snapshot["orders_growth_30d"] = snapshot["n_invoices_30d"].fillna(0) / snapshot[
        "n_invoices_prev30d"
    ].fillna(0).clip(lower=1)
    snapshot["revenue_trend_90d"] = snapshot["revenue_90d"].fillna(0) / snapshot[
        "revenue_prev90d"
    ].fillna(0).clip(lower=1)

    max_quantity = history.groupby("customer_id", observed=True)["quantity"].max()
    country = (
        history.sort_values("invoice_date")
        .groupby("customer_id", observed=True)["country"]
        .last()
        .astype("string")
    )
    snapshot["is_new_customer"] = snapshot["tenure_days"].fillna(0) < 90
    snapshot["is_wholesale"] = max_quantity.reindex(snapshot.index).fillna(0) > 1000
    snapshot["country"] = country.reindex(snapshot.index).fillna("Unknown")

    snapshot = snapshot.reset_index()
    snapshot.insert(1, "observation_date", obs.date())
    snapshot["is_uk"] = snapshot["country"].str.upper().eq("UNITED KINGDOM")
    snapshot[NUMERIC_FEATURES] = snapshot[NUMERIC_FEATURES].astype("float64").fillna(0.0)
    for flag in ("is_new_customer", "is_wholesale", "is_uk"):
        snapshot[flag] = snapshot[flag].astype(bool)
    return snapshot


def build_labels(
    observation_date: date | str,
    horizon_days: int | None = None,
    invoices: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Метка оттока: покупок нет в окне `(observation_date; +horizon]`."""
    obs = _as_date(observation_date)
    horizon = int(horizon_days or settings.label_horizon_days)
    window_end = obs + pd.Timedelta(days=horizon)
    invoices = load_cleaned_invoices() if invoices is None else invoices

    population = (
        invoices[invoices["invoice_date"] < obs]["customer_id"].dropna().unique()
    )
    future = invoices[
        (invoices["invoice_date"] > obs) & (invoices["invoice_date"] <= window_end)
    ].copy()

    next_purchase = future.groupby("customer_id", observed=True)["invoice_date"].min()
    labels = pd.DataFrame({"customer_id": pd.Index(population).astype("int64")})
    labels["observation_date"] = obs.date()
    labels["label_window_end"] = window_end.date()
    labels["days_to_next_purchase"] = (
        (next_purchase.reindex(labels["customer_id"]).reset_index(drop=True) - obs).dt.days
    )
    labels["is_churned"] = labels["days_to_next_purchase"].isna()
    return labels


def build_training_set(
    observation_date: date | str,
    snapshot: pd.DataFrame | None = None,
    labels: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Склеивает снапшот, метку и (если есть) признаки обогащения."""
    obs = _as_date(observation_date)
    snapshot = build_snapshot(obs) if snapshot is None else snapshot
    labels = build_labels(obs) if labels is None else labels

    frame = snapshot.merge(
        labels[["customer_id", "observation_date", "label_window_end", "days_to_next_purchase", "is_churned"]],
        on=["customer_id", "observation_date"],
        how="inner",
    )
    try:
        enriched = read_table("enriched", "customer_features")
    except Exception:  # noqa: BLE001 - таблицы может не быть до скрапинга
        enriched = pd.DataFrame()
    if not enriched.empty:
        frame = frame.merge(
            enriched[["customer_id", "observation_date", *ENRICHED_FEATURES]],
            on=["customer_id", "observation_date"],
            how="left",
        )
    frame["target"] = frame["is_churned"].astype(int)
    return frame


def build_features_for_dates(dates: list[date]) -> dict[str, float]:
    """Строит снапшоты/метки для набора дат и пишет их в слой features (идемпотентно)."""
    invoices = load_cleaned_invoices()
    returns = load_cleaned_returns()
    sizes: dict[str, float] = {}
    snapshots, labels_frames = [], []

    for obs in dates:
        with run_log("features.snapshot", source=f"observation_date={obs}") as run:
            snapshot = build_snapshot(obs, invoices=invoices, returns=returns)
            run.rows_read = len(invoices)
            run.rows_written = len(snapshot)
            run.details = {"observation_date": str(obs), "customers": len(snapshot)}
            snapshots.append(snapshot)
        with run_log("features.labels", source=f"observation_date={obs}") as run:
            labels = build_labels(obs, invoices=invoices)
            churn_rate = round(float(labels["is_churned"].mean()), 4)
            run.rows_read = len(invoices)
            run.rows_written = len(labels)
            run.details = {
                "label_window_end": str(labels["label_window_end"].iloc[0]),
                "churn_rate": churn_rate,
            }
            labels_frames.append(labels)
            sizes[f"churn_rate_{obs}"] = churn_rate

    snapshot_all = pd.concat(snapshots, ignore_index=True)
    labels_all = pd.concat(labels_frames, ignore_index=True)
    _replace_dates(snapshot_all, "features", "customer_snapshot")
    _replace_dates(labels_all, "features", "customer_labels")

    with run_log("features.training_set", source="features.ml_training_set") as run:
        training = pd.concat(
            [
                build_training_set(obs, snapshot=snap, labels=lab)
                for obs, snap, lab in zip(dates, snapshots, labels_frames, strict=True)
            ],
            ignore_index=True,
        )
        details: dict[str, object] = {"rows": len(training), "dates": [str(d) for d in dates]}
        if is_view("features", "ml_training_set"):
            # PostgreSQL: витрина — VIEW над snapshot/labels/enriched (sql/schema.sql),
            # писать в неё нельзя (pandas смог бы только DROP VIEW) — данные уже в слое
            run.rows_written = len(training)
            details["target"] = "view"
        else:
            run.rows_written = write_df(training, "features", "ml_training_set")
            details["target"] = "table"
        run.details = details
    sizes["training_rows"] = float(len(training))
    sizes["train_rows"] = float((training["observation_date"].astype(str) == str(dates[0])).sum())
    return sizes


def _nullable_cells(frame: pd.DataFrame) -> pd.DataFrame:
    """NaN -> None в «пустых» float-колонках.

    `write_df(..., if_exists="truncate")` пишет в таблицу из `sql/schema.sql`,
    где `days_to_next_purchase` — `integer`: NaN psycopg отправляет как `'NaN'::float8`
    и PostgreSQL не может привести его к целому. None уходит как NULL.
    """
    out = frame.copy()
    for column in out.columns:
        if out[column].dtype.kind == "f" and out[column].isna().any():
            out[column] = out[column].astype(object).where(out[column].notna(), None)
    return out


def _replace_dates(frame: pd.DataFrame, schema: str, name: str) -> int:
    """Заменяет строки указанных observation_date, сохраняя остальные даты."""
    dates = sorted({str(d) for d in frame["observation_date"].unique()})
    try:
        existing = read_table(schema, name)
    except Exception:  # noqa: BLE001 - первой сборки таблицы ещё нет
        existing = pd.DataFrame()
    if not existing.empty:
        existing = existing[~existing["observation_date"].astype(str).isin(dates)]
        # служебные колонки DDL (built_at default now()) в кадре не нужны: иначе
        # concat добавит их со значениями NaN и INSERT упадёт на NOT NULL
        existing = existing.drop(columns=[c for c in ("built_at",) if c in existing.columns])
        frame = pd.concat([existing, frame], ignore_index=True)
    # truncate: таблица из sql/schema.sql остаётся с PK и CHECK (replace её роняет)
    return write_df(_nullable_cells(frame), schema, name, if_exists="truncate")



