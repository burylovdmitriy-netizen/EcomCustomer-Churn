"""Замер задержки /predict изнутри docker-сети (без проброса портов на хост).

Клиент и API работают в одной сети compose, поэтому в замер не попадают накладные
расходы Docker Desktop и Windows (проброс портов, локальный HTTP-стек):

    docker compose -f docker-compose.yml -f deployment/docker-compose.app.yml \\
        run --rm --no-deps api python -m scripts.latency_probe --repeat 300

Клиенты берутся из online-хранилища (Redis) — те же, что обслуживает API.
"""
from __future__ import annotations

import argparse
import json
import logging
import statistics
import sys
import time
from pathlib import Path

import httpx
from src.config import settings

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

SLA_TARGET_MS = 100.0


def _percentile(sorted_values: list[float], q: float) -> float:
    """Nearest-rank перцентиль (та же схема, что в scripts/demo.py, чтобы цифры были сравнимы)."""
    index = min(int(len(sorted_values) * q), len(sorted_values) - 1)
    return sorted_values[index]


def _redis_customers(limit: int) -> list[int]:
    """Известные API клиенты: ключи online-хранилища (Redis)."""
    from src.feature_store.online import redis_client

    client = redis_client()
    if client is None:
        return []
    ids: list[int] = []
    for key in client.scan_iter(match=f"{settings.redis_key_prefix}*", count=1000):
        suffix = str(key).rsplit(":", 1)[-1]
        if suffix.isdigit():
            ids.append(int(suffix))
        if len(ids) >= limit:
            break
    return sorted(ids)


def _measure(
    client: httpx.Client, customer_ids: list[int], repeat: int, explain: bool
) -> dict[str, int | float]:
    latencies: list[float] = []
    errors = 0
    for index in range(repeat):
        customer_id = customer_ids[index % len(customer_ids)]
        started = time.perf_counter()
        response = client.post("/predict", json={"customer_id": customer_id, "explain": explain})
        latencies.append((time.perf_counter() - started) * 1000)
        if response.status_code != 200:
            errors += 1
    latencies.sort()
    return {
        "n": len(latencies),
        "errors": errors,
        "p50_ms": round(statistics.median(latencies), 2),
        "p95_ms": round(_percentile(latencies, 0.95), 2),
        "p99_ms": round(_percentile(latencies, 0.99), 2),
        "max_ms": round(latencies[-1], 2),
        "mean_ms": round(statistics.fmean(latencies), 2),
    }


def main(argv: list[str] | None = None) -> int:
    # httpx/httpcore пишут по строке на каждый запрос — в замере они только шумят
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(description="Замер задержки /predict изнутри docker-сети")
    parser.add_argument("--base-url", default="http://api:8000")
    parser.add_argument("--repeat", type=int, default=300, help="сколько запросов измерить")
    parser.add_argument("--warmup", type=int, default=5, help="прогрев соединения (не учитывается)")
    parser.add_argument("--customers", type=int, nargs="*", default=None)
    parser.add_argument("--explain", action="store_true", help="запрашивать объяснения (дороже)")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    customers = args.customers or _redis_customers(50)
    if not customers:
        print("[!] Нет клиентов в online-хранилище: передайте --customers", file=sys.stderr)
        return 2

    with httpx.Client(base_url=args.base_url, timeout=15.0) as client:
        health = client.get("/health")
        health.raise_for_status()
        info = health.json()
        print(
            f"API {args.base_url}: status={info['status']} model={info['model_version']} "
            f"store={info['feature_store']}"
        )

        for index in range(args.warmup):
            client.post(
                "/predict",
                json={"customer_id": customers[index % len(customers)], "explain": args.explain},
            )

        stats = _measure(client, customers, args.repeat, args.explain)

    verdict = "OK" if stats["p95_ms"] < SLA_TARGET_MS else "ПРЕВЫШЕНИЕ"
    print(f"/predict x{stats['n']} (explain={args.explain}, клиентов {len(customers)})")
    print(
        f"p50 {stats['p50_ms']} ms · p95 {stats['p95_ms']} ms · p99 {stats['p99_ms']} ms · "
        f"max {stats['max_ms']} ms · mean {stats['mean_ms']} ms · ошибок {stats['errors']}"
    )
    print(f"цель p95 < {SLA_TARGET_MS:.0f} ms: {verdict}")

    payload = {
        "base_url": args.base_url,
        "model_version": info["model_version"],
        "explain": args.explain,
        "n_customers": len(customers),
        "latency": stats,
    }
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"json: {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
