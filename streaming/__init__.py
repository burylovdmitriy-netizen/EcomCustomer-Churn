"""Стриминг проекта: публикация событий продаж в Kafka и обновление online-фич.

Модули:
- `schemas`     — контракт события `InvoiceEvent` (JSON v1), `event_id`, сериализация;
- `producer`    — чтение `cleaned.invoices` и отправка в `retail.invoices.v1`;
- `consumer`    — обновление `features.customer_realtime` + Redis, ручной коммит оффсета;
- `dlq`         — упаковка «битого» сообщения и отправка в `retail.invoices.dlq`;
- `local_bus`   — файловый журнал того же контракта для локального режима (без Kafka).

Документация контракта: `docs/04_data_layers.md` §6, сценарий — `docs/05_runbook.md` Этап 12.
"""
