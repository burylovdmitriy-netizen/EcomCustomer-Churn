# 07. Локальный режим без Docker (SQLite + файловый кэш)

> Нужен, когда Docker Desktop недоступен, а пайплайн и сервис надо показать
> целиком: те же модули, те же таблицы, те же контракты API.

## 1. Чем локальный режим отличается от Docker-режима

| Компонент | Docker-режим (`docker-compose.yml`) | Локальный режим |
|---|---|---|
| Хранилище | PostgreSQL 16, схемы `raw/cleaned/features/enriched/ml/audit` | SQLite `data/local.db`, схемы эмулируются префиксом: `cleaned.invoices` → `cleaned__invoices` |
| Online feature store | Redis `fs:cust:{id}` с TTL 30 дней | файл `data/processed/feature_cache.json` (+ Redis, если он всё-таки поднят) |
| Стриминг | Kafka 3 партиции, consumer group | `streaming/local_bus.py` (файловый журнал) — тот же контракт события |
| Переключение | задан `DATABASE_URL` / поднят Redis / Kafka | `DATABASE_URL` пуст → SQLite автоматически |

Код один и тот же: `src/db.py` подменяет имя таблицы и тип JSON-параметра,
`src/feature_store/online.py` деградирует Redis → файл → БД.

## 2. Быстрый старт (5 команд)

```powershell
# 0) зависимости (один раз)
python -m pip install -r requirements.txt

# 1) данные: UCI Online Retail -> data/raw/data.csv (541 909 строк)
python -m scripts.download_data

# 2) слои raw -> cleaned -> features (бэкфилл 5 дат + тестовая)
python -m src.data.load_raw
python -m src.data.etl --step clean
python -m src.data.etl --step features --skip-validate
python -m src.data.validate          # data quality report

# 3) модель: 3 кандидата, time-based валидация, реестр
python -m src.models.train

# 4) online-признаки в кэш (аналог materialize в Redis)
python -m src.feature_store.materialize --observation-date 2011-09-01

# 5) сервис + демонстрация
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
python -m scripts.demo
```

Если `data/raw/data.csv` уже есть, шаг 1 можно пропустить — загрузчик
перезапишет `raw.invoices` (TRUNCATE + вставка, идемпотентно).

## 3. Что происходит на каждом шаге

| Шаг | Что делает | Куда пишет | Аудит |
|---|---|---|---|
| `scripts.download_data` | качает `online+retail.zip` с UCI, распаковывает xlsx, конвертирует в CSV (latin-1) | `data/raw/data.csv` | — |
| `src.data.load_raw` | читает файл как есть, приводит имена колонок к канону | `raw.invoices` | `audit.load_runs` (stage `raw.load`) |
| `src.data.etl --step clean` | делит на продажи/возвраты, дедуп по `row_hash`, справочник клиентов | `cleaned.invoices`, `cleaned.returns`, `cleaned.customers` | stage `etl.clean` + счетчики отбраковки |
| `src.data.etl --step features` | point-in-time снапшоты (бэкфилл каждые 30 дней) + метки + витрина | `features.customer_snapshot/labels/ml_training_set` | stage `features.*` |
| `src.models.train` | кандидаты, валидация на последней обучающей дате, порог, тест на 2011-09-01 | `models/*.joblib`, `ml.model_versions`, `reports/*` | — |
| `src.feature_store.materialize` | снапшот → online-хранилище (Redis `fs:cust:{id}` с TTL либо файловый кэш) | Redis / `data/processed/feature_cache.json` | stage `feature_store.materialize` |
| `streaming.consumer` (Docker) | Kafka → realtime-агрегаты: дедуп по `event_id`, upsert, зеркало в Redis `rt_*` | `features.customer_realtime`, `features.processed_events`, Redis | JSON-логи с `event_id` |
| `api.main` | FastAPI: `/predict`, `/predict/batch`, `/metrics` | `ml.predictions` | JSON-логи с `request_id` |

