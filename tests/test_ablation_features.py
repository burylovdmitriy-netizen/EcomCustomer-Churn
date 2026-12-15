"""E6 ablation: группы признаков, фильтр колонок, bootstrap-ДИ и вердикт H1."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scripts import ablation_features
from src.features.snapshot import FEATURE_COLUMNS
from src.models import datasets


def _make_frame(dates: tuple[str, ...] = ("2011-06-01", "2011-09-01"), per_date: int = 30):
    rows = []
    for date in dates:
        for index in range(per_date):
            row = {column: float(index % 7 + 1) for column in FEATURE_COLUMNS if column != "country"}
            row["country"] = "United Kingdom" if index % 2 == 0 else "Germany"
            row["recency_days"] = float(index)
            row["n_invoices_total"] = float(index % 3)
            row["customer_id"] = 1000 + index
            row["observation_date"] = date
            row["target"] = 1 if index % 3 == 0 else 0
            row["is_churned"] = row["target"]
            rows.append(row)
    return pd.DataFrame(rows)


def test_feature_sets_only_use_catalog_columns():
    for name, columns in ablation_features.FEATURE_SETS.items():
        unknown = set(columns) - set(FEATURE_COLUMNS)
        assert not unknown, f"{name}: колонок нет в витрине: {sorted(unknown)}"
    assert set(ablation_features.STATIC_STRICT) <= set(ablation_features.STATIC_DOC)
    assert ablation_features.FEATURE_SETS["full"] == ()


def test_restrict_keeps_only_requested_columns_in_dataset_order():
    dataset = datasets.to_dataset(_make_frame(("2011-06-01",)))
    strict = ablation_features.restrict(dataset, ablation_features.STATIC_STRICT)

    assert set(strict.features) == set(ablation_features.STATIC_STRICT)
    assert list(strict.features) == [c for c in dataset.features if c in strict.features]
    assert list(strict.X.columns) == list(strict.features)
    assert strict.X.index.equals(dataset.X.index)
    assert strict.positive_rate == dataset.positive_rate


def test_restrict_with_empty_keep_returns_all_features():
    dataset = datasets.to_dataset(_make_frame(("2011-06-01",)))
    assert ablation_features.restrict(dataset, ()) is dataset


def test_restrict_rejects_unknown_columns():
    dataset = datasets.to_dataset(_make_frame(("2011-06-01",)))
    with pytest.raises(ValueError, match="не найден"):
        ablation_features.restrict(dataset, ("no_such_feature",))


def test_bootstrap_delta_is_zero_for_identical_probabilities():
    y = pd.Series([0, 1] * 20)
    proba = np.linspace(0.05, 0.95, len(y))
    mean, low, high = ablation_features.bootstrap_delta(y, proba, proba.copy(), n_boot=200)

    assert (mean, low, high) == (0.0, 0.0, 0.0)


def test_bootstrap_delta_detects_informative_model():
    rng = np.random.default_rng(0)
    y = pd.Series(rng.integers(0, 2, 400))
    good = np.clip(y.to_numpy() * 0.6 + rng.normal(0.2, 0.2, 400), 0, 1)
    bad = rng.random(400)
    mean, low, high = ablation_features.bootstrap_delta(y, good, bad, n_boot=200)

    assert mean > 0.05
    assert low > 0
    assert low <= mean <= high


@pytest.mark.parametrize(
    ("mean", "low", "high", "expected"),
    [
        (0.0045, -0.0062, 0.0148, "опровергнута"),
        (0.1500, 0.0400, 0.2600, "подтверждена"),
        (0.1500, -0.0100, 0.3000, "опровергнута"),
    ],
)
def test_h1_verdict_follows_preregistered_criterion(mean, low, high, expected):
    verdict = ablation_features.h1_verdict(mean, low, high)
    assert expected in verdict


def test_run_slice_reports_metrics_and_bootstrap_interval():
    result = ablation_features.run_slice(
        _make_frame(("2011-06-01", "2011-09-01")),
        test_date="2011-09-01",
        names=("full", "static_strict"),
        n_boot=50,
    )

    assert result["slice"] == "2011-09-01"
    assert (result["fit_rows"], result["val_rows"]) == (30, 30)
    assert set(result["sets"]) == {"full", "static_strict"}
    assert result["sets"]["static_strict"]["n_features"] == len(ablation_features.STATIC_STRICT)
    for metrics in result["sets"].values():
        assert 0.0 <= metrics["pr_auc"] <= 1.0
        assert 0.0 <= metrics["brier"] <= 1.0
    delta = result["delta_vs_full"]["static_strict"]
    assert {"delta_point", "delta_bootstrap_mean", "ci_low", "ci_high"} <= set(delta)
    assert delta["ci_low"] <= delta["delta_point"] <= delta["ci_high"]
    table = ablation_features.to_table(result)
    assert list(table["набор"]) == ["full", "static_strict"]
    assert table.loc[0, "Δ PR-AUC"] == "—"


def test_run_slice_rejects_unknown_set_name():
    with pytest.raises(KeyError, match="неизвестный набор"):
        ablation_features.run_slice(
            _make_frame(("2011-06-01", "2011-09-01")),
            test_date="2011-09-01",
            names=("full", "nope"),
            n_boot=10,
        )
