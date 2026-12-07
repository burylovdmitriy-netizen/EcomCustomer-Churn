"""Файловый журнал сообщений: замена Kafka в локальном режиме (`docs/07_local_mode.md`).

Контракт события тот же, что у Kafka-топика: `topic` / `key` / `value`, монотонный
`offset` и коммит оффсета на группу. Семантика — at-least-once: consumer получает
сообщения начиная с закоммиченного оффсета, поэтому падение процесса не «теряет» события.

Чего здесь нет (и что честно указано в docs/07): партиций, ретенции и репликации.
Файлы: `data/processed/local_bus/<topic>.jsonl` + `<group>.<topic>.offset.json`.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.config import settings
from src.db import utcnow_iso
from src.logging_conf import get_logger

log = get_logger("streaming.local_bus")


@dataclass(frozen=True)
class LocalMessage:
    """Аналог `confluent_kafka.Message` для локального режима."""

    topic: str
    key: bytes | None
    value: bytes
    offset: int


def default_root() -> Path:
    """Каталог журнала: `data/processed/local_bus` (переопределяется аргументом)."""
    return settings.path("data/processed/local_bus")


class LocalBus:
    """Мини-шина поверх файлов: `send` / `poll` / `commit`."""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) if root is not None else default_root()
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- файлы и пути
    def topic_path(self, topic: str) -> Path:
        return self.root / f"{topic}.jsonl"

    def offset_path(self, topic: str, group: str) -> Path:
        return self.root / f"{group}.{topic}.offset.json"

    # ---------------------------------------------------------------- producer
    def send(self, topic: str, key: bytes | str | None, value: bytes | str) -> int:
        """Дописывает сообщение в журнал, возвращает его offset."""
        key_bytes = key.encode("utf-8") if isinstance(key, str) else key
        raw = value if isinstance(value, bytes) else value.encode("utf-8")
        path = self.topic_path(topic)
        offset = self.stats(topic)["messages"]
        record = {
            "offset": offset,
            "key": None if key_bytes is None else key_bytes.decode("utf-8", errors="replace"),
            "value": raw.decode("utf-8", errors="replace"),
            "sent_at": utcnow_iso(),
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return offset

    # ---------------------------------------------------------------- consumer
    def poll(self, topic: str, group: str, limit: int = 100) -> list[LocalMessage]:
        """Сообщения начиная с закоммиченного оффсета группы (не более `limit`)."""
        start = self.committed(topic, group)
        messages: list[LocalMessage] = []
        for record in self._read(topic):
            if record["offset"] < start:
                continue
            if len(messages) >= limit:
                break
            key = record.get("key")
            messages.append(
                LocalMessage(
                    topic=topic,
                    key=None if key is None else str(key).encode("utf-8"),
                    value=str(record.get("value", "")).encode("utf-8"),
                    offset=int(record["offset"]),
                )
            )
        return messages

    def commit(self, topic: str, group: str, offset: int) -> None:
        """Фиксирует «следующий ожидаемый» оффсет группы."""
        payload = {"topic": topic, "group": group, "next_offset": int(offset), "committed_at": utcnow_iso()}
        path = self.offset_path(topic, group)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def committed(self, topic: str, group: str) -> int:
        path = self.offset_path(topic, group)
        if not path.exists():
            return 0
        try:
            return int(json.loads(path.read_text(encoding="utf-8")).get("next_offset", 0))
        except (json.JSONDecodeError, TypeError, ValueError):
            log.warning("offset file is broken", extra={"extra_fields": {"path": str(path)}})
            return 0

    # ------------------------------------------------------------------ утилиты
    def _read(self, topic: str) -> list[dict[str, Any]]:
        path = self.topic_path(topic)
        if not path.exists():
            return []
        records: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                log.warning("skip broken line", extra={"extra_fields": {"topic": topic}})
        return records

    def stats(self, topic: str) -> dict[str, Any]:
        """Сколько сообщений и последний offset — для отчёта и тестов."""
        records = self._read(topic)
        return {
            "topic": topic,
            "messages": len(records),
            "last_offset": records[-1]["offset"] if records else -1,
            "path": str(self.topic_path(topic)),
        }

    def reset(self, topic: str | None = None) -> None:
        """Очищает журнал и оффсеты (для тестов и повторных демо-прогонов)."""
        pattern = f"{topic}.jsonl" if topic else "*.jsonl"
        for path in self.root.glob(pattern):
            path.unlink(missing_ok=True)
        offset_pattern = "*.offset.json" if not topic else f"*.{topic}.offset.json"
        for path in self.root.glob(offset_pattern):
            path.unlink(missing_ok=True)
