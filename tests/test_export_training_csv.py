"Экспорт витрины в CSV для контейнера TRAIN_DOKER."
from __future__ import annotations

import pandas as pd
from scripts import export_training_csv
from src.features.snapshot import FEATURE_COLUMNS


def _make_frame() -> pd.DataFrame:
    rows = []
    for date in ("2011-06-01", "2011-09-01"):
        for index in range(4):
            row = {column: float(index + 1) for column in FEATURE_COLUMNS if column != "country"}
            row["country"] = "United Kingdom"
            row["customer_id"] = 1000 + index
            row["observation_date"] = date
            row["target"] = index % 2
            rows.append(row)
    return pd.DataFrame(rows)


def test_attach_enrichment_keeps_frame_when_layer_missing(monkeypatch) -> None:
    frame = _make_frame()

    def _unavailable(*_args, **_kwargs):
        raise RuntimeError("enriched layer is absent")

    monkeypatch.setattr(export_training_csv, "read_table", _unavailable)

    assert export_training_csv.attach_enrichment(frame) is frame


def test_attach_enrichment_merges_available_columns(monkeypatch) -> None:
    frame = _make_frame()
    enriched = frame[["customer_id", "observation_date"]].copy()
    enriched["market_price_gap"] = 1.5
    monkeypatch.setattr(export_training_csv, "read_table", lambda *_args, **_kwargs: enriched)

    result = export_training_csv.attach_enrichment(frame)

    assert result["market_price_gap"].eq(1.5).all()
    assert len(result) == len(frame)


def test_export_writes_csv_with_required_columns(tmp_path, monkeypatch) -> None:
    frame = _make_frame()
    monkeypatch.setattr(export_training_csv.ds, "load_training_set", lambda: frame)
    monkeypatch.setattr(export_training_csv, "attach_enrichment", lambda data: data)
    out = tmp_path / "nested" / "ml_training_set.csv"

    path = export_training_csv.export(out)

    written = pd.read_csv(path)
    assert path == out and out.exists()
    assert {"customer_id", "observation_date", "target"} <= set(written.columns)
    assert len(written) == len(frame)
