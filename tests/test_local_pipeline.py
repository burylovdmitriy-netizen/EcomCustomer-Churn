"""Сквозной прогон локального режима: CSV -> raw -> cleaned -> features -> кэш -> online."""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from src.data import etl, load_raw, validate
from src.db import fetch_all, table
from src.feature_store import materialize, online
from src.features.snapshot import DERIVED_FEATURES

pytestmark = pytest.mark.slow

DATES = ["2011-04-01", "2011-05-01"]


@pytest.fixture(scope="module")
def source_csv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Синтетический источник в формате Kaggle: 24 клиента, отмены, возврат, гость."""
    rows: list[tuple] = []
    start = date(2010, 12, 6)
    for offset, customer in enumerate(range(10001, 10025)):
        # половина клиентов «уходит»: их покупки заканчиваются раньше
        last_day = date(2011, 5, 20) if offset % 2 == 0 else date(2011, 2, 10)
        day = start + timedelta(days=offset % 5)
        while day <= last_day:
            rows.append((
                f"INV{customer}{day:%m%d}",
                f"{10000 + offset}",
                "WHITE HANGING HEART",
                12 + offset,
                f"{day:%m/%d/%Y} 10:00",
                2.5 + offset / 10,
                customer,
                "United Kingdom" if offset % 3 else "Germany",
            ))
            day += timedelta(days=21)

    rows.append(("C100011", "10001", "cancelled", -5, "01/20/2011 09:00", 2.5, 10001, "United Kingdom"))
    rows.append(("R100021", "10002", "return", -3, "02/15/2011 09:00", 2.6, 10002, "United Kingdom"))
    rows.append(("INVG001", "10003", "guest purchase", 4, "03/15/2011 09:00", 2.7, None, "France"))

    frame = pd.DataFrame(
        rows,
        columns=[
            "InvoiceNo", "StockCode", "Description", "Quantity",
            "InvoiceDate", "UnitPrice", "CustomerID", "Country",
        ],
    )
    path = tmp_path_factory.mktemp("pipeline") / "data.csv"
    frame.to_csv(path, index=False, encoding="ISO-8859-1")
    return path


def test_load_raw_writes_source_rows(source_csv: Path) -> None:
    expected = len(pd.read_csv(source_csv, encoding="ISO-8859-1"))
    rows = load_raw.load_raw(source_csv)
    assert rows == expected
    runs = fetch_all(f"SELECT stage, status, rows_written FROM {table('audit', 'load_runs')}")
    assert any(run["stage"] == "raw.load" and run["status"] == "success" for run in runs)


def test_missing_columns_are_reported(tmp_path: Path) -> None:
    broken = tmp_path / "broken.csv"
    broken.write_text("OnlyColumn\n1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="обязательных колонок"):
        load_raw.read_source(broken)


def test_clean_splits_sales_and_returns(source_csv: Path) -> None:
    load_raw.load_raw(source_csv)
    stats = etl.step_clean()

    assert stats["rows_sales"] > 0
    assert stats["rows_returns"] == 2  # отмена (C...) и возврат с положительной ценой
    assert stats["no_customer"] == 1
    assert stats["cancel_invoices"] == 1
    assert stats["customers"] == 24


def test_features_and_validate(source_csv: Path) -> None:
    load_raw.load_raw(source_csv)
    etl.step_clean()
    sizes = etl.step_features(DATES)

    assert sizes["training_rows"] > 0
    assert 0.0 <= sizes[f"churn_rate_{DATES[0]}"] <= 1.0

    checks = validate.run_checks()
    assert checks
    assert all(isinstance(check, validate.CheckResult) for check in checks)
    assert "OK" in str(checks[0]) or "FAIL" in str(checks[0])


def test_materialize_and_online_parity(
    source_csv: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    load_raw.load_raw(source_csv)
    etl.step_clean()
    etl.step_features(DATES)

    cache = tmp_path / "feature_cache.json"
    monkeypatch.setattr(materialize, "cache_file", lambda: cache)
    # локальный режим: даже если Redis запущен, тест проверяет файловый fallback
    monkeypatch.setattr(materialize, "redis_client", lambda: None)
    details = materialize.materialize(observation_date=DATES[-1])

    assert details["customers"] == 24
    assert details["target"] == "local-cache"
    payload = json.loads(cache.read_text(encoding="utf-8"))
    assert str(DATES[-1]) in payload["observation_dates"]

    monkeypatch.setattr(online, "cache_file", lambda: cache)
    # локальный режим: Redis не должен перебивать файловый кэш
    monkeypatch.setattr(online, "redis_client", lambda: None)
    monkeypatch.setitem(online._cache, "mtime", None)
    monkeypatch.setitem(online._cache, "data", {})

    customer_id = int(next(iter(payload["customers"])))
    features, source = online.get_online_features(customer_id)

    assert source == "cache"
    assert features["observation_date"] == DATES[-1]
    snapshot = fetch_all(
        f"SELECT * FROM {table('features', 'customer_snapshot')} "
        "WHERE observation_date = :obs AND customer_id = :cid",
        {"obs": DATES[-1], "cid": customer_id},
    )[0]
    for column in ("recency_days", "revenue_365d", "n_invoices_90d"):
        assert features[column] == pytest.approx(float(snapshot[column]), abs=1e-6)
    for name in DERIVED_FEATURES:
        assert isinstance(features[name], float)
