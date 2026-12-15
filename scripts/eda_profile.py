"Профиль данных для EDA: описательная статистика в терминал, без артефактов."
from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd
from src.logging_conf import configure_logging

LABEL_CANDIDATES = ("is_churned", "target")


def _read_layer(schema: str, name: str) -> pd.DataFrame:
    from src.db import read_table

    return read_table(schema, name)


def _load_raw() -> pd.DataFrame:
    from src.data.load_raw import read_source

    return read_source()


def _load_cleaned() -> pd.DataFrame:
    return _read_layer("cleaned", "invoices")


def _load_snapshot() -> pd.DataFrame:
    return _read_layer("features", "customer_snapshot")


def _load_training() -> pd.DataFrame:
    return _read_layer("features", "ml_training_set")


@dataclass(frozen=True)
class Source:
    """Описание источника данных для CLI."""

    name: str
    title: str
    loader: Callable[[], pd.DataFrame]


SOURCES: dict[str, Source] = {
    "raw": Source("raw", "data/raw/data.csv (сырые строки UCI Online Retail)", _load_raw),
    "cleaned": Source("cleaned", "cleaned.invoices (после фильтров ETL)", _load_cleaned),
    "snapshot": Source(
        "snapshot", "features.customer_snapshot (point-in-time признаки)", _load_snapshot
    ),
    "training": Source("training", "features.ml_training_set (признаки + метка)", _load_training),
}


def _numeric_frame(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.select_dtypes(include=["number", "bool"])


def numeric_profile(frame: pd.DataFrame) -> pd.DataFrame:
    """Числовые колонки: объём, пропуски, среднее, квантили, асимметрия."""
    numeric = _numeric_frame(frame)
    profile = pd.DataFrame(index=numeric.columns)
    if numeric.empty:
        return profile
    profile["dtype"] = numeric.dtypes.astype(str)
    values = numeric.astype("float64")
    profile["count"] = numeric.count()
    profile["missing_%"] = (numeric.isna().mean() * 100).round(2)
    profile["mean"] = values.mean()
    profile["std"] = values.std()
    profile["min"] = values.min()
    profile["p25"] = values.quantile(0.25)
    profile["p50"] = values.quantile(0.50)
    profile["p75"] = values.quantile(0.75)
    profile["p99"] = values.quantile(0.99)
    profile["max"] = values.max()
    profile["skew"] = values.skew()
    return profile


def categorical_profile(frame: pd.DataFrame, top: int = 10) -> pd.DataFrame:
    "Строковые колонки: уникальные значения, пропуски, топ-N частот."
    columns = [
        name
        for name in frame.columns
        if not (
            pd.api.types.is_numeric_dtype(frame[name])
            or pd.api.types.is_bool_dtype(frame[name])
            or pd.api.types.is_datetime64_any_dtype(frame[name])
        )
    ]
    rows: list[dict[str, Any]] = []
    for name in columns:
        series = frame[name]
        counts = series.value_counts(dropna=True)
        top_values = "; ".join(f"{key}={value}" for key, value in counts.head(top).items())
        rows.append(
            {
                "column": name,
                "unique": int(series.nunique(dropna=True)),
                "missing_%": round(float(series.isna().mean()) * 100, 2),
                "top_values": top_values,
            }
        )
    if not rows:
        return pd.DataFrame(columns=["unique", "missing_%", "top_values"])
    return pd.DataFrame(rows).set_index("column")


def datetime_profile(frame: pd.DataFrame) -> pd.DataFrame:
    """Колонки дат: диапазон и число уникальных значений (основа сезонности)."""
    columns = [name for name in frame.columns if pd.api.types.is_datetime64_any_dtype(frame[name])]
    rows: list[dict[str, Any]] = []
    for name in columns:
        series = frame[name].dropna()
        if series.empty:
            continue
        rows.append(
            {
                "column": name,
                "min": series.min(),
                "max": series.max(),
                "unique": int(series.nunique()),
            }
        )
    if not rows:
        return pd.DataFrame(columns=["min", "max", "unique"])
    return pd.DataFrame(rows).set_index("column")


def missing_profile(frame: pd.DataFrame, top: int = 10) -> pd.DataFrame:
    """Колонки с пропусками: доля и абсолютное число, по убыванию доли."""
    missing = frame.isna().sum()
    share = (missing / max(len(frame), 1) * 100).round(2)
    table = pd.DataFrame({"missing_%": share, "missing_rows": missing.astype(int)})
    table = table[table["missing_rows"] > 0].sort_values("missing_%", ascending=False)
    return table.head(top)


def label_column(frame: pd.DataFrame) -> str | None:
    """Имя колонки метки: `is_churned` приоритетнее дубля `target`."""
    for name in LABEL_CANDIDATES:
        if name in frame.columns:
            return name
    return None


def label_balance(frame: pd.DataFrame, label: str) -> pd.DataFrame:
    """Баланс классов: по всей выборке и по каждому срезу `observation_date`."""
    rows: list[dict[str, Any]] = [
        {
            "slice": "все строки",
            "customers": int(frame[label].notna().sum()),
            "churn_rate": float(frame[label].mean()),
        }
    ]
    if "observation_date" in frame.columns:
        grouped = (
            frame.groupby("observation_date")[label]
            .agg(customers="count", churn_rate="mean")
            .reset_index()
            .rename(columns={"observation_date": "slice"})
        )
        rows.extend(grouped.to_dict("records"))
    return pd.DataFrame(rows).set_index("slice")


def target_correlations(frame: pd.DataFrame, top: int = 10) -> pd.Series:
    """Корреляция Пирсона числовых признаков с меткой, топ по модулю r."""
    label = label_column(frame)
    numeric = _numeric_frame(frame)
    if label is None or label not in numeric.columns:
        return pd.Series(dtype=float)
    corr = numeric.astype("float64").corr(numeric_only=True)[label].dropna()
    corr = corr.drop(labels=[name for name in LABEL_CANDIDATES if name in corr.index])
    return corr.reindex(corr.abs().sort_values(ascending=False).index).head(top)


def _number(value: float) -> str:
    return f"{value:.4g}"


def _spaced(number: int) -> str:
    return f"{number:,}".replace(",", " ")


def _print_table(title: str, table: pd.DataFrame) -> None:
    print(f"\n--- {title} ---")
    if table.empty:
        print("нет данных")
        return
    with pd.option_context("display.width", 200, "display.max_columns", 40):
        print(table.to_string(float_format=_number))


def _iso_date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"ожидается YYYY-MM-DD, получено {value!r}") from exc


