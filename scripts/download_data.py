"""Скачивание датасета Online Retail (UCI) и подготовка `data/raw/data.csv`.

Кросс-платформенная замена `scripts/download_data.ps1`: тот же результат,
но работает и в Linux/CI. Датасет — public domain (CC0), файл ~5 МБ.

Запуск:
    python -m scripts.download_data            # скачать и конвертировать
    python -m scripts.download_data --force    # перекачать архив
    python -m scripts.download_data --keep-xlsx
"""
from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

import pandas as pd
import requests
from src.config import settings

UCI_URL = "https://archive.ics.uci.edu/static/public/352/online+retail.zip"
EXPECTED_ROWS = 541_909


def download(url: str, destination: Path, force: bool = False) -> Path:
    """Качает архив во временный файл и переименовывает (атомарно)."""
    if destination.exists() and not force:
        print(f"[skip] архив уже есть: {destination}")
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    print(f"[get ] {url}")
    with requests.get(url, stream=True, timeout=120) as response:
        response.raise_for_status()
        tmp = destination.with_suffix(destination.suffix + ".part")
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        with tmp.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=1 << 20):
                handle.write(chunk)
                done += len(chunk)
                if total:
                    print(f"\r       {done / 1e6:5.1f} / {total / 1e6:5.1f} МБ", end="")
        print()
    tmp.replace(destination)
    return destination


def extract(zip_path: Path, out_dir: Path) -> Path:
    """Распаковывает xlsx из архива, возвращает путь к нему."""
    with zipfile.ZipFile(zip_path) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith((".xlsx", ".csv"))]
        if not names:
            raise RuntimeError(f"В архиве нет xlsx/csv: {archive.namelist()}")
        member = names[0]
        target = out_dir / Path(member).name
        if not target.exists():
            with archive.open(member) as source, target.open("wb") as handle:
                handle.write(source.read())
    return target


def to_csv(source: Path, csv_path: Path) -> int:
    """Конвертирует xlsx в CSV в кодировке ISO-8859-1 (как в data/README.md)."""
    if source.suffix.lower() == ".csv":
        if source.resolve() != csv_path.resolve():
            source.replace(csv_path)
    else:
        frame = pd.read_excel(source, engine="openpyxl")
        try:
            frame.to_csv(csv_path, index=False, encoding="ISO-8859-1")
        except UnicodeEncodeError:
            print("[warn] ISO-8859-1 не подошёл, пишем UTF-8")
            frame.to_csv(csv_path, index=False, encoding="utf-8")
    rows = sum(1 for _ in csv_path.open(encoding="ISO-8859-1", errors="replace")) - 1
    size_mb = csv_path.stat().st_size / 1e6
    print(f"[ok  ] {csv_path} — {rows} строк, {size_mb:.1f} МБ")
    return rows



def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Скачивание Online Retail (UCI)")
    parser.add_argument("--url", default=UCI_URL)
    parser.add_argument("--force", action="store_true", help="перекачать архив")
    parser.add_argument("--keep-xlsx", action="store_true", help="оставить исходный xlsx")
    args = parser.parse_args(argv)

    raw_dir = settings.path("data/raw")
    raw_dir.mkdir(parents=True, exist_ok=True)
    archive = download(args.url, raw_dir / "online_retail.zip", force=args.force)
    xlsx = extract(archive, raw_dir)
    rows = to_csv(xlsx, settings.path(settings.raw_csv))
    if not args.keep_xlsx:
        xlsx.unlink(missing_ok=True)

    if rows != EXPECTED_ROWS:
        print(f"[warn] ожидалось {EXPECTED_ROWS} строк, получено {rows}")
        return 0
    print("[ok  ] датасет соответствует ожиданиям (541 909 строк)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
