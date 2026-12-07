"""Демонстрация работоспособности сервиса: health -> model -> predict -> batch -> SLA.

Запуск (сервис уже поднят):
    python -m scripts.demo
    python -m scripts.demo --repeat 200 --customers 13085 14646 15311
    python -m scripts.demo --open          # то же + открыть HTML-отчёт в браузере

Скрипт сам выбирает «рискованных» и «спокойных» клиентов из материализованного
кэша, поэтому работает без ручной подготовки данных. Итог пишется дважды:
reports/demo_report.json (машинный формат) и reports/demo_report.html
(читаемый отчёт с диаграммами, см. scripts/render_report.py).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import httpx
from src.config import settings

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _cached_customers(limit: int = 6) -> list[int]:
    """Берёт крайние по recency клиентов из кэша: высокий и низкий риск."""
    path = settings.cache_path
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    customers = payload.get("customers", {})
    scored = sorted(
        ((int(cid), float(float(data.get("recency_days") or 0))) for cid, data in customers.items()),
        key=lambda item: item[1],
    )
    if not scored:
        return []
    half = max(limit // 2, 1)
    risky = [cid for cid, _ in scored[-half:]]
    calm = [cid for cid, _ in scored[:half]]
    return risky + calm


def _print_table(rows: list[dict]) -> None:
    header = f"{'customer_id':>12} {'probability':>12} {'segment':>9} {'source':>7}  главный фактор"
    print(header)
    print("-" * len(header))
    for row in rows:
        top = row.get("top_features") or []
        factor = f"{top[0]['label']} ({top[0]['impact']:+.2f})" if top else "-"
        print(
            f"{row['customer_id']:>12} {row['churn_probability']:>12.4f} "
            f"{row['segment']:>9} {row['feature_source']:>7}  {factor}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Демо сервиса Retail Churn Radar")
    parser.add_argument("--base-url", default=f"http://127.0.0.1:{settings.api_port}")
    parser.add_argument("--customers", type=int, nargs="*", default=None)
    parser.add_argument("--repeat", type=int, default=100, help="запросов для замера p95")
    parser.add_argument(
        "--report",
        type=Path,
        default=settings.reports_path / "demo_report.json",
        help="куда сохранить отчёт демонстрации",
    )
    parser.add_argument("--no-html", action="store_true",
                        help="не собирать HTML-версию отчёта")
    parser.add_argument("--open", dest="open_report", action="store_true",
                        help="открыть HTML-отчёт в браузере после сборки")
    args = parser.parse_args(argv)
    report: dict[str, object] = {"base_url": args.base_url}

    with httpx.Client(base_url=args.base_url, timeout=15.0) as client:
        health = client.get("/health")
        health.raise_for_status()
        report["health"] = health.json()
        print("=== /health ===")
        print(json.dumps(report["health"], ensure_ascii=False, indent=2))

        model = client.get("/model")
        model.raise_for_status()
        info = model.json()
        report["model"] = info
        metrics = info.get("metrics", {})
        print("\n=== /model ===")
        print(
            f"версия {info['model_version']} · алгоритм {info['algorithm']} · "
            f"порог {info['decision_threshold']:.4f} · признаков {info['n_features']}"
        )
        print(
            "метрики out-of-time: "
            f"PR-AUC {metrics.get('pr_auc')} · ROC-AUC {metrics.get('roc_auc')} · "
            f"precision {metrics.get('precision')} · recall {metrics.get('recall')} · "
            f"lift@10% {metrics.get('lift_at_10')}"
        )

        # история версий: в отчёте показываем все обученные алгоритмы, а не только активный
        versions = client.get("/model/versions")
        if versions.status_code == 200:
            rows = versions.json()
            if isinstance(rows, list) and rows:
                report["registry"] = {"versions": rows}
                algorithms = sorted(
                    {str(row.get("algorithm")) for row in rows if row.get("algorithm")}
                )
                print(
                    f"\n=== /model/versions ===\n{len(rows)} версий, "
                    f"алгоритмы: {', '.join(algorithms)}"
                )

        customers = args.customers or _cached_customers(6)
        if not customers:
            print("\n[!] Нет клиентов для демонстрации: материализуйте кэш", file=sys.stderr)
            return 2

        print("\n=== POST /predict ===")
        predictions = []
        latencies = []
        for customer_id in customers:
            started = time.perf_counter()
            response = client.post("/predict", json={"customer_id": customer_id, "explain": True})
            latencies.append((time.perf_counter() - started) * 1000)
            if response.status_code != 200:
                print(f"[!] {customer_id}: {response.status_code} {response.text[:120]}")
                continue
            predictions.append(response.json())
        _print_table(predictions)
        report["predictions"] = predictions

        print("\n=== POST /predict/batch ===")
        batch_ids = customers * 3
        started = time.perf_counter()
        batch = client.post("/predict/batch", json={"customer_ids": batch_ids, "explain": False})
        batch_elapsed = (time.perf_counter() - started) * 1000
        batch.raise_for_status()
        body = batch.json()
        print(
            f"запрошено {body['n_requested']} · оценено {body['n_scored']} · "
            f"нет в кэше {body['n_missing']} · {batch_elapsed:.1f} ms "
            f"({batch_elapsed / max(body['n_requested'], 1):.2f} ms/клиент)"
        )
        report["batch"] = {key: value for key, value in body.items() if key != "predictions"}
        report["batch"]["wall_ms"] = round(batch_elapsed, 2)

        print(f"\n=== SLA: {args.repeat} последовательных запросов ===")
        for _ in range(args.repeat):
            started = time.perf_counter()
            client.post("/predict", json={"customer_id": customers[0], "explain": False})
            latencies.append((time.perf_counter() - started) * 1000)
        latencies.sort()
        sla = {
            "n": len(latencies),
            "p50_ms": round(statistics.median(latencies), 2),
            "p95_ms": round(latencies[min(int(len(latencies) * 0.95), len(latencies) - 1)], 2),
            "max_ms": round(latencies[-1], 2),
        }
        report["latency"] = sla
        print(
            f"p50 {sla['p50_ms']} ms · p95 {sla['p95_ms']} ms · max {sla['max_ms']} ms "
            f"(цель p95 < 100 ms: {'OK' if sla['p95_ms'] < 100 else 'ПРЕВЫШЕНИЕ'})"
        )

        recent = client.get("/predictions/recent", params={"limit": 3})
        if recent.status_code == 200:
            print("\n=== /predictions/recent (журнал ml.predictions) ===")
            print(json.dumps(recent.json(), ensure_ascii=False, indent=2))

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nотчёт демонстрации: {args.report}")

    if not args.no_html:
        try:
            from scripts import render_report

            html_path = render_report.render(args.report, open_browser=args.open_report)
            print(f"HTML-версия отчёта: {html_path}")
        except Exception as error:  # HTML не должен ронять саму демонстрацию
            print(f"[!] HTML-отчёт не собран: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

