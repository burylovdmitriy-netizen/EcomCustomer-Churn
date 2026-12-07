"""Контракт события продажи `InvoiceEvent` (JSON, версия 1).

Схема зафиксирована в `docs/04_data_layers.md` §6.2. `event_id` — детерминированный
хеш натурального ключа строки: одно и то же событие, отправленное повторно (at-least-once),
всегда даёт тот же `event_id`, поэтому consumer может отсекать дубли.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

EVENT_TYPE = "invoice.created"
EVENT_VERSION = 1
SOURCE = "postgres.cleaned.invoices"


def iso_utc(value: Any) -> str:
    """Приводит дату/время из БД к ISO-8601 в UTC (`...Z`)."""
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC).isoformat(timespec="seconds").replace(
            "+00:00", "Z"
        )
    if value is None:
        raise ValueError("occurred_at отсутствует")
    text = str(value).strip()
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def build_event_id(
    invoice_no: Any,
    stock_code: Any,
    quantity: Any,
    unit_price: Any,
    occurred_at: Any,
    customer_id: Any,
) -> str:
    """`md5(invoice_no|stock_code|quantity|unit_price|occurred_at|customer_id)`."""
    raw = "|".join(
        str(part)
        for part in (invoice_no, stock_code, quantity, unit_price, iso_utc(occurred_at), customer_id)
    )
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


class InvoiceEvent(BaseModel):
    """Событие «создана строка счёта» — единица работы producer'а и consumer'а."""

    model_config = ConfigDict(extra="ignore")

    event_id: str = Field(min_length=8, max_length=64)
    event_type: str = EVENT_TYPE
    event_version: int = EVENT_VERSION
    occurred_at: str
    ingested_at: str
    customer_id: int
    invoice_no: str
    stock_code: str
    description: str | None = None
    quantity: int
    unit_price: float
    line_amount: float
    country: str | None = None
    source: str = SOURCE

    @field_validator("quantity")
    @classmethod
    def _positive_quantity(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("quantity должна быть положительной: отмены идут в cleaned.returns")
        return value

    @field_validator("unit_price", "line_amount")
    @classmethod
    def _non_negative(cls, value: float) -> float:
        if value < 0:
            raise ValueError("денежные поля не могут быть отрицательными")
        return value

    @field_validator("occurred_at", "ingested_at")
    @classmethod
    def _iso_timestamp(cls, value: str) -> str:
        return iso_utc(value)

    @property
    def key(self) -> bytes:
        """Ключ партиционирования Kafka: события клиента всегда в одной партиции."""
        return str(self.customer_id).encode("utf-8")

    def to_bytes(self) -> bytes:
        return json.dumps(self.model_dump(), ensure_ascii=False).encode("utf-8")


def event_from_row(row: dict[str, Any], ingested_at: str | None = None) -> InvoiceEvent:
    """Строка `cleaned.invoices` -> событие (без обращения к Kafka)."""
    occurred_at = iso_utc(row["invoice_date"])
    quantity = int(row["quantity"])
    unit_price = float(row["unit_price"])
    line_amount = float(row.get("line_amount") or quantity * unit_price)
    return InvoiceEvent(
        event_id=build_event_id(
            row["invoice_no"],
            row["stock_code"],
            quantity,
            unit_price,
            occurred_at,
            int(row["customer_id"]),
        ),
        occurred_at=occurred_at,
        ingested_at=ingested_at or iso_utc(datetime.now(tz=UTC)),
        customer_id=int(row["customer_id"]),
        invoice_no=str(row["invoice_no"]),
        stock_code=str(row["stock_code"]),
        description=(None if row.get("description") is None else str(row["description"])),
        quantity=quantity,
        unit_price=unit_price,
        line_amount=line_amount,
        country=(None if row.get("country") is None else str(row["country"])),
    )


def parse_event(payload: bytes | str) -> InvoiceEvent:
    """Десериализация сообщения; любая ошибка -> исключение (consumer отправит в DLQ)."""
    text = payload.decode("utf-8") if isinstance(payload, bytes) else payload
    return InvoiceEvent.model_validate(json.loads(text))
