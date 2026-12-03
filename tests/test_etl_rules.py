"""Правила очистки: что отбрасывается, что попадает в возвраты (docs/04 §3.2)."""
from __future__ import annotations

import pandas as pd
import pytest
from src.data.etl import build_cleaned


def _raw(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    frame["invoice_date"] = pd.to_datetime(frame["invoice_date"])
    frame["customer_id"] = pd.to_numeric(frame["customer_id"], errors="coerce").astype("Int64")
    frame["quantity"] = pd.to_numeric(frame["quantity"]).astype("Int64")
    frame["unit_price"] = pd.to_numeric(frame["unit_price"]).astype("float64")
    for column in ("invoice_no", "stock_code", "description", "country"):
        frame[column] = frame[column].astype("string")
    return frame


@pytest.fixture()
def raw_frame() -> pd.DataFrame:
    common = {
        "description": "item",
        "country": "United Kingdom",
        "invoice_date": "2011-05-01 10:00",
        "quantity": 2,
        "unit_price": 5.0,
    }
    return _raw(
        [
            {**common, "invoice_no": "100001", "stock_code": "85123A", "customer_id": 1},
            # точный дубль предыдущей строки -> должен схлопнуться
            {**common, "invoice_no": "100001", "stock_code": "85123A", "customer_id": 1},
            # отмена -> cleaned.returns, не продажи
            {**common, "invoice_no": "C100002", "stock_code": "85123A", "customer_id": 1},
            # отрицательное количество -> возврат
            {**common, "invoice_no": "100003", "stock_code": "85123A", "customer_id": 2, "quantity": -1},
            # нулевая цена -> отбрасывается
            {**common, "invoice_no": "100004", "stock_code": "85123A", "customer_id": 2, "unit_price": 0.0},
            # служебный StockCode -> отбрасывается
            {**common, "invoice_no": "100005", "stock_code": "POST", "customer_id": 3},
            # гостевая покупка без CustomerID -> отбрасывается
            {**common, "invoice_no": "100006", "stock_code": "85123A", "customer_id": None},
        ]
    )


def test_sales_and_returns_split(raw_frame: pd.DataFrame) -> None:
    sales, returns, customers, stats = build_cleaned(raw_frame)

    assert stats["rows_raw"] == 7
    assert stats["no_customer"] == 1
    assert stats["cancel_invoices"] == 1
    assert stats["bad_stock_code"] == 1
    assert stats["nonpositive_price"] == 1

    assert len(sales) == 1
    assert sales.iloc[0]["invoice_no"] == "100001"
    assert sales.iloc[0]["line_amount"] == 10.0
    assert len(returns) == 2
    assert set(returns["invoice_no"]) == {"C100002", "100003"}
    assert float(returns["refund_amount"].max()) == 10.0
    # справочник клиентов строится по продажам: клиент 2 попал только в возвраты
    assert set(customers["customer_id"]) == {1}


def test_row_hash_deduplicates(raw_frame: pd.DataFrame) -> None:
    sales, _, _, stats = build_cleaned(raw_frame)
    assert stats["sales_duplicates_removed"] == 1
    assert sales["row_hash"].is_unique


def test_cleaned_rejects_invalid_sales(raw_frame: pd.DataFrame) -> None:
    sales, _, _, _ = build_cleaned(raw_frame)
    assert (sales["quantity"] > 0).all()
    assert (sales["unit_price"] > 0).all()
    assert sales["stock_code"].str.match(r"^[0-9]{5}[A-Za-z]?$").all()
