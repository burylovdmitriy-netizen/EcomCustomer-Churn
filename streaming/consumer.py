"""Consumer: обновляет online-фичи по событиям из Kafka (группа `churn-feature-updater`).

Порядок обработки одного сообщения (docs/04_data_layers.md §6.2):
1. отсечь дубль по `event_id` (`features.processed_events`);
2. пересчитать агрегаты 7/30/90 дней и upsert в `features.customer_realtime`;
3. зеркалировать значения в Redis (`HSET fs:cust:{id}` поля `rt_*`);
4. только потом коммитить оффсет вручную (`enable.auto.commit=false`).

Любая ошибка разбора/записи → сообщение в `retail.invoices.dlq`, оффсет коммитится,
метрика `consumer_errors_total` увеличивается (иначе consumer зациклится на «ядре»).

Окна агрегатов считаются на дату события (`occurred_at`) — это point-in-time
семантика, как в batch-витрине: повторный прогон по историческим данным даёт те же
цифры, что и offline-снапшот. Дату среза можно переопределить: `--as-of 2011-12-10`.

Запуск:
    python -m streaming.consumer --group churn-feature-updater
    python -m streaming.consumer --max-messages 100          # остановиться после N событий
    python -m streaming.consumer --as-of 2011-12-10          # фиксированный срез окон
    python -m streaming.consumer --local                     # файловый журнал вместо Kafka
"""
from __future__ import annotations

import argparse
import json
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import text
from src.config import settings
from src.db import (
    ensure_schema,
    fetch_all,
    fetch_one,
    get_engine,
    table,
    upsert,
    utcnow_iso,
)
from src.feature_store.online import cache_key, redis_client
from src.logging_conf import configure_logging, get_logger

from streaming import dlq
from streaming.local_bus import LocalBus, LocalMessage
from streaming.schemas import InvoiceEvent, parse_event

log = get_logger("streaming.consumer")

WINDOWS = (7, 30, 90)

#: Флаг корректной остановки: SIGTERM/SIGINT -> consumer.close() с коммитом оффсетов.
STOP = threading.Event()


def install_signal_handlers() -> None:
    """Останавливает цикл по SIGTERM/SIGINT (в контейнере — `docker stop`)."""
    for name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):  # не главный поток / платформа без сигналов
            log.info("signal handler skipped", extra={"extra_fields": {"signal": name}})


def _on_signal(signum: int, _frame: Any) -> None:
    STOP.set()
    log.info("stop signal received", extra={"extra_fields": {"signal": signum}})


@dataclass
class ConsumerStats:
    """Счётчики прогона: попадают в лог, метрики и отчёт."""

    processed: int = 0
    duplicates: int = 0
    failed: int = 0
    committed: int = 0
    started_at: float = field(default_factory=time.perf_counter)

    def as_dict(self) -> dict[str, Any]:
        elapsed = max(time.perf_counter() - self.started_at, 1e-9)
        return {
            "processed": self.processed,
            "duplicates": self.duplicates,
            "failed": self.failed,
            "committed": self.committed,
            "elapsed_seconds": round(elapsed, 3),
            "events_per_second": round((self.processed + self.duplicates) / elapsed, 1),
        }


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _event_as_of(event: InvoiceEvent) -> date:
    """Дата события: точка отсчёта окон по умолчанию (point-in-time, как в batch)."""
    return _as_date(event.occurred_at)


