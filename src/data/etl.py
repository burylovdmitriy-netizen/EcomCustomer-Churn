"""ETL: `raw` -> `cleaned` -> `features` (+ опционально `enriched`).

Правила очистки — docs/04_data_layers.md §3.2; всё, что отбрасывается,
считается и попадает в `audit.load_runs.details` (data quality report).

Запуск:
    python -m src.data.etl --step clean      # raw -> cleaned
    python -m src.data.etl --step features   # cleaned -> features (снапшоты + метки)
    python -m src.data.etl --step all        # clean + features + validate
"""
from __future__ import annotations

import hashlib

import pandas as pd

from src.config import settings
from src.db import read_table, run_log, write_df
from src.features.snapshot import build_features_for_dates
from src.logging_conf import get_logger

log = get_logger("src.data.etl")

#: служебные артикулы отсекаются регуляркой: 5 цифр + необязательная буква
STOCK_CODE_PATTERN = r"^[0-9]{5}[A-Za-z]?$"

CLEANED_SALES_COLUMNS = [
    "invoice_no", "stock_code", "description", "quantity", "invoice_date", "unit_price",
    "customer_id", "country", "line_amount", "invoice_ts_date", "row_hash", "created_at",
]
CLEANED_RETURNS_COLUMNS = [
    "invoice_no", "stock_code", "description", "quantity", "invoice_date", "unit_price",
    "customer_id", "country", "refund_amount", "row_hash", "created_at",
]


def _row_hash(frame: pd.DataFrame) -> pd.Series:
    """md5 натурального ключа строки — ключ дедупликации."""
    key = (
        frame["invoice_no"].astype(str)
        + "|"
        + frame["stock_code"].astype(str)
        + "|"
        + frame["quantity"].astype("Int64").astype(str)
        + "|"
        + frame["invoice_date"].astype(str)
        + "|"
        + frame["unit_price"].astype(str)
        + "|"
        + frame["customer_id"].astype("Int64").astype(str)
    )
    return key.map(lambda value: hashlib.md5(value.encode("utf-8")).hexdigest())


def load_raw_frame() -> pd.DataFrame:
    """Читает `raw.invoices` с приведением типов."""
    frame = read_table("raw", "invoices")
    if frame.empty:
        raise RuntimeError("Слой raw пуст: выполните python -m src.data.load_raw")
    frame["invoice_date"] = pd.to_datetime(frame["invoice_date"], errors="coerce")
    frame["customer_id"] = pd.to_numeric(frame["customer_id"], errors="coerce").astype("Int64")
    frame["quantity"] = pd.to_numeric(frame["quantity"], errors="coerce").astype("Int64")
    frame["unit_price"] = pd.to_numeric(frame["unit_price"], errors="coerce")
    for column in ("invoice_no", "stock_code", "description", "country"):
        frame[column] = frame[column].astype("string").str.strip()
    frame["country"] = frame["country"].str.upper()
    frame["description"] = frame["description"].fillna("unknown")
    return frame


def split_raw(frame: pd.DataFrame) -> dict[str, int]:
    """Счётчики отбраковки по каждому правилу (для data quality report)."""
    is_cancel = frame["invoice_no"].str.upper().str.startswith("C", na=False).fillna(False)
    is_return_qty = frame["quantity"].fillna(0) < 0
    return {
        "rows_raw": int(len(frame)),
        "no_customer": int(frame["customer_id"].isna().sum()),
        "cancel_invoices": int(is_cancel.sum()),
        "negative_quantity": int(is_return_qty.sum()),
        "nonpositive_price": int((frame["unit_price"].fillna(0) <= 0).sum()),
        "bad_stock_code": int((~frame["stock_code"].fillna("").str.match(STOCK_CODE_PATTERN)).sum()),
        "null_invoice_date": int(frame["invoice_date"].isna().sum()),
    }


