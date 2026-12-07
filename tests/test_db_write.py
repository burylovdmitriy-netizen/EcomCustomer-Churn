"""Режимы записи `src.db.write_df`: truncate/append и деградация в SQLite.

`truncate` нужен, чтобы не терять DDL из `sql/schema.sql` (`bigserial`, `CHECK`,
`UNIQUE`, индексы). В SQLite своей схемы нет — режим обязан деградировать до
`replace`, а не падать.
"""
from __future__ import annotations

import pandas as pd
import pytest
from src.db import is_sqlite, read_table, write_df

pytestmark = pytest.mark.skipif(not is_sqlite(), reason="проверяем локальный режим (SQLite)")


def _frame(rows: int) -> pd.DataFrame:
    return pd.DataFrame({"customer_id": range(1, rows + 1), "value": [1.5] * rows})


def test_truncate_degrades_to_replace_on_sqlite() -> None:
    """truncate без DDL не падает и заменяет таблицу целиком."""
    assert write_df(_frame(3), "cleaned", "write_probe", if_exists="truncate") == 3
    assert len(read_table("cleaned", "write_probe")) == 3

    assert write_df(_frame(2), "cleaned", "write_probe", if_exists="truncate") == 2
    assert len(read_table("cleaned", "write_probe")) == 2


def test_append_keeps_previous_rows() -> None:
    """append (нижняя ступень truncate в PostgreSQL) дописывает, а не заменяет."""
    write_df(_frame(2), "cleaned", "write_probe_append", if_exists="truncate")
    write_df(_frame(2), "cleaned", "write_probe_append", if_exists="append")
    assert len(read_table("cleaned", "write_probe_append")) == 4