def compute_realtime(customer_id: int, as_of: date | None = None) -> dict[str, Any]:
    """Агрегаты клиента на дату события (pandas-эквивалент `features.fn_refresh_realtime`).

    Окна: `(as_of - N дней; as_of]` — как в SQL-функции слоя features.
    """
    moment = as_of or date.today()
    rows = fetch_all(
        f"SELECT invoice_no, invoice_date, invoice_ts_date, line_amount "
        f"FROM {table('cleaned', 'invoices')} WHERE customer_id = :cid",
        {"cid": int(customer_id)},
    )
    state: dict[str, Any] = {f"orders_{w}d": 0 for w in WINDOWS}
    state.update({f"revenue_{w}d": 0.0 for w in WINDOWS})
    last_order_at: date | None = None
    invoices_per_window: dict[int, set[str]] = {w: set() for w in WINDOWS}
    for row in rows:
        row_date = _as_date(row.get("invoice_ts_date") or row["invoice_date"])
        if row_date > moment:
            continue
        invoice_no = str(row["invoice_no"])
        amount = float(row.get("line_amount") or 0.0)
        for window in WINDOWS:
            if row_date > moment - timedelta(days=window):
                invoices_per_window[window].add(invoice_no)
                state[f"revenue_{window}d"] += amount
        if last_order_at is None or row_date > last_order_at:
            last_order_at = row_date
    for window in WINDOWS:
        state[f"orders_{window}d"] = len(invoices_per_window[window])
    for key in [f"revenue_{w}d" for w in WINDOWS]:
        state[key] = round(float(state[key]), 2)
    state["last_order_at"] = None if last_order_at is None else iso_from_date(last_order_at)
    return state


def iso_from_date(value: date) -> str:
    """Дата -> ISO-строка (одинаково для PostgreSQL и SQLite)."""
    return datetime(value.year, value.month, value.day).isoformat(timespec="seconds")


def is_processed(event_id: str) -> bool:
    """Проверка идемпотентности: событие уже применялось?"""
    row = fetch_one(
        f"SELECT event_id FROM {table('features', 'processed_events')} WHERE event_id = :eid",
        {"eid": event_id},
    )
    return row is not None


def mark_processed(event: InvoiceEvent) -> bool:
    """Атомарно регистрирует событие. False — событие уже было (дубль)."""
    sql = (
        f"INSERT INTO {table('features', 'processed_events')} (event_id, customer_id, processed_at) "
        "VALUES (:event_id, :customer_id, :processed_at) ON CONFLICT (event_id) DO NOTHING"
    )
    with get_engine().begin() as conn:
        result = conn.execute(
            text(sql),
            {
                "event_id": event.event_id,
                "customer_id": event.customer_id,
                "processed_at": utcnow_iso(),
            },
        )
        return result.rowcount == 1


def mirror_redis(
    customer_id: int,
    state: dict[str, Any],
    event: InvoiceEvent,
    *,
    client: Any | None = None,
) -> bool:
    """Зеркалирует realtime-агрегаты в `fs:cust:{id}` полями `rt_*`.

    Redis не обязателен: в локальном режиме клиент равен None и шаг пропускается.
    Существующие offline-поля (`recency_days`, `revenue_90d`, ...) не перетираются —
    parity offline/online остаётся валидной.
    """
    conn = client if client is not None else redis_client()
    if conn is None:
        return False
    mapping = {f"rt_{key}": ("" if value is None else str(value)) for key, value in state.items()}
    mapping["rt_last_event_id"] = event.event_id
    mapping["rt_updated_at"] = utcnow_iso()
    try:
        conn.hset(cache_key(customer_id), mapping=mapping)
        return True
    except Exception as exc:  # noqa: BLE001 - сбой Redis не должен ломать обработку
        log.warning("redis mirror failed", extra={"extra_fields": {"error": repr(exc)[:160]}})
        return False