`load_raw`, `etl --step clean` и `etl --step features` пишут слои в режиме
`write_df(..., if_exists="truncate")`: в PostgreSQL это `TRUNCATE` + `INSERT` в таблицу,
созданную `sql/schema.sql`, поэтому сохраняются `bigserial` (`raw_id`, `invoice_id`,
`return_id`), `CHECK`, `UNIQUE (row_hash)`, PK и индексы. В SQLite DDL нет — таблицу
создаёт pandas, режим автоматически деградирует до `replace`.

Витрина `features.ml_training_set` в PostgreSQL — `VIEW` (`sql/schema.sql`), поэтому
стадия `features` в неё не пишет (pandas смог бы только уронить view): она считает строки
и отдаёт `target: "view"`. В SQLite витрины нет — создаётся таблица.

## 4. Проверка работоспособности

```powershell
curl http://127.0.0.1:8000/health
curl -X POST http://127.0.0.1:8000/predict -H "Content-Type: application/json" ^
     -d '{\"customer_id\": 13085, \"explain\": true}'
```

Ожидаемый ответ `/predict`: `churn_probability`, `threshold`, `predicted_label`,
`segment` (`critical/high/medium/low`), `top_features` (топ-5 вкладов),
`feature_source` (`redis` | `cache` | `db`).

`python -m scripts.demo` делает это автоматически: health → model → 6 клиентов
(крайние по recency) → батч → замер p50/p95 → журнал `ml.predictions`,
результат сохраняется в `reports/demo_report.json`.

### 4.1. Фактический прогон (2026-12-03, эта машина)

| Проверка | Результат |
|---|---|
| `/health` | `status=ok`, `model_version=logreg_20261203T0834`, `feature_store=local-cache` |
| `/model` | PR-AUC 0.6444 · ROC-AUC 0.7457 · precision 0.6432 · recall 0.5897 · lift@10 % 1.583, порог 0.6033 |
| `/predict` (6 клиентов) | вероятности 0.011 … 0.801, сегменты `critical/high/low`, у каждого 5 факторов с вкладом |
| `/predict/batch` (18 клиентов) | 18 оценено, 0 промахов кэша, 49.5 мс (2.75 мс/клиент) |
| SLA | p50 34.7 мс · p95 80.1 мс · max 158.3 мс при 60 последовательных запросах (цель p95 < 100 мс) |
| Журнал | `ml.predictions` пополняется, `/predictions/recent` отдаёт последние записи |

Пример объяснения (`customer_id=17968`, вероятность 0.800):

| Признак | Значение | Вклад | Направление |
|---|---|---|---|
| `recency_ratio` | 273.0 | +1.03 | риск ↑ |
| `tenure_days` | 273.0 | −0.89 | риск ↓ |
| `recency_days` | 273.0 | +0.87 | риск ↑ |
| `is_new_customer` | 0.0 | −0.19 | риск ↓ |
| `avg_order_value_90d` | 0.0 | +0.19 | риск ↑ |

Данные витрины: 7 дат наблюдения (2011-03-01 … 2011-09-01), 1 680 → 3 314 клиентов,
доля оттока 0.433 … 0.508.

## 5. Стриминг без Kafka (файловая шина)

Логика producer/consumer та же, что в Docker: меняется только транспорт —
`streaming/local_bus.py` (журнал `data/processed/local_bus/<topic>.jsonl` + файл
оффсета `<group>.<topic>.offset.json`, семантика at-least-once).

```powershell
python -m streaming.producer --limit 500 --local          # события в журнал
python -m streaming.consumer --local --max-messages 500    # применить их
python -m streaming.consumer --local                       # повторный прогон: всё в duplicates
```

Что проверяется в этом режиме:

- `event_id` детерминирован → повторная публикация тех же строк даёт `duplicates = 500`
  и не меняет `features.customer_realtime` (NFR-4);
- окна 7/30/90 дней считаются на дату события (`occurred_at`), поэтому агрегаты
  ненулевые и совпадают с offline-снапшотом на ту же дату; срез можно зафиксировать
  флагом `--as-of 2011-12-10`;
