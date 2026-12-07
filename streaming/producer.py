"""Producer: публикует события продаж из `cleaned.invoices` в `retail.invoices.v1`.

Гарантии (docs/04_data_layers.md §6.2): `acks=all`, `enable.idempotence=true`,
`retries=5`, `linger.ms=20`, `compression=snappy`. Ключ сообщения — `customer_id`,
поэтому все события клиента попадают в одну партицию и агрегируются без гонок.

Запуск:
    python -m streaming.producer --limit 2000 --rate 200
    python -m streaming.producer --limit 500 --local      # файловый журнал, без Kafka

Если Kafka недоступен, producer пишет ошибки в лог и возвращает ненулевой код,
но не «роняет» остальную систему: API от Kafka не зависит (NFR-3).
"""
from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass, field
from typing import Any

from src.config import settings
from src.db import fetch_all, table
from src.logging_conf import configure_logging, get_logger

from streaming.local_bus import LocalBus
from streaming.schemas import InvoiceEvent, event_from_row

log = get_logger("streaming.producer")


@dataclass
class DeliveryStats:
    """Счётчики доставки: попадают в лог и в отчёт."""

    queued: int = 0
    delivered: int = 0
    failed: int = 0
    retried: int = 0
    errors: list[str] = field(default_factory=list)

    def add_error(self, error: str) -> None:
        if len(self.errors) < 10:
            self.errors.append(error[:200])


def producer_config(bootstrap: str | None = None, compression: str = "snappy") -> dict[str, Any]:
    """Конфиг confluent-kafka: at-least-once без дублей на стороне брокера."""
    return {
        "bootstrap.servers": bootstrap or settings.kafka_bootstrap,
        "client.id": "churn-invoice-producer",
        "acks": "all",
        "enable.idempotence": True,
        "retries": 5,
        "linger.ms": 20,
        "compression.type": compression,
        "message.timeout.ms": 15_000,
    }


def load_events(limit: int = 2000, offset: int = 0) -> list[InvoiceEvent]:
    """Читает строки `cleaned.invoices` и строит события.

    Порядок — по натуральному ключу (`invoice_date`, `invoice_no`, `stock_code`,
    `row_hash`). Surrogate `invoice_id` есть только в PostgreSQL-схеме: локальный
    SQLite создаётся pandas'ом, поэтому опираться на него нельзя. `row_hash`
    уникален (UNIQUE в DDL) -> порядок детерминирован, пагинация `--offset` стабильна.
    """
    query = (
        "SELECT invoice_no, stock_code, description, quantity, invoice_date, "
        f"unit_price, customer_id, country, line_amount FROM {table('cleaned', 'invoices')} "
        "ORDER BY invoice_date, invoice_no, stock_code, row_hash LIMIT :limit OFFSET :offset"
    )
    rows = fetch_all(query, {"limit": int(limit), "offset": int(offset)})
    return [event_from_row(row) for row in rows]


class KafkaSink:
    """Обёртка над `confluent_kafka.Producer`: счётчики + повторная отправка."""

    def __init__(
        self,
        bootstrap: str | None = None,
        topic: str | None = None,
        compression: str = "snappy",
    ) -> None:
        from confluent_kafka import Producer  # локальный импорт: модуль живёт и без Kafka

        self.topic = topic or settings.kafka_topic_invoices
        self.stats = DeliveryStats()
        self._retry: list[tuple[bytes, bytes]] = []
        self._producer = Producer(producer_config(bootstrap, compression))

    def send(self, event: InvoiceEvent) -> None:
        self._produce(event.key, event.to_bytes())

    def _produce(self, key: bytes, payload: bytes) -> None:
        self.stats.queued += 1
        while True:
            try:
                self._producer.produce(self.topic, value=payload, key=key, on_delivery=self._on_delivery)
                self._producer.poll(0)
                return
            except BufferError:
                # локальная очередь librdkafka переполнена (builtin BufferError, не
                # confluent_kafka.BufferError) — обслуживаем колбэки и пробуем снова
                self._producer.poll(0.5)

    def _on_delivery(self, err: Any, msg: Any) -> None:
        if err is not None:
            self.stats.failed += 1
            self.stats.add_error(str(err))
            key = msg.key() if msg is not None else None
            value = msg.value() if msg is not None else None
            if key is not None and value is not None:
                self._retry.append((key, value))
            return
        self.stats.delivered += 1

    def flush(self, timeout: float = 10.0) -> None:
        self._producer.flush(timeout)

    def retry_failed(self, attempts: int = 3, backoff: float = 0.5) -> None:
        """Повторная отправка недоставленных сообщений с экспоненциальным backoff."""
        for attempt in range(1, attempts + 1):
            if not self._retry:
                return
            batch, self._retry = self._retry, []
            log.warning(
                "retry undelivered",
                extra={"extra_fields": {"attempt": attempt, "messages": len(batch)}},
            )
            for key, payload in batch:
                self.stats.retried += 1
                self._produce(key, payload)
            self.flush()
            time.sleep(backoff * attempt)


