"""Point-in-time корректность признаков и меток (главный тест на утечку)."""
from __future__ import annotations

import pandas as pd
from src.features.snapshot import add_derived_features, build_labels, build_snapshot


def test_snapshot_ignores_future_purchases(invoices_frame: pd.DataFrame) -> None:
    snapshot = build_snapshot("2011-03-01", invoices=invoices_frame, returns=pd.DataFrame())
    by_customer = snapshot.set_index("customer_id")

    # клиент 1 покупал 10.01 и 10.02 -> recency 19 дней, три счёта до отсечки нет
    assert int(by_customer.loc[1, "recency_days"]) == 19
    assert int(by_customer.loc[1, "n_invoices_total"]) == 2

    # покупка 10.03 (после отсечки) не должна влиять на снапшот на 01.03
    later = invoices_frame[invoices_frame["customer_id"] == 1].copy()
    assert later["invoice_date"].max() > pd.Timestamp("2011-03-01")
    assert int(by_customer.loc[1, "n_invoices_90d"]) == 2

    # одиночная покупка 15.01 -> recency 45 дней
    assert int(by_customer.loc[3, "recency_days"]) == 45


def test_snapshot_excludes_purchase_on_observation_date(
    invoices_frame: pd.DataFrame,
) -> None:
    frame = invoices_frame.copy()
    extra = frame.iloc[[0]].copy()
    extra["invoice_no"] = "SAME_DAY"
    extra["invoice_date"] = pd.Timestamp("2011-03-01 12:00")
    with_same_day = pd.concat([frame, extra], ignore_index=True)

    before = build_snapshot("2011-03-01", invoices=with_same_day, returns=pd.DataFrame())
    row = before.set_index("customer_id").loc[1]
    assert int(row["recency_days"]) == 19  # покупка в день отсечки не учитывается
    assert int(row["n_invoices_total"]) == 2


def test_labels_use_only_window_after_observation(invoices_frame: pd.DataFrame) -> None:
    labels = build_labels("2011-03-01", horizon_days=90, invoices=invoices_frame)
    by_customer = labels.set_index("customer_id")

    assert bool(by_customer.loc[1, "is_churned"]) is False
    # ближайшая покупка после отсечки — 10.03, значит 9 дней до следующей покупки
    assert int(by_customer.loc[1, "days_to_next_purchase"]) == 9
    assert bool(by_customer.loc[2, "is_churned"]) is True
    assert bool(by_customer.loc[3, "is_churned"]) is True
    assert (labels["label_window_end"] == pd.Timestamp("2011-05-30").date()).all()


def test_derived_features_are_finite(invoices_frame: pd.DataFrame) -> None:
    snapshot = build_snapshot("2011-03-01", invoices=invoices_frame, returns=pd.DataFrame())
    derived = add_derived_features(snapshot)
    for column in ("recency_ratio", "invoices_ratio_30_90", "revenue_per_day", "active_share"):
        assert derived[column].notna().all()
        assert abs(derived[column]).max() < 1e6
