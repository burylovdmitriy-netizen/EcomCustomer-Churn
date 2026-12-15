"""CLI EDA-профиля: секции статистики, баланс метки, корреляции, коды возврата."""
from __future__ import annotations

import pandas as pd
import pytest
from scripts import eda_profile


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "customer_id": [1, 2, 3, 4],
            "observation_date": ["2011-06-01", "2011-06-01", "2011-09-01", "2011-09-01"],
            "recency_days": [10, 20, None, 40],
            "revenue_90d": [100.0, 200.0, 300.0, 400.0],
            "country": ["UK", "UK", "DE", None],
            "is_churned": [0, 1, 0, 1],
        }
    )


def test_sources_registry_covers_pipeline_layers():
    assert set(eda_profile.SOURCES) == {"raw", "cleaned", "snapshot", "training"}
    assert eda_profile.SOURCES["training"].loader is eda_profile._load_training


def test_numeric_profile_reports_quantiles_and_missing_share():
    profile = eda_profile.numeric_profile(_frame())
    assert list(profile.index) == ["customer_id", "recency_days", "revenue_90d", "is_churned"]
    assert int(profile.loc["recency_days", "count"]) == 3
    assert float(profile.loc["recency_days", "missing_%"]) == 25.0
    assert float(profile.loc["revenue_90d", "p50"]) == 250.0
    assert float(profile.loc["revenue_90d", "max"]) == 400.0


def test_numeric_profile_ignores_frames_without_numbers():
    profile = eda_profile.numeric_profile(pd.DataFrame({"country": ["UK", "DE"]}))
    assert profile.empty


def test_categorical_profile_shows_top_values_and_unique():
    profile = eda_profile.categorical_profile(_frame(), top=2)
    assert "country" in profile.index
    assert int(profile.loc["country", "unique"]) == 2
    assert profile.loc["country", "top_values"].startswith("UK=2")
    assert "observation_date" in profile.index


def test_datetime_profile_empty_for_string_dates():
    assert eda_profile.datetime_profile(_frame()).empty


def test_missing_profile_sorted_by_share():
    profile = eda_profile.missing_profile(_frame(), top=5)
    assert set(profile.index) == {"country", "recency_days"}
    assert profile["missing_%"].is_monotonic_decreasing
    assert int(profile.loc["country", "missing_rows"]) == 1
    assert int(profile.loc["recency_days", "missing_rows"]) == 1


def test_label_balance_global_and_by_observation_date():
    frame = _frame()
    label = eda_profile.label_column(frame)
    assert label == "is_churned"
    balance = eda_profile.label_balance(frame, label)
    assert int(balance.loc["все строки", "customers"]) == 4
    assert float(balance.loc["все строки", "churn_rate"]) == 0.5
    assert int(balance.loc["2011-09-01", "customers"]) == 2


def test_target_correlations_excludes_label_columns():
    corr = eda_profile.target_correlations(_frame(), top=5)
    assert "is_churned" not in corr.index
    assert "revenue_90d" in corr.index
    assert float(corr.loc["revenue_90d"]) == pytest.approx(0.4472, rel=1e-3)


def test_target_correlations_empty_without_label():
    assert eda_profile.target_correlations(pd.DataFrame({"a": [1, 2, 3]})).empty


def test_numeric_profile_includes_bool_flags():
    frame = _frame().assign(is_wholesale=[True, False, True, False])
    profile = eda_profile.numeric_profile(frame)
    assert profile.loc["is_wholesale", "dtype"] == "bool"
    assert float(profile.loc["is_wholesale", "mean"]) == 0.5
    assert "is_wholesale" not in eda_profile.categorical_profile(frame).index


def test_target_correlations_support_bool_label():
    frame = _frame().drop(columns=["is_churned", "recency_days"])
    frame["is_churned"] = [False, True, False, True]
    corr = eda_profile.target_correlations(frame, top=3)
    assert "is_churned" not in corr.index
    assert "revenue_90d" in corr.index
    assert float(corr.loc["revenue_90d"]) == pytest.approx(0.4472, rel=1e-3)


def test_list_flag_prints_sources(capsys):
    assert eda_profile.main(["--list"]) == 0
    printed = capsys.readouterr().out
    assert "training" in printed
    assert "features.ml_training_set" in printed


def test_missing_date_column_returns_two(capsys, monkeypatch):
    frame = pd.DataFrame({"customer_id": [1], "is_churned": [0]})
    monkeypatch.setitem(
        eda_profile.SOURCES, "snapshot", eda_profile.Source("snapshot", "тест", lambda: frame)
    )
    code = eda_profile.main(["--source", "snapshot", "--date", "2011-09-01"])
    assert code == 2
    assert "нет колонки observation_date" in capsys.readouterr().err