def send_local(
    events: list[InvoiceEvent], bus: LocalBus | None = None, topic: str | None = None
) -> dict[str, Any]:
    """Локальный режим: те же события в файловый журнал вместо Kafka."""
    channel = bus or LocalBus()
    target = topic or settings.kafka_topic_invoices
    for event in events:
        channel.send(target, event.key, event.to_bytes())
    return {"target": "local_bus", "topic": target, "sent": len(events), "channel": str(channel.root)}


def send_events(events: list[InvoiceEvent], sink: KafkaSink, rate: int = 0) -> dict[str, Any]:
    """Отправляет события с опциональным ограничением скорости (сообщений/с)."""
    started = time.perf_counter()
    pause = 1.0 / rate if rate and rate > 0 else 0.0
    for event in events:
        sink.send(event)
        if pause:
            time.sleep(pause)
    sink.flush(10.0)
    sink.retry_failed()
    elapsed = max(time.perf_counter() - started, 1e-9)
    return {
        "target": "kafka",
        "topic": sink.topic,
        "queued": sink.stats.queued,
        "delivered": sink.stats.delivered,
        "failed": sink.stats.failed,
        "retried": sink.stats.retried,
        "elapsed_seconds": round(elapsed, 3),
        "throughput_per_second": round(len(events) / elapsed, 1),
        "errors": sink.stats.errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Публикация событий продаж в Kafka")
    parser.add_argument("--limit", type=int, default=2000, help="сколько строк cleaned.invoices взять")
    parser.add_argument(
        "--offset",
        type=int,
        default=0,
        help="пропустить N первых событий (пагинация по натуральному ключу)",
    )
    parser.add_argument("--rate", type=int, default=0, help="сообщений в секунду (0 — без ограничения)")
    parser.add_argument("--topic", default=None, help="топик (по умолчанию KAFKA_TOPIC_INVOICES)")
    parser.add_argument("--bootstrap", default=None, help="bootstrap.servers (по умолчанию локальный)")
    parser.add_argument("--local", action="store_true", help="писать в файловый журнал вместо Kafka")
    args = parser.parse_args(argv)
    configure_logging(settings.api_log_level)

    events = load_events(args.limit, args.offset)
    if not events:
        print(json.dumps({"error": "нет данных", "hint": "выполните python -m src.data.etl"}, ensure_ascii=False))
        return 1

    if args.local:
        details = send_local(events, topic=args.topic)
        print(json.dumps(details, ensure_ascii=False, indent=2))
        return 0

    try:
        sink = KafkaSink(args.bootstrap, args.topic)
        details = send_events(events, sink, args.rate)
    except Exception as exc:  # noqa: BLE001 - Kafka может быть выключен: деградируем
        log.error("kafka unavailable", extra={"extra_fields": {"error": repr(exc)[:200]}})
        print(json.dumps({"error": "kafka unavailable", "detail": repr(exc)[:300]}, ensure_ascii=False))
        return 2

    print(json.dumps(details, ensure_ascii=False, indent=2))
    return 0 if details["failed"] == 0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
