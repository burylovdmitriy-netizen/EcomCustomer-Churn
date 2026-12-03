"""Проверки качества данных (docs/04_data_layers.md §7).

Возвращает ненулевой код, если хоть одна проверка провалилась — так ETL
не может «тихо» испортить витрину.

Запуск:
    python -m src.data.validate            # все проверки
    python -m src.data.validate --json     # результат в reports/dq_report.json
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import date

import pandas as pd

from src.config import settings
from src.db import read_table
from src.logging_conf import get_logger

log = get_logger("src.data.validate")


@dataclass
class CheckResult:
    """Одна проверка: ожидание и факт."""

    name: str
    value: float | int | str | None
    expected: str
    passed: bool

    def __str__(self) -> str:
        mark = "OK  " if self.passed else "FAIL"
        return f"[{mark}] {self.name}: {self.value} (ожидание: {self.expected})"


def _between(name: str, value: float | None, low: float, high: float) -> CheckResult:
    passed = value is not None and low <= float(value) <= high
    return CheckResult(name, value, f"{low}..{high}", passed)


def _equals(name: str, value: float | None, expected: float) -> CheckResult:
    return CheckResult(name, value, f"== {expected}", value is not None and float(value) == expected)


def _at_least(name: str, value: float | None, minimum: float) -> CheckResult:
    return CheckResult(name, value, f">= {minimum}", value is not None and float(value) >= minimum)


def run_checks() -> list[CheckResult]:
    """Выполняет набор проверок по всем слоям."""
    results: list[CheckResult] = []
    raw = read_table("raw", "invoices")
    cleaned = read_table("cleaned", "invoices")

    results.append(_equals("raw.invoices rows", len(raw), 541_909))
    if not raw.empty:
        customer_share = float(raw["customer_id"].isna().mean())
        cancel_share = float(
            raw["invoice_no"].astype("string").str.upper().str.startswith("C", na=False).fillna(False).mean()
        )
        results.append(_between("raw: доля строк без customer_id", round(customer_share, 4), 0.20, 0.30))
        results.append(_between("raw: доля отмен", round(cancel_share, 4), 0.015, 0.030))

    results.append(_between("cleaned.invoices rows", len(cleaned), 380_000, 430_000))
    if not cleaned.empty:
        dups = int(cleaned.duplicated(subset=["row_hash"]).sum())
        results.append(_equals("cleaned: дубликаты по row_hash", dups, 0))
        results.append(
            CheckResult(
                "cleaned: только валидные StockCode",
                int((~cleaned["stock_code"].astype(str).str.match(r"^[0-9]{5}[A-Za-z]?$")).sum()),
                "== 0",
                bool(cleaned["stock_code"].astype(str).str.match(r"^[0-9]{5}[A-Za-z]?$").all()),
            )
        )

    snapshot = read_table("features", "customer_snapshot")
    if snapshot.empty:
        results.append(CheckResult("features.customer_snapshot", "нет данных", "> 3000 клиентов", False))
        return results
    results.append(_at_least("features: клиентов в снапшоте", len(snapshot), 3_000))
    nulls = int(snapshot[["recency_days", "n_invoices_90d"]].isna().sum().sum())
    results.append(_equals("features: пропуски в recency_days/n_invoices_90d", nulls, 0))

    labels = read_table("features", "customer_labels")
    if labels.empty:
        results.append(CheckResult("features.customer_labels", "нет данных", "не пусто", False))
        return results
    churn = labels.groupby(labels["observation_date"].astype(str))["is_churned"].mean()
    for obs, rate in churn.items():
        results.append(_between(f"доля оттока на {obs}", round(float(rate), 4), 0.30, 0.65))
    horizon = int(settings.label_horizon_days)
    labels["obs_dt"] = pd.to_datetime(labels["observation_date"].astype(str))
    labels["end_dt"] = pd.to_datetime(labels["label_window_end"].astype(str))
    wrong = int(((labels["end_dt"] - labels["obs_dt"]).dt.days != horizon).sum())
    results.append(_equals(f"labels: окно метки = {horizon} дней", wrong, 0))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Проверки качества данных")
    parser.add_argument("--json", action="store_true", help="сохранить отчёт в reports/dq_report.json")
    args = parser.parse_args(argv)

    results = run_checks()
    for result in results:
        print(result)
    failed = [r for r in results if not r.passed]
    payload = {
        "checked_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "total": len(results),
        "failed": len(failed),
        "checks": [asdict(r) for r in results],
        "observation_dates": [
            settings.observation_date_train.isoformat(),
            settings.observation_date_test.isoformat(),
        ],
        "labels_horizon_days": int(settings.label_horizon_days),
        "today": date.today().isoformat(),
    }
    report_path = settings.reports_path / "dq_report.json"
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info(
        "data quality done",
        extra={"extra_fields": {"total": len(results), "failed": len(failed), "report": str(report_path)}},
    )
    if args.json:
        print(f"отчёт: {report_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
