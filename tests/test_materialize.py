"""Материализация признаков: очистка offline-ключей устаревших дат наблюдения."""
from __future__ import annotations

from typing import Any

from src.feature_store.materialize import purge_other_dates


class _Pipeline:
    """Мини-двойник redis-пайплайна: только `hget` + `execute`."""

    def __init__(self, data: dict[str, dict[str, str]]) -> None:
        self.data = data
        self.ops: list[tuple[str, str]] = []

    def __enter__(self) -> _Pipeline:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def hget(self, key: str, field: str) -> None:
        self.ops.append((key, field))

    def execute(self) -> list[str | None]:
        return [self.data.get(key, {}).get(field) for key, field in self.ops]


class _FakeRedis:
    """Мини-двойник Redis: `scan_iter`, `pipeline`, `delete`."""

    def __init__(self, data: dict[str, dict[str, str]]) -> None:
        self.data = data
        self.deleted: list[str] = []

    def scan_iter(self, match: str | None = None, count: int | None = None) -> list[str]:
        prefix = (match or "").rstrip("*")
        return [key for key in self.data if key.startswith(prefix)]

    def pipeline(self, transaction: bool = False) -> _Pipeline:
        return _Pipeline(self.data)

    def delete(self, *keys: str) -> int:
        for key in keys:
            self.data.pop(key, None)
        self.deleted.extend(keys)
        return len(keys)


def test_purge_removes_keys_of_other_dates() -> None:
    data = {
        "fs:cust:1": {"observation_date": "2011-09-01"},
        "fs:cust:2": {"observation_date": "2011-05-01"},
        "fs:cust:3": {"rt_orders_90d": "3"},
    }
    client = _FakeRedis(data)

    removed = purge_other_dates(client, "2011-09-01", batch=2)

    assert removed == 1
    assert client.deleted == ["fs:cust:2"]
    # realtime-хэш consumer'а (без observation_date) остаётся на месте
    assert set(data) == {"fs:cust:1", "fs:cust:3"}


def test_purge_keeps_matching_date_only() -> None:
    data = {"fs:cust:1": {"observation_date": "2011-09-01"}}
    client = _FakeRedis(data)

    assert purge_other_dates(client, "2011-09-01") == 0
    assert client.deleted == []