def _positive(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"ожидается целое число, получено {value!r}") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("значение должно быть >= 1")
    return parsed


def _filter_date(frame: pd.DataFrame, cutoff: str) -> tuple[pd.DataFrame, list[str]]:
    stamps = pd.to_datetime(frame["observation_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    available = sorted({value for value in stamps.dropna().unique()})
    return frame[stamps == cutoff], available


def main(argv: list[str] | None = None) -> int:
    """Точка входа CLI: аргументы, чтение источника, печать секций профиля."""
    parser = argparse.ArgumentParser(
        description="Описательная статистика для EDA: только чтение, без артефактов",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--source",
        choices=sorted(SOURCES),
        default="training",
        help="источник данных (по умолчанию training — витрина ML с меткой)",
    )
    parser.add_argument(
        "--top",
        type=_positive,
        default=10,
        help="сколько категорий и корреляций показывать (по умолчанию 10)",
    )
    parser.add_argument(
        "--date", type=_iso_date, default=None, help="фильтр по observation_date, например 2011-09-01"
    )
    parser.add_argument("--list", action="store_true", help="показать доступные источники и выйти")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if args.list:
        print("Источники (--source):")
        for name, source in SOURCES.items():
            print(f"  {name:9s} {source.title}")
        return 0

    configure_logging("WARNING")
    source = SOURCES[args.source]
    started = time.perf_counter()
    try:
        frame = source.loader()
    except Exception as exc:  # noqa: BLE001 
        print(f"[!] не удалось прочитать {source.title}: {exc}", file=sys.stderr)
        print(
            "    Проверьте .env (DATABASE_URL) и шаги ETL: clean → features → enriched.",
            file=sys.stderr,
        )
        return 2
    elapsed = time.perf_counter() - started

    if args.date:
        if "observation_date" not in frame.columns:
            print(f"[!] в источнике {args.source} нет колонки observation_date", file=sys.stderr)
            return 2
        frame, available = _filter_date(frame, args.date)
        if frame.empty:
            print(
                f"[!] на {args.date} строк нет; доступны: {', '.join(available[:10])}",
                file=sys.stderr,
            )
            return 2

    print(f"=== EDA-профиль: {source.title} ===")
    print(f"строк {_spaced(len(frame))} · колонок {frame.shape[1]} · чтение {elapsed:.1f} с")

    numeric = numeric_profile(frame)
    _print_table(f"Числовые признаки ({len(numeric)})", numeric)

    categorical = categorical_profile(frame, top=args.top)
    _print_table(
        f"Категориальные и строковые ({len(categorical)}, топ-{args.top} значений)", categorical
    )

    datetimes = datetime_profile(frame)
    if not datetimes.empty:
        _print_table(f"Даты и время ({len(datetimes)})", datetimes)

    _print_table(f"Пропуски (топ-{args.top})", missing_profile(frame, top=args.top))

    label = label_column(frame)
    if label is None:
        print(f"\n--- Метка ---\nв источнике {args.source} нет is_churned/target: это не витрина ML")
    else:
        balance = label_balance(frame, label)
        balance["churn_rate"] = (balance["churn_rate"] * 100).round(1).astype(str) + " %"
        _print_table(f"Метка {label}: баланс классов", balance)
        corr = target_correlations(frame, top=args.top)
        if not corr.empty:
            _print_table(f"Корреляция с {label} (топ-{args.top} по |r|)", corr.to_frame(name="r"))

    print("\nГотово: данные только прочитаны, файлы не создавались.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
