"Синхронизация реестра моделей с артефактами `models/*.joblib`."
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any

import joblib
from src.config import settings
from src.logging_conf import configure_logging
from src.models import registry


def _read_artifact(path: Path) -> dict[str, Any] | None:
    try:
        payload = joblib.load(path)
    except Exception as exc:  # noqa: BLE001 
        print(f"SKIP {path.name}: не удалось прочитать ({repr(exc)[:120]})")
        return None
    if not isinstance(payload, dict) or "model" not in payload:
        print(f"SKIP {path.name}: в файле нет пайплайна модели")
        return None
    return payload


def _single_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value if item]
    else:
        items = [part for part in str(value).replace(";", ",").split(",") if part.strip()]
    parsed: list[str] = []
    for item in items:
        try:
            parsed.append(date.fromisoformat(item.strip()[:10]).isoformat())
        except ValueError:
            continue
    return min(parsed) if parsed else None


def _record(payload: dict[str, Any], fallback_version: str) -> dict[str, Any]:
    model = payload.get("model")
    return {
        "version": str(payload.get("version") or fallback_version),
        "algorithm": str(payload.get("algorithm") or type(model).__name__),
        "metrics": dict(payload.get("metrics") or {}),
        "hyperparams": dict(payload.get("hyperparams") or payload.get("params") or {}),
        "threshold": float(payload.get("threshold", settings.score_threshold)),
        "feature_list": [str(name) for name in payload.get("features", [])],
        "observation_date_train": _single_date(payload.get("observation_date_train")),
        "observation_date_test": _single_date(payload.get("observation_date_test")),
        "trained_at": payload.get("trained_at"),
    }


def register_all(directory: Path, dry_run: bool = False) -> list[dict[str, Any]]:
    """Регистрирует все артефакты каталога; возвращает список записей."""
    files = sorted(directory.glob("*.joblib"), key=lambda item: item.stat().st_mtime)
    if not files:
        raise FileNotFoundError(f"В {directory} нет артефактов *.joblib — сначала обучите модель")

    registered: list[dict[str, Any]] = []
    for path in files:
        payload = _read_artifact(path)
        if payload is None:
            continue
        record = _record(payload, path.stem)
        record["artifact_path"] = str(path)
        registered.append(record)
        if dry_run:
            print(
                f"DRY  {record['version']}: {record['algorithm']}, "
                f"порог {record['threshold']:.4f}, метрик {len(record['metrics'])}"
            )
            continue
        registry.register(
            version=record["version"],
            algorithm=record["algorithm"],
            metrics=record["metrics"],
            hyperparams=record["hyperparams"],
            threshold=record["threshold"],
            artifact=record["artifact_path"],
            feature_list=record["feature_list"],
            observation_date_train=record["observation_date_train"],
            observation_date_test=record["observation_date_test"],
            trained_at=record["trained_at"],
        )
        print(f"OK   {record['version']}: {record['algorithm']}, порог {record['threshold']:.4f}")
    return registered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Синхронизация реестра моделей с артефактами")
    parser.add_argument(
        "--models-dir", default=str(settings.model_dir), help="каталог с артефактами *.joblib"
    )
    parser.add_argument(
        "--activate",
        default="latest",
        help="какую версию сделать активной: 'latest' (по mtime), имя версии или 'none'",
    )
    parser.add_argument("--dry-run", action="store_true", help="ничего не писать в БД")
    args = parser.parse_args(argv)

    configure_logging(settings.api_log_level)
    directory = settings.path(args.models_dir)
    records = register_all(directory, dry_run=args.dry_run)

    target = args.activate
    if target == "latest" and records:
        target = records[-1]["version"]
    if target and target != "none" and not args.dry_run:
        registry.activate(target)

    summary = {
        "models_dir": str(directory),
        "registered": [record["version"] for record in records],
        "active": None if target == "none" else target,
        "dry_run": args.dry_run,
        "database": settings.db_url.split("://")[0],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
