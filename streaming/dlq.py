"""Dead Letter Queue: упаковка и отправка сообщений, которые не удалось обработать.

Контракт: в `retail.invoices.dlq` попадает исходный payload (как текст, base64 не нужен —
события маленькие), текст ошибки, стадия, время и ключ. Такое сообщение можно разобрать
вручную и переотправить в основной топик, ничего не потеряв.
"""
from __future__ import annotations

import json
from typing import Any

from src.config import settings
from src.db import utcnow_iso
from src.logging_conf import get_logger

log = get_logger("streaming.dlq")

DLQ_VERSION = 1


def build_dlq_payload(
    raw: bytes | str | None,
    error: str,
    *,
    stage: str = "consumer.process",
    source_topic: str | None = None,
    event_id: str | None = None,
) -> bytes:
    """Формирует тело DLQ-сообщения (JSON, UTF-8)."""
    if isinstance(raw, bytes):
        try:
            payload: Any = raw.decode("utf-8")
        except UnicodeDecodeError:
            payload = raw.decode("utf-8", errors="replace")
    else:
        payload = raw
    record = {
        "dlq_version": DLQ_VERSION,
        "failed_at": utcnow_iso(),
        "stage": stage,
        "source_topic": source_topic or settings.kafka_topic_invoices,
        "event_id": event_id,
        "error": error[:2000],
        "payload": payload,
    }
    return json.dumps(record, ensure_ascii=False, default=str).encode("utf-8")


def parse_dlq_payload(payload: bytes | str) -> dict[str, Any]:
    """Обратная операция: разбирает DLQ-сообщение (используется в тестах и разборе инцидентов)."""
    text = payload.decode("utf-8") if isinstance(payload, bytes) else payload
    return json.loads(text)


def send(
    producer: Any,
    raw: bytes | str | None,
    error: str,
    *,
    key: bytes | str | None = None,
    topic: str | None = None,
    stage: str = "consumer.process",
    event_id: str | None = None,
) -> bool:
    """Пишет сообщение в DLQ. Возвращает True при успешной постановке в очередь.

    Никогда не бросает исключение: сбой DLQ не должен останавливать consumer
    (ошибка только логируется, оффсет всё равно коммитится — иначе будет вечный цикл).
    """
    target = topic or settings.kafka_topic_dlq
    body = build_dlq_payload(raw, error, stage=stage, event_id=event_id)
    key_bytes = key.encode("utf-8") if isinstance(key, str) else key
    try:
        producer.produce(target, value=body, key=key_bytes, on_delivery=_on_delivery)
        producer.poll(0)
        log.warning(
            "event sent to dlq",
            extra={"extra_fields": {"topic": target, "error": error[:200], "event_id": event_id}},
        )
        return True
    except BufferError:
        producer.poll(1.0)
        try:
            producer.produce(target, value=body, key=key_bytes, on_delivery=_on_delivery)
            producer.poll(0)
            return True
        except Exception as exc:  # noqa: BLE001 - деградация вместо падения
            log.error("dlq unavailable", extra={"extra_fields": {"error": repr(exc)[:200]}})
            return False
    except Exception as exc:  # noqa: BLE001 - деградация вместо падения
        log.error("dlq unavailable", extra={"extra_fields": {"error": repr(exc)[:200]}})
        return False


def _on_delivery(err: Any, msg: Any) -> None:
    """Колбэк доставки: только логирование."""
    if err is not None:
        log.error("dlq delivery failed", extra={"extra_fields": {"error": str(err)[:200]}})
        return
    log.info(
        "dlq delivered",
        extra={"extra_fields": {"topic": msg.topic(), "partition": msg.partition(), "offset": msg.offset()}},
    )
