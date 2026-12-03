"""Витрина -> Dataset: признаки, сплит по датам, winsorize (Блоки 3.1, 3.2)."""
from __future__ import annotations

import pandas as pd
import pytest
from src.features.snapshot import DERIVED_FEATURES, FEATURE_COLUMNS
from src.models import datasets


def _make_frame(dates: tuple[str, ...] = ("2011-06-01", "2011-09-01"), per_date: int = 4) -> pd.DataFrame:
    """Синтетическая витрина: все базовые признаки + таргет."""
    rows = []
    for date in dates:
        for index in range(per_date):
            row = {column: float(index + 1) for column in FEATURE_COLUMNS if column != "country"}
            row["country"] = "United Kingdom" if index % 2 == 0 else "Germany"
            row["customer_id"] = 1000 + index
            row["observation_date"] = date
            row["target"] = index % 2
            row["is_churned"] = index % 2
            rows.append(row)
    return pd.DataFrame(rows)


def test_to_dataset_adds_derived_and_types() -> None:
    dataset = datasets.to_dataset(_make_frame(("2011-06-01",)))

    for column in DERIVED_FEATURES:
        assert column in dataset.X.columns
    assert dataset.X["country"].dtype.name.startswith("string") or dataset.X["country"].dtype == object
    assert all(str(dtype) == "float64" for dtype in dataset.X.drop(columns=["country"]).dtypes)
    assert set(dataset.y.unique()) <= {0, 1}
    assert len(dataset) == 4
    assert 0.0 <= dataset.positive_rate <= 1.0
    assert dataset.observation_date == "2011-06-01"


def test_split_by_observation_date_is_out_of_time() -> None:
    train, test = datasets.split_by_observation_date(_make_frame(), test_date="2011-09-01")

    assert train.observation_date == "2011-06-01"
    assert test.observation_date == "2011-09-01"
    assert len(train) == 4
    assert len(test) == 4
    assert list(train.features) == list(test.features)


def test_split_requires_test_date() -> None:
    with pytest.raises(RuntimeError, match="нет тестовой даты"):
        datasets.split_by_observation_date(_make_frame(), test_date="2012-01-01")


def test_split_rejects_train_after_test() -> None:
    with pytest.raises(RuntimeError):
        datasets.split_by_observation_date(_make_frame(), train_date="2011-09-01", test_date="2011-09-01")


def test_winsorize_caps_money_features() -> None:
    train, other = datasets.split_by_observation_date(_make_frame(), test_date="2011-09-01")
    train.X.loc[train.X.index[-1], "revenue_total"] = 1e6
    other.X.loc[other.X.index[-1], "revenue_total"] = 1e6

    capped_train, capped_other = datasets.winsorize(train, other, quantile=0.5)

    assert capped_train.X["revenue_total"].max() < 1e6
    assert capped_other.X["revenue_total"].max() < 1e6
    assert capped_other.X["revenue_total"].max() == pytest.approx(capped_train.X["revenue_total"].max())


def test_feature_columns_skip_empty_enrichment() -> None:
    frame = _make_frame(("2011-06-01",))
    assert "market_price_gap" not in datasets.feature_columns(frame)

    frame["market_price_gap"] = [1.0, None, None, 2.0]
    assert "market_price_gap" in datasets.feature_columns(frame)