def apply_event(
    event: InvoiceEvent,
    *,
    redis: Any | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Применяет событие идемпотентно: дубль по `event_id` -> статус `duplicate`.

    `as_of=None` -> окна считаются на дату события (`occurred_at`), а не на «сегодня»:
    иначе повторный прогон по историческим данным давал бы нулевые агрегаты.
    """
    ensure_schema()
    if is_processed(event.event_id):
        log.info(
            "duplicate event skipped",
            extra={"extra_fields": {"event_id": event.event_id, "customer_id": event.customer_id}},
        )
        return {"status": "duplicate", "event_id": event.event_id, "customer_id": event.customer_id}

    moment = as_of or _event_as_of(event)
    state = compute_realtime(event.customer_id, moment)
    row = {
        "customer_id": event.customer_id,
        **{key: state[key] for key in state},
        "last_event_id": event.event_id,
        "updated_at": utcnow_iso(),
    }
    upsert("features", "customer_realtime", [row], ["customer_id"])
    mark_processed(event)
    mirrored = mirror_redis(event.customer_id, state, event, client=redis)
    log.info(
        "event applied",
        extra={
            "extra_fields": {
                "event_id": event.event_id,
                "customer_id": event.customer_id,
                "orders_90d": state["orders_90d"],
                "revenue_90d": state["revenue_90d"],
                "redis": mirrored,
            }
        },
    )
    return {
        "status": "applied",
        "event_id": event.event_id,
        "customer_id": event.customer_id,
        "redis": mirrored,
        **state,
    }


def handle_message(
    raw: bytes | None,
    send_to_dlq: Callable[[bytes, str, InvoiceEvent | None], bool],
    *,
    redis: Any | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Обрабатывает одно сообщение: успех -> apply_event, ошибка -> DLQ.

    Функция ничего не знает про Kafka: её используют и Kafka-цикл, и локальная шина,
    и тесты (`tests/test_consumer.py`).
    """
    payload = raw or b""
    event: InvoiceEvent | None = None
    try:
        event = parse_event(payload)
    except Exception as exc:  # noqa: BLE001 - битое сообщение обязано уйти в DLQ
        error = f"{type(exc).__name__}: {exc}"
        send_to_dlq(payload, error, None)
        log.error("event rejected", extra={"extra_fields": {"error": error[:200]}})
        return {"status": "dlq", "error": error[:300]}
    try:
        return apply_event(event, redis=redis, as_of=as_of)
    except Exception as exc:  # noqa: BLE001 - сбой записи тоже уводим в DLQ
        error = f"{type(exc).__name__}: {exc}"
        send_to_dlq(payload, error, event)
        log.error(
            "event failed",
            extra={"extra_fields": {"event_id": event.event_id, "error": error[:200]}},
        )
        return {"status": "dlq", "event_id": event.event_id, "customer_id": event.customer_id, "error": error[:300]}


def consumer_config(group: str | None = None, bootstrap: str | None = None) -> dict[str, Any]:
    """Конфиг confluent-kafka: ручной коммит, at-least-once, чтение только закоммиченного."""
    return {
        "bootstrap.servers": bootstrap or settings.kafka_bootstrap,
        "group.id": group or settings.kafka_group_features,
        "client.id": f"churn-consumer-{settings.kafka_group_features}",
        "auto.offset.reset": "earliest",
        "enable.auto.commit": False,
        "isolation.level": "read_committed",
        "max.poll.records": 500,
        "session.timeout.ms": 30_000,
    }


def run_kafka(
    *,
    group: str | None = None,
    bootstrap: str | None = None,
    topic: str | None = None,
    max_messages: int = 0,
    idle_timeout: float = 30.0,
    redis: Any | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Основной цикл consumer'а: poll -> обработка -> ручной commit(message)."""
    from confluent_kafka import Consumer, KafkaError, KafkaException, Producer

    from streaming.producer import producer_config

    source_topic = topic or settings.kafka_topic_invoices
    consumer = Consumer(consumer_config(group, bootstrap))
    consumer.subscribe([source_topic])
    dlq_producer = Producer(producer_config(bootstrap))
    stats = ConsumerStats()
    last_activity = time.perf_counter()
    log.info(
        "consumer started",
        extra={
            "extra_fields": {
                "topic": source_topic,
                "group": consumer_config(group)["group.id"],
                "max_messages": max_messages,
            }
        },
    )

    def _send_to_dlq(raw: bytes, error: str, event: InvoiceEvent | None) -> bool:
        return dlq.send(
            dlq_producer,
            raw,
            error,
            key=None if event is None else event.key,
            topic=settings.kafka_topic_dlq,
            event_id=None if event is None else event.event_id,
        )

    try:
        while not STOP.is_set():
            message = consumer.poll(1.0)
            if message is None:
                # простой завершает цикл сам по себе (переопределяется `--max-messages`):
                # в compose consumer не должен висеть вечно, ожидая новых событий
                if idle_timeout > 0 and time.perf_counter() - last_activity > idle_timeout:
                    log.info("idle timeout", extra={"extra_fields": {"idle_seconds": idle_timeout}})
                    break
                continue
            last_activity = time.perf_counter()
            if message.error():
                code = message.error().code()
                if code == KafkaError._PARTITION_EOF:
                    continue
                if code == KafkaError.UNKNOWN_TOPIC_OR_PART:
                    # топик ещё не создан (Kafka только поднялась) — ждём, не падаем
                    log.warning(
                        "topic not ready",
                        extra={"extra_fields": {"topic": source_topic, "code": code}},
                    )
                    if idle_timeout > 0 and time.perf_counter() - last_activity > idle_timeout:
                        break
                    time.sleep(1.0)
                    continue
                raise KafkaException(message.error())

            result = handle_message(message.value(), _send_to_dlq, redis=redis, as_of=as_of)
            consumer.commit(message=message, asynchronous=False)
            stats.committed += 1
            if result["status"] == "applied":
                stats.processed += 1
            elif result["status"] == "duplicate":
                stats.duplicates += 1
            else:
                stats.failed += 1
            if max_messages and (stats.processed + stats.duplicates + stats.failed) >= max_messages:
                break
    except KeyboardInterrupt:
        log.info("consumer interrupted")
    finally:
        dlq_producer.flush(5.0)
        consumer.close()
    summary = stats.as_dict()
    log.info("consumer stopped", extra={"extra_fields": summary})
    return summary


def run_local(
    *,
    group: str | None = None,
    max_messages: int = 0,
    bus: LocalBus | None = None,
    redis: Any | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Локальный режим: тот же `handle_message`, но источник — файловый журнал."""
    channel = bus or LocalBus()
    topic = settings.kafka_topic_invoices
    group_id = group or settings.kafka_group_features
    stats = ConsumerStats()

    def _send_to_dlq(raw: bytes, error: str, event: InvoiceEvent | None) -> bool:
        channel.send(
            settings.kafka_topic_dlq,
            None if event is None else event.key,
            dlq.build_dlq_payload(
                raw,
                error,
                stage="consumer.local",
                event_id=None if event is None else event.event_id,
            ),
        )
        return True

    while not STOP.is_set():
        messages: list[LocalMessage] = channel.poll(topic, group_id, limit=500)
        if not messages:
            break
        for message in messages:
            result = handle_message(message.value, _send_to_dlq, redis=redis, as_of=as_of)
            channel.commit(topic, group_id, message.offset + 1)
            stats.committed += 1
            if result["status"] == "applied":
                stats.processed += 1
            elif result["status"] == "duplicate":
                stats.duplicates += 1
            else:
                stats.failed += 1
            if max_messages and (stats.processed + stats.duplicates + stats.failed) >= max_messages:
                summary = stats.as_dict()
                summary["channel"] = str(channel.root)
                return summary
    summary = stats.as_dict()
    summary["channel"] = str(channel.root)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Обновление online-фич по событиям Kafka")
    parser.add_argument("--group", default=None, help="group.id (по умолчанию churn-feature-updater)")
    parser.add_argument("--bootstrap", default=None, help="bootstrap.servers")
    parser.add_argument("--topic", default=None, help="топик-источник")
    parser.add_argument("--max-messages", type=int, default=0, help="остановиться после N сообщений")
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=30.0,
        help="выход после N секунд простоя без событий (0 — ждать бесконечно)",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="дата среза для окон 7/30/90 дней (по умолчанию — дата события)",
    )
    parser.add_argument("--local", action="store_true", help="читать файловый журнал вместо Kafka")
    args = parser.parse_args(argv)
    configure_logging(settings.api_log_level)
    install_signal_handlers()
    STOP.clear()
    as_of = None if not args.as_of else _as_date(args.as_of)

    if args.local:
        summary = run_local(group=args.group, max_messages=args.max_messages, as_of=as_of)
    else:
        try:
            summary = run_kafka(
                group=args.group,
                bootstrap=args.bootstrap,
                topic=args.topic,
                max_messages=args.max_messages,
                idle_timeout=args.idle_timeout,
                as_of=as_of,
            )
        except Exception as exc:  # noqa: BLE001 - Kafka может быть выключен
            log.error("consumer failed", extra={"extra_fields": {"error": repr(exc)[:200]}})
            print(json.dumps({"error": "kafka unavailable", "detail": repr(exc)[:300]}, ensure_ascii=False))
            return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