- битое сообщение (невалидный JSON) уезжает в `retail.invoices.dlq` журнала, а цикл
  продолжает работу.

Сбросить журнал перед демонстрацией:
`Remove-Item data\processed\local_bus\* -Force` (или `LocalBus().reset()`).

## 6. Тесты

```powershell
python -m pytest -q --no-cov          # быстрый прогон (локальный режим)
python -m pytest -q                   # с покрытием (порог 60 % из pyproject.toml)
```

Факт: **67 тестов: 64 зелёных, 3 пропущено, покрытие 73.5 %** (пропускаются parity-тесты:
в тестовой SQLite нет витрины `features.customer_snapshot`). Сквозной тест
`tests/test_local_pipeline.py` (маркер `slow`) прогоняет на синтетическом CSV весь
путь `raw → cleaned → features → validate → materialize → online` и проверяет
parity offline/online на допуск `1e-6` — это локальный аналог
`tests/test_feature_parity.py` (он требует настоящего Redis).

Тесты используют временную SQLite (`tests/conftest.py` подставляет
`DATABASE_URL`), поэтому рабочую `data/local.db` не портят.

## 7. Ограничения локального режима (обязательно указать в отчёте)

1. **Нет настоящего Redis** — TTL, HSET, pipeline и конкурентный доступ не
   проверяются; вместо них файловый кэш. Парити-тест (`tests/test_feature_parity.py`)
   имеет смысл только с Redis.
2. **Нет Kafka** — семантика `at-least-once`, DLQ, коммит оффсетов и партиции
   не воспроизводятся; логика consumer'а проверяется на файловом журнале.
3. **SQLite не PostgreSQL** — нет `jsonb`-индексов, оконных функций в SQL-функциях
   `features.fn_*` (математика перенесена в pandas) и параллельной записи.
   Таблицы слоёв создаёт pandas, поэтому surrogate-ключи (`raw_id`, `invoice_id`,
   `return_id`) и индексы из `sql/schema.sql` в SQLite отсутствуют — producer
   сортирует строки по натуральному ключу, а не по `invoice_id`.
4. **Производительность** замеряется на одном процессе uvicorn без gunicorn-воркеров.

## 8. Переключение на Docker-режим

```powershell
docker compose up -d postgres redis kafka kafka-ui
Copy-Item .env.example .env       # DATABASE_URL не задан -> соберётся из POSTGRES_*
.\scripts\init_db.ps1             # применяет sql/schema.sql + sql/layers.sql
python -m src.data.load_raw
python -m src.data.etl --step all
python -m src.models.train
python -m src.feature_store.materialize --observation-date 2011-09-01
docker compose up -d api
```

В Docker-режиме `src/db.py` сам определит диалект `postgresql` и будет
использовать схемы и `jsonb` как описано в `docs/04_data_layers.md`.

### 8.1. Порт 5432 занят службой PostgreSQL Windows

Если на хосте уже работает служба `postgresql-x64-*`, порт `localhost:5432` принадлежит
ей, и контейнер надо публиковать на другом порту:

```powershell
# .env
POSTGRES_PORT=5433
DATABASE_URL=postgresql+psycopg://churn:churn@localhost:5433/churn
```

Внутри compose-сети всегда используется `postgres:5432` (см. `deployment/docker-compose.app.yml`),
поэтому API/producer/consumer в контейнерах об этом конфликте ничего не знают.
Проверка: `docker exec churn-postgres psql -U churn -d churn -c "select count(*) from cleaned.invoices"`.

### 8.2. Пустая база после `docker compose down -v`

Скрипты `sql/schema.sql` и `sql/layers.sql` монтируются в `/docker-entrypoint-initdb.d`
и применяются только на **пустом** томе. Если том сохранился, а таблицы удалены
вручную, примените DDL повторно:

```powershell
Get-Content -Raw sql\schema.sql | docker exec -i churn-postgres psql -U churn -d churn -v ON_ERROR_STOP=1
Get-Content -Raw sql\layers.sql | docker exec -i churn-postgres psql -U churn -d churn -v ON_ERROR_STOP=1
```

