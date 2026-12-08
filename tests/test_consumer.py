"""Тесты streaming-контракта: идемпотентность, DLQ, ручной коммит оффсета.

Часть тестов работает на локальной шине (`streaming.local_bus`) и SQLite — это
проверка логики consumer'а без Kafka. Отдельный тест помечен `integration` и
идёт в настоящий Kafka (`localhost:9094`), если брокер доступен.
"""
from __future__ import annotations

from datetime import date

import pytest
from src.config import settings
from src.db import ensure_schema, execute, fetch_one, write_df
from streaming import dlq, schemas
from streaming.consumer import STOP, apply_event, handle_message, run_local
from streaming.local_bus import LocalBus
from streaming.schemas import event_from_row

COMPUTE_AS_OF = date(2011, 3, 1)


@pytest.fixture()
def seeded(invoices_frame):
    """`cleaned.invoices` с тремя клиентами и чистое состояние стриминга."""
    ensure_schema()
    write_df(invoices_frame, "cleaned", "invoices", if_exists="replace")
    execute(f"DELETE FROM {_table('features', 'processed_events')}")
    execute(f"DELETE FROM {_table('features', 'customer_realtime')}")
    STOP.clear()
    return invoices_frame


def _table(schema: str, name: str) -> str:
    from src.db import table

    return table(schema, name)


def _events(frame, count: int = 3) -> list[schemas.InvoiceEvent]:
    return [event_from_row(row) for row in frame.head(count).to_dict("records")]


def test_event_id_is_deterministic(invoices_frame) -> None:
    """`event_id` — хеш натурального ключа: повторный расчёт даёт то же значение."""
    row = invoices_frame.iloc[0].to_dict()
    first = schemas.build_event_id(
        row["invoice_no"], row["stock_code"], row["quantity"], row["unit_price"],
        row["invoice_date"], row["customer_id"],
    )
    second = schemas.build_event_id(
        row["invoice_no"], row["stock_code"], row["quantity"], row["unit_price"],
        row["invoice_date"], row["customer_id"],
    )
    assert first == second
    assert event_from_row(row).event_id == first


def test_event_validation_rejects_cancel(invoices_frame) -> None:
    """Отмены не попадают в поток: quantity <= 0 — ошибка валидации."""
    row = invoices_frame.iloc[0].to_dict()
    row["quantity"] = -2
    with pytest.raises(ValueError, match="quantity"):
        event_from_row(row)


def test_apply_event_is_idempotent(seeded) -> None:
    """Два одинаковых события -> одна запись в processed_events и одни агрегаты."""
    event = _events(seeded, 1)[0]

    first = apply_event(event, redis=None, as_of=COMPUTE_AS_OF)
    second = apply_event(event, redis=None, as_of=COMPUTE_AS_OF)

    assert first["status"] == "applied"
    assert second["status"] == "duplicate"

    processed = fetch_one(f"SELECT COUNT(*) AS n FROM {_table('features', 'processed_events')}")
    assert processed["n"] == 1

    realtime = fetch_one(
        f"SELECT * FROM {_table('features', 'customer_realtime')} WHERE customer_id = :cid",
        {"cid": int(event.customer_id)},
    )
    assert realtime["orders_30d"] == 1  # INV1 от 2011-02-10
    assert realtime["orders_90d"] == 2  # INV0 + INV1
    assert float(realtime["revenue_90d"]) == pytest.approx(40.0)
    assert realtime["last_event_id"] == event.event_id


def test_windows_default_to_event_date(seeded) -> None:
    """Без `as_of` окна считаются на дату события, а не на «сегодня» (иначе нули)."""
    event = _events(seeded, 1)[0]  # customer 1, INV0 от 2011-01-10

    result = apply_event(event, redis=None)

    assert result["status"] == "applied"
    assert result["orders_30d"] == 1  # INV0
    assert result["orders_90d"] == 1  # INV1 (2011-02-10) ещё «в будущем»
    assert result["revenue_90d"] == pytest.approx(20.0)
    assert result["last_order_at"].startswith("2011-01-10")


def test_broken_event_goes_to_dlq(seeded) -> None:
    """Битое сообщение не роняет consumer: уходит в DLQ с текстом ошибки."""
    sent: list[tuple[bytes, str, object]] = []

    def _to_dlq(raw: bytes, error: str, event: object) -> bool:
        sent.append((raw, error, event))
        return True

    result = handle_message(b'{"event_id": "not-a-full-event"}', _to_dlq)

    assert result["status"] == "dlq"
    assert "error" in result
    assert len(sent) == 1
    body = dlq.parse_dlq_payload(dlq.build_dlq_payload(sent[0][0], sent[0][1]))
    assert body["payload"] == '{"event_id": "not-a-full-event"}'
    assert body["error"]


def test_local_bus_roundtrip(seeded, tmp_path) -> None:
    """Локальный режим: события из журнала обрабатываются, оффсет коммитится."""
    bus = LocalBus(tmp_path)
    events = _events(seeded, 3)
    for event in events:
        bus.send(settings.kafka_topic_invoices, event.key, event.to_bytes())

    summary = run_local(max_messages=len(events), bus=bus, redis=None)

    assert summary["processed"] == len(events)
    assert summary["failed"] == 0
    assert bus.committed(settings.kafka_topic_invoices, settings.kafka_group_features) == len(events)
    assert bus.stats(settings.kafka_topic_dlq)["messages"] == 0

    # повторный запуск не переобрабатывает закоммиченные события (at-least-once)
    again = run_local(bus=bus, redis=None)
    assert again["processed"] + again["duplicates"] == 0


def test_local_bus_sends_broken_event_to_dlq(seeded, tmp_path) -> None:
    """Локальная шина: «мусор» попадает в DLQ-топик, а не теряется."""
    bus = LocalBus(tmp_path)
    bus.send(settings.kafka_topic_invoices, b"1", b"{oops")

    summary = run_local(bus=bus, redis=None)

    assert summary["failed"] == 1
    assert bus.stats(settings.kafka_topic_dlq)["messages"] == 1
    record = bus.poll(settings.kafka_topic_dlq, "test-inspector")[0]
    assert dlq.parse_dlq_payload(record.value)["error"]


@pytest.mark.integration
def test_kafka_roundtrip_and_idempotency(seeded) -> None:
    """Kafka: 2 события × 2 отправки -> 2 applied + 2 duplicate, LAG = 0."""
    pytest.importorskip("confluent_kafka")
    from confluent_kafka.admin import AdminClient
    from streaming.producer import KafkaSink, send_events

    try:
        metadata = AdminClient({"bootstrap.servers": settings.kafka_bootstrap}).list_topics(
            timeout=5
        )
    except Exception as exc:  # noqa: BLE001 - нет брокера: тест не применим
        pytest.skip(f"Kafka недоступна: {exc!r}")
    if not metadata.topics:
        pytest.skip("Kafka недоступна: брокер не отдал список топиков")

    try:
        sink = KafkaSink()
    except Exception as exc:  # noqa: BLE001 - нет брокера: тест не применим
        pytest.skip(f"Kafka недоступна: {exc!r}")

    events = _events(seeded, 2)
    details = send_events(events + events, sink, rate=0)
    if details["failed"]:
        pytest.skip(f"Kafka недоступна: {details['errors'][:1]}")

    from streaming.consumer import run_kafka

    summary = run_kafka(max_messages=4, idle_timeout=15.0)

    assert summary["processed"] == 2
    assert summary["duplicates"] == 2
    processed = fetch_one(f"SELECT COUNT(*) AS n FROM {_table('features', 'processed_events')}")
    assert processed["n"] == 2
