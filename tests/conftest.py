"""Общие фикстуры тестов: изолированная БД и каталог моделей во временной папке."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="churn_tests_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["LOCAL_DB_PATH"] = str(_TMP / "test.db")
os.environ["MODEL_DIR"] = str(_TMP / "models")
os.environ["MODEL_VERSION"] = "test_model"
os.environ["EXPLAIN_TOP_K"] = "3"

import pandas as pd  # noqa: E402
import pytest  # noqa: E402

TMP_DIR = _TMP


@pytest.fixture(scope="session")
def invoices_frame() -> pd.DataFrame:
    """Маленький набор продаж: 3 клиента, история + «будущее» после отсечки."""
    rows = [
        # customer 1: активен до отсечки и после (не уйдёт)
        (1, "A1", "2011-01-10", 10.0, 2),
        (1, "A1", "2011-02-10", 10.0, 2),
        (1, "A1", "2011-03-10", 10.0, 2),
        (1, "A1", "2011-05-10", 10.0, 2),
        # customer 2: покупал только до отсечки (уйдёт)
        (2, "B2", "2011-01-05", 20.0, 1),
        (2, "B2", "2011-02-20", 20.0, 1),
        # customer 3: единственная покупка задолго до отсечки (уйдёт)
        (3, "C3", "2011-01-15", 5.0, 3),
    ]
    frame = pd.DataFrame(
        rows, columns=["customer_id", "stock_code", "invoice_date", "unit_price", "quantity"]
    )
    frame["invoice_date"] = pd.to_datetime(frame["invoice_date"])
    frame["invoice_no"] = [f"INV{index}" for index in range(len(frame))]
    frame["description"] = "test"
    frame["country"] = "United Kingdom"
    frame["line_amount"] = frame["quantity"] * frame["unit_price"]
    frame["invoice_ts_date"] = frame["invoice_date"].dt.date
    frame["customer_id"] = frame["customer_id"].astype("int64")
    return frame


@pytest.fixture()
def observation_date() -> str:
    return "2011-03-01"
