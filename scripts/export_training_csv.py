"Экспорт витрины `features.ml_training_set` в CSV — датасет для контейнера TRAIN_DOKER."
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
from src.config import settings
from src.db import read_table
from src.features.snapshot import ENRICHED_FEATURES
from src.logging_conf import configure_logging, get_logger
from src.models import datasets as ds

log = get_logger("scripts.export_training_csv")


def attach_enrichment(frame: pd.DataFrame) -> pd.DataFrame:
    "Добавляет enriched-колонки, если слой `enriched.customer_features` заполнен."
    try:
        enriched = read_table("enriched", "customer_features")
    except Exception:  # noqa: BLE001
        log.info("enriched layer is not available")
        return frame
    if enriched.empty:
        return frame
    keys = [c for c in ["customer_id", "observation_date", *ENRICHED_FEATURES] if c in enriched.columns]
    merged = frame.merge(enriched[keys], on=["customer_id", "observation_date"], how="left")
    log.info("enrichment attached", extra={"extra_fields": {"columns": keys}})
    return merged


def export(out: Path) -> Path:
    "Пишет CSV с признаками, меткой и служебными колонками витрины."
    frame = attach_enrichment(ds.load_training_set())
    out.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(out, index=False, encoding="utf-8")
    dates = sorted(frame["observation_date"].astype(str).unique())
    enriched = [c for c in ENRICHED_FEATURES if c in frame.columns and frame[c].notna().any()]
    log.info(
        "csv exported",
        extra={
            "extra_fields": {
                "path": str(out),
                "rows": len(frame),
                "columns": len(frame.columns),
                "dates": dates,
                "enriched": enriched,
            }
        },
    )
    print(f"CSV: {out} | строк: {len(frame)} | колонок: {len(frame.columns)}")
    print(f"даты наблюдения: {dates}")
    print(f"enriched-колонки: {enriched or 'нет (слой enriched.customer_features пуст)'}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Экспорт витрины обучения в CSV")
    parser.add_argument(
        "--out",
        default=str(settings.reports_path / "ml_training_set.csv"),
        help="путь итогового CSV",
    )
    args = parser.parse_args(argv)
    configure_logging(settings.api_log_level)
    export(Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
