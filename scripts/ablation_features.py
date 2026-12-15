"E6: ablation по группам признаков — проверка гипотезы H1."
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score
from src.logging_conf import configure_logging
from src.models import datasets, evaluate, train
from src.models.datasets import Dataset

STATIC_DOC = (
    "tenure_days",
    "n_invoices_total",
    "revenue_total",
    "max_invoice_amount",
    "avg_order_value_90d",
    "avg_line_amount_90d",
    "avg_basket_lines_90d",
    "avg_days_between_orders",
    "is_new_customer",
    "is_wholesale",
    "is_uk",
    "country",
)

STATIC_STRICT = (
    "tenure_days",
    "n_invoices_total",
    "revenue_total",
    "max_invoice_amount",
    "is_new_customer",
    "is_wholesale",
    "is_uk",
    "country",
)

RECENCY_ONLY = ("recency_days",)
STRICT_RECENCY = STATIC_STRICT + RECENCY_ONLY

FEATURE_SETS: dict[str, tuple[str, ...]] = {
    "full": (),
    "static_doc": STATIC_DOC,
    "static_strict": STATIC_STRICT,
    "recency": RECENCY_ONLY,
    "strict_recency": STRICT_RECENCY,
}

BASELINE_SET = "full"
DEFAULT_SLICES = ("2011-08-30", "2011-09-01")
H1_DELTA = 0.10


def restrict(dataset: Dataset, keep: Sequence[str]) -> Dataset:
    "Оставляет в датасете только признаки из `keep` (порядок — как в датасете)."
    if not keep:
        return dataset
    allowed = set(keep)
    columns = [column for column in dataset.features if column in allowed]
    if not columns:
        raise ValueError(f"ни один признак из {tuple(keep)} не найден в датасете")
    return Dataset(
        X=dataset.X[columns].copy(),
        y=dataset.y,
        ids=dataset.ids,
        observation_date=dataset.observation_date,
        features=columns,
    )


def bootstrap_delta(
    y_true: pd.Series,
    proba_baseline: np.ndarray,
    proba_other: np.ndarray,
    n_boot: int = 1000,
    seed: int = train.SEED,
) -> tuple[float, float, float]:
    "Парный bootstrap разницы PR-AUC `baseline − other`."
    y = np.asarray(y_true).astype(int)
    base = np.asarray(proba_baseline, dtype=float)
    other = np.asarray(proba_other, dtype=float)
    rng = np.random.default_rng(seed)
    deltas = np.zeros(n_boot, dtype=float)
    for index in range(n_boot):
        sample = rng.integers(0, len(y), len(y))
        target = y[sample]
        if target.min() == target.max():
            continue
        deltas[index] = average_precision_score(target, base[sample]) - average_precision_score(
            target, other[sample]
        )
    low, high = np.percentile(deltas, [2.5, 97.5])
    return round(float(deltas.mean()), 4), round(float(low), 4), round(float(high), 4)


def h1_verdict(mean: float, low: float, high: float, threshold: float = H1_DELTA) -> str:
    """Текст вывода по критерию H1: прирост ≥ threshold и ДИ не содержит 0."""
    confirmed = mean >= threshold and (low > 0 or high < 0)
    status = "H1 подтверждена" if confirmed else "H1 опровергнута"
    return (
        f"{status}: ΔPR-AUC {mean:+.4f}, 95 % ДИ [{low:+.4f}; {high:+.4f}], "
        f"критерий Δ ≥ {threshold:.2f} и ДИ без нуля"
    )


def _fit_predict(fit_ds: Dataset, val_ds: Dataset) -> np.ndarray:
    pipeline = train.build_candidates(list(fit_ds.features))["logreg"]
    pipeline.fit(fit_ds.X, fit_ds.y)
    return pipeline.predict_proba(val_ds.X)[:, 1]


def run_slice(
    frame: pd.DataFrame,
    test_date: str,
    names: Sequence[str] = tuple(FEATURE_SETS),
    n_boot: int = 1000,
    seed: int = train.SEED,
    threshold: float = 0.5,
) -> dict:
    """Полный цикл E6 на одном тестовом срезе: метрики по наборам + bootstrap-ДИ."""
    fit_raw, val_raw = datasets.split_by_observation_date(frame, test_date=test_date)
    probas: dict[str, np.ndarray] = {}
    rows: dict[str, dict] = {}
    for name in names:
        if name not in FEATURE_SETS:
            raise KeyError(f"неизвестный набор признаков: {name}")
        fit_ds = restrict(fit_raw, FEATURE_SETS[name])
        val_ds = restrict(val_raw, FEATURE_SETS[name])
        fit_ds, val_ds = datasets.winsorize(fit_ds, val_ds)  # type: ignore[misc]
        proba = _fit_predict(fit_ds, val_ds)
        metrics = evaluate.compute_metrics(val_ds.y, proba, threshold)
        probas[name] = proba
        rows[name] = {
            "n_features": len(fit_ds.features),
            "pr_auc": metrics["pr_auc"],
            "roc_auc": metrics["roc_auc"],
            "brier": metrics["brier"],
            "lift10": evaluate.lift_at_fraction(val_ds.y, proba, 0.10),
        }
    deltas: dict[str, dict] = {}
    if BASELINE_SET in probas:
        baseline_pr_auc = rows[BASELINE_SET]["pr_auc"]
        for name, proba in probas.items():
            if name == BASELINE_SET:
                continue
            mean, low, high = bootstrap_delta(
                val_raw.y, probas[BASELINE_SET], proba, n_boot=n_boot, seed=seed
            )
            deltas[name] = {
                "delta_point": round(baseline_pr_auc - rows[name]["pr_auc"], 4),
                "delta_bootstrap_mean": mean,
                "ci_low": low,
                "ci_high": high,
                "ci_contains_zero": bool(low <= 0 <= high),
            }
    return {
        "slice": test_date,
        "fit_rows": len(fit_raw),
        "val_rows": len(val_raw),
        "base_rate": round(val_raw.positive_rate, 4),
        "sets": rows,
        "delta_vs_full": deltas,
    }


