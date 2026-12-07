"""Загрузка источника Online Retail в слой `raw` + журнал `audit.load_runs`.

Слой `raw` повторяет файл: те же строки, включая отмены и гостевые покупки.
Приведение типов минимальное (файл -> типы колонок таблицы), фильтров нет —
все правила живут в `src/data/etl.py`.

Запуск:
    python -m src.data.load_raw                # data/raw/data.csv
    python -m src.data.load_raw --path data/raw/Online Retail.xlsx
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import pandas as pd

from src.config import settings
from src.db import run_log, write_df
from src.logging_conf import get_logger

log = get_logger("src.data.load_raw")

STAGE = "raw.load"

#: канонические имена колонок (как в `raw.invoices`)
RAW_COLUMNS = [
    "invoice_no",
    "stock_code",
    "description",
    "quantity",
    "invoice_date",
    "unit_price",
    "customer_id",
    "country",
]

_ALIASES = {
    "invoiceno": "invoice_no",
    "invoicenumber": "invoice_no",
    "stockcode": "stock_code",
    "description": "description",
    "quantity": "quantity",
    "invoicedate": "invoice_date",
    "unitprice": "unit_price",
    "customerid": "customer_id",
    "country": "country",
}


def _canonical_names(columns: list[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for column in columns:
        key = re.sub(r"[^a-z0-9]", "", str(column).lower())
        if key in _ALIASES:
            mapping[column] = _ALIASES[key]
    return mapping


def _read_csv(path: Path) -> pd.DataFrame:
    """CSV из датасета хранится в ISO-8859-1 (см. data/README.md)."""
    try:
        return pd.read_csv(path, encoding="ISO-8859-1", low_memory=False)
    except UnicodeDecodeError:
        log.warning("latin-1 decode failed, falling back to utf-8")
        return pd.read_csv(path, encoding="utf-8", low_memory=False)


def read_source(path: Path | None = None) -> pd.DataFrame:
    """Читает файл источника (CSV или XLSX) и приводит имена колонок к канону."""
    source = path or settings.path(settings.raw_csv)
    if not source.exists():
        raise FileNotFoundError(
            f"Не найден файл источника: {source}. "
            "Скачайте данные: python -m scripts.download_data"
        )
    raw = pd.read_excel(source, engine="openpyxl") if source.suffix.lower() == ".xlsx" else _read_csv(source)

    mapping = _canonical_names(list(raw.columns))
    missing = set(RAW_COLUMNS) - set(mapping.values())
    if missing:
        raise ValueError(f"В файле нет обязательных колонок: {sorted(missing)}; есть: {list(raw.columns)}")

    df = raw.rename(columns=mapping)[RAW_COLUMNS].copy()
    df["customer_id"] = pd.to_numeric(df["customer_id"], errors="coerce").astype("Int64")
    df["quantity"] = pd.to_numeric(df["quantity"], errors="coerce").astype("Int64")
    df["unit_price"] = pd.to_numeric(df["unit_price"], errors="coerce").astype("float64")
    df["invoice_date"] = pd.to_datetime(df["invoice_date"], errors="coerce")
    for column in ("invoice_no", "stock_code", "description", "country"):
        df[column] = df[column].astype("string").str.strip()
    df.loc[df["description"].isna(), "description"] = "unknown"
    return df


def load_raw(path: Path | None = None) -> int:
    """Пишет источник в `raw.invoices`; возвращает число строк."""
    source = path or settings.path(settings.raw_csv)
    with run_log(STAGE, source=str(source)) as run:
        df = read_source(source)
        run.rows_read = len(df)
        run.details = {
            "columns": list(df.columns),
            "missing_customer_share": round(float(df["customer_id"].isna().mean()), 4),
            "cancel_share": round(
                float(
                    df["invoice_no"]
                    .astype("string")
                    .str.upper()
                    .str.startswith("C", na=False)
                    .fillna(False)
                    .mean()
                ),
                4,
            ),
            "date_min": str(df["invoice_date"].min()),
            "date_max": str(df["invoice_date"].max()),
            "n_customers": int(df["customer_id"].nunique(dropna=True)),
        }
        df = df.assign(loaded_at=pd.Timestamp.now(tz="UTC").tz_localize(None).floor("s"))
        run.rows_written = write_df(df, "raw", "invoices", if_exists="truncate")
    return run.rows_written


def main() -> int:
    parser = argparse.ArgumentParser(description="Загрузка Online Retail в слой raw")
    parser.add_argument("--path", type=Path, default=None, help="путь к CSV/XLSX (по умолчанию RAW_CSV)")
    args = parser.parse_args()
    rows = load_raw(args.path)
    log.info("raw loaded", extra={"extra_fields": {"rows": rows}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