def build_cleaned(raw: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """Делит raw на продажи и возвраты, дедуплицирует, собирает справочник клиентов."""
    stats = split_raw(raw)
    frame = raw.copy()
    is_cancel = frame["invoice_no"].str.upper().str.startswith("C", na=False).fillna(False)

    known_customer = frame["customer_id"].notna()
    is_return = is_cancel | (frame["quantity"].fillna(0) < 0)
    good_price = frame["unit_price"].fillna(0) > 0
    good_sku = frame["stock_code"].fillna("").str.match(STOCK_CODE_PATTERN).fillna(False)
    good_qty = frame["quantity"].fillna(0) > 0

    sales = frame[known_customer & ~is_return & good_price & good_sku & good_qty].copy()
    returns = frame[known_customer & is_return & good_price].copy()

    sales["line_amount"] = (sales["quantity"].astype("float64") * sales["unit_price"]).round(2)
    sales["row_hash"] = _row_hash(sales)
    before_dedup = len(sales)
    sales = sales.drop_duplicates(subset="row_hash", keep="first")
    stats["sales_duplicates_removed"] = before_dedup - len(sales)

    returns["refund_amount"] = (returns["quantity"].abs() * returns["unit_price"]).round(2)
    returns["row_hash"] = _row_hash(returns)
    returns = returns.drop_duplicates(subset="row_hash", keep="first")

    # timestamptz-колонки схемы: pandas Timestamp (UTC) вместо ISO-строки —
    # иначе psycopg отправит VARCHAR и PostgreSQL ответит DatatypeMismatch
    stamps = pd.Timestamp.now(tz="UTC").floor("s")
    sales_out = sales.assign(
        invoice_ts_date=sales["invoice_date"].dt.date, created_at=stamps
    )[CLEANED_SALES_COLUMNS].reset_index(drop=True)
    returns_out = returns.assign(created_at=stamps)[CLEANED_RETURNS_COLUMNS].reset_index(drop=True)

    customers = (
        sales.groupby("customer_id", observed=True)
        .agg(
            country=("country", "last"),
            first_invoice_date=("invoice_date", "min"),
            last_invoice_date=("invoice_date", "max"),
        )
        .reset_index()
    )
    customers["first_invoice_date"] = customers["first_invoice_date"].dt.date
    customers["last_invoice_date"] = customers["last_invoice_date"].dt.date
    customers["updated_at"] = stamps

    stats["rows_sales"] = len(sales_out)
    stats["rows_returns"] = len(returns_out)
    stats["customers"] = len(customers)
    stats["share_kept"] = round(len(sales_out) / max(stats["rows_raw"], 1), 4)
    return sales_out, returns_out, customers, stats


def step_clean() -> dict:
    """Стадия cleaned: пишет `cleaned.invoices`, `cleaned.returns`, `cleaned.customers`."""
    with run_log("etl.clean", source="raw.invoices") as run:
        raw = load_raw_frame()
        run.rows_read = len(raw)
        sales, returns, customers, stats = build_cleaned(raw)
        write_df(sales, "cleaned", "invoices", if_exists="truncate")
        write_df(returns, "cleaned", "returns", if_exists="truncate")
        write_df(customers, "cleaned", "customers", if_exists="truncate")
        run.rows_written = len(sales) + len(returns)
        run.details = stats
    return stats


def default_observation_dates() -> list[str]:
    """Даты наблюдения для обучения: бэкфилл от `BACKFILL_START` + валидация + тест.

    Каждая дата — отдельный «замороженный» снапшот. Валидационная дата
    (`OBSERVATION_DATE_TRAIN + LABEL_HORIZON_DAYS`) выбрана так, чтобы окна
    меток обучающих дат с ней не пересекались -> честный rolling-origin.
    """
    from datetime import timedelta

    import pandas as pd

    train_dates = pd.date_range(
        start=settings.backfill_start,
        end=settings.observation_date_train,
        freq=f"{settings.backfill_step_days}D",
    )
    dates = {value.date() for value in train_dates}
    dates.add(settings.observation_date_train)
    # валидация: дата наблюдения train + горизонт метки — окна меток не пересекаются
    dates.add(settings.observation_date_train + timedelta(days=settings.label_horizon_days))
    dates.add(settings.observation_date_test)
    return [value.isoformat() for value in sorted(dates)]


def step_features(dates: list[str] | None = None) -> dict[str, float]:
    """Стадия features: снапшоты, метки и витрина `features.ml_training_set`."""
    from datetime import date as date_cls  # локально, чтобы не путать имя параметра

    parsed = [date_cls.fromisoformat(value) for value in (dates or default_observation_dates())]
    return build_features_for_dates(parsed)


def step_enriched() -> dict[str, float]:
    """Стадия enriched: требует результата веб-скрапинга (`data/scraped/*.csv`)."""
    scraped = settings.path("data/scraped/books_catalog.csv")
    if not scraped.exists():
        log.warning(
            "enriched skipped: нет каталога",
            extra={"extra_fields": {"expected_file": str(scraped)}},
        )
        return {"enriched": 0}
    from src.scraping.category_mapper import build_enrichment  # импорт по требованию

    return build_enrichment()


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="ETL пайплайна Retail Churn Radar")
    parser.add_argument(
        "--step",
        choices=["clean", "features", "enriched", "all"],
        default="all",
        help="какую стадию выполнить (all = clean + features + enriched + validate)",
    )
    parser.add_argument(
        "--dates",
        nargs="*",
        default=None,
        help="даты наблюдения для стадии features (по умолчанию из .env)",
    )
    parser.add_argument("--skip-validate", action="store_true", help="не запускать проверки качества")
    args = parser.parse_args(argv)

    if args.step in {"clean", "all"}:
        stats = step_clean()
        log.info("cleaned built", extra={"extra_fields": stats})
    if args.step in {"features", "all"}:
        sizes = step_features(args.dates)
        log.info("features built", extra={"extra_fields": sizes})
    if args.step in {"enriched", "all"}:
        step_enriched()
    if args.step == "all" and not args.skip_validate:
        from src.data import validate

        return validate.main([])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