def to_table(result: dict) -> pd.DataFrame:
    """Плоская таблица для печати: набор, фич, метрики, Δ к `full` и ДИ."""
    rows = []
    deltas = result.get("delta_vs_full", {})
    for name, metrics in result["sets"].items():
        delta = deltas.get(name, {})
        interval = (
            f"[{delta['ci_low']:+.4f}; {delta['ci_high']:+.4f}]" if delta else "—"
        )
        rows.append(
            {
                "набор": name,
                "фич": metrics["n_features"],
                "PR-AUC": metrics["pr_auc"],
                "ROC-AUC": metrics["roc_auc"],
                "Brier": metrics["brier"],
                "Lift@10%": metrics["lift10"],
                "Δ PR-AUC": delta.get("delta_point", "—"),
                "95% ДИ": interval,
            }
        )
    return pd.DataFrame(rows)

def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="E6: ablation по группам признаков (проверка H1)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--slice",
        dest="slices",
        action="append",
        default=None,
        metavar="YYYY-MM-DD",
        help="тестовый срез; можно повторять (по умолчанию 2011-08-30 и 2011-09-01)",
    )
    parser.add_argument(
        "--sets",
        nargs="+",
        choices=sorted(FEATURE_SETS),
        default=list(FEATURE_SETS),
        help="наборы признаков (по умолчанию все пять)",
    )
    parser.add_argument("--boot", type=int, default=1000, help="ресэмплов bootstrap (1000)")
    parser.add_argument("--seed", type=int, default=train.SEED, help="сид модели и bootstrap (42)")
    parser.add_argument(
        "--out",
        default="reports/ablation_e6.json",
        help="куда писать JSON (по умолчанию reports/ablation_e6.json)",
    )
    args = parser.parse_args(argv)

    configure_logging("WARNING")

    if BASELINE_SET not in args.sets:
        print(f"[!] в --sets нет {BASELINE_SET}: сравнение и ДИ считаться не будут", file=sys.stderr)

    try:
        frame = datasets.load_training_set()
    except Exception as exc:  # noqa: BLE001 
        print(f"[!] не удалось прочитать витрину features.ml_training_set: {exc}", file=sys.stderr)
        print("    Проверьте .env (DATABASE_URL) и шаги ETL: clean → features → enriched.", file=sys.stderr)
        return 2

    results = []
    for slice_date in args.slices or list(DEFAULT_SLICES):
        try:
            result = run_slice(
                frame, slice_date, names=args.sets, n_boot=args.boot, seed=args.seed
            )
        except (RuntimeError, KeyError, ValueError) as exc:
            print(f"[!] срез {slice_date}: {exc}", file=sys.stderr)
            return 2
        results.append(result)

        print(f"\n=== E6 ablation, тестовый срез {result['slice']} ===")
        print(
            f"fit: {result['fit_rows']} строк · срез: {result['val_rows']} строк · "
            f"доля оттока {result['base_rate']:.4f} · bootstrap {args.boot} · seed {args.seed}"
        )
        print(to_table(result).to_string(index=False))
        delta = result["delta_vs_full"].get("static_strict") or result["delta_vs_full"].get(
            "static_doc"
        )
        if delta:
            print(h1_verdict(delta["delta_point"], delta["ci_low"], delta["ci_high"]))
            print(
                f"Δ PR-AUC считается как PR-AUC(full) − PR-AUC(набор); среднее bootstrap "
                f"{delta['delta_bootstrap_mean']:+.4f} отличается на сотые доли."
            )

    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "experiment": "E6 ablation (H1)",
        "criterion": {"delta_min": H1_DELTA, "ci_excludes_zero": True},
        "boot": args.boot,
        "seed": args.seed,
        "sets": {
            name: list(columns) for name, columns in FEATURE_SETS.items() if name in args.sets
        },
        "slices": results,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nJSON: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


