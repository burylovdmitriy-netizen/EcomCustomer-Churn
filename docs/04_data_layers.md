# 04. Данные: описание, очистка, слои, Feature Store, контракт стриминга

> Артефакты блоков 2.1, 2.2, 4.1, 4.2. DDL — в `sql/schema.sql`, функции — в `sql/layers.sql`.

## 1. Датасет

**UCI Online Retail** (Kaggle: `carrie1/ecommerce-data`, файл `data.csv`).

| Свойство | Значение |
|---|---|
| Строк | 541 909 |
| Колонок | 8 |
| Период | 2010-12-01 08:26 … 2011-12-09 12:50 |
| Уникальных клиентов с `CustomerID` | 4 372 |
| Стран | 38 |
| Объём файла | ~45 МБ CSV (кодировка `latin-1`, есть BOM — читать с `encoding="ISO-8859-1"`) |

Колонки и их смысл:

| Колонка | Тип | Описание | Особенности |
|---|---|---|---|
| `InvoiceNo` | str | номер счёта | префикс `C` = отмена (возврат) |
| `StockCode` | str | код товара | 5 цифр, иногда с буквой (`85123A`); есть служебные (`POST`, `M`, `BANK CHARGES`, `gift_0001_20`) |
| `Description` | str | наименование | ~1 454 пропуска |
| `Quantity` | int | количество | отрицательные значения = возврат |
| `InvoiceDate` | datetime | дата и время счёта | формат `%d.%m.%Y %H:%M` |
| `UnitPrice` | float | цена за единицу | нулевые и отрицательные значения |
| `CustomerID` | float | идентификатор клиента | 135 080 строк без ID (~24.9 %) |
| `Country` | str | страна | регистр/пробелы могут различаться |

## 2. Известные проблемы качества и как их решаем

| # | Проблема | Масштаб (ожидаемо) | Решение | Слой |
|---|---|---|---|---|
| 1 | Пропуск `CustomerID` (гостевые покупки) | ~135 тыс. строк | исключаем из обучения и фич | `cleaned` |
| 2 | Отмены (`InvoiceNo` начинается с `C`) | ~9 тыс. строк | выносим в `cleaned.returns`, считаем `cancel_share` | `cleaned` |
| 3 | Отрицательный `Quantity` (возвраты) | ~10 тыс. строк | выносим в `cleaned.returns`, считаем `return_share` | `cleaned` |
| 4 | Нулевая/отрицательная `UnitPrice` | ~2.5 тыс. строк | исключаем (бесплатные позиции, корректировки) | `cleaned` |
| 5 | Служебные `StockCode` (`POST`, `M`, `BANK CHARGES`, `DOT`, `CRUK`, `gift_*`) | ~4 тыс. строк | оставляем только `^[0-9]{5}[A-Z]?$` | `cleaned` |
| 6 | Пропуск `Description` | ~1.4 тыс. | заполняем `'unknown'`, не удаляем строку (деньги реальные) | `cleaned` |
| 7 | Полные дубли строк | ~5 тыс. | дедуп по `row_hash` (md5 от натурального ключа) | `cleaned` |
| 8 | Аномальные `Quantity` (тысячи единиц — оптовые) | десятки строк | **не удаляем** (это реальный B2B-клиент), но добавляем признак `is_wholesale` (max quantity > 1000) | `features` |
| 9 | Выбросы в `line_amount` | хвост распределения | winsorize на 99-м процентиле **при обучении**, в слоях оставляем как есть | `models` |
| 10 | Разный регистр/пробелы в `Country` | небольшое | `btrim` + `upper` | `cleaned` |

**Принцип:** «данные не удаляем без причины». Всё, что исключено, логируется в `audit.load_runs.details`
(сколько строк и по какой причине) — это отдельная таблица в отчёте «Data quality report».

## 3. Логические слои данных

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ raw        │ как в файле + loaded_at, без преобразований                    │
│            │ raw.invoices, raw.returns                                       │
├──────────────────────────────────────────────────────────────────────────────┤
│ cleaned    │ типизировано, дедуплицировано, разделено на продажи/возвраты    │
│            │ cleaned.invoices, cleaned.returns, cleaned.customers              │
├──────────────────────────────────────────────────────────────────────────────┤
│ features   │ point-in-time признаки на дату + метки (для ML)                 │
│            │ features.customer_snapshot, features.customer_labels,            │
│            │ features.customer_realtime (онлайн-обновление из Kafka)         │
├──────────────────────────────────────────────────────────────────────────────┤
│ enriched   │ данные после обогащения (скрапинг каталога + маппинг категорий) │
│            │ enriched.catalog_benchmark, enriched.sku_category,              │
│            │ enriched.customer_features                                      │
├──────────────────────────────────────────────────────────────────────────────┤
│ ml         │ реестр моделей и лог предсказаний                               │
│            │ ml.model_versions, ml.predictions                               │
├──────────────────────────────────────────────────────────────────────────────┤
│ audit      │ журнал запусков ETL (сколько прочитано/записано, ошибки)        │
│            │ audit.load_runs                                                 │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 3.1 Почему `raw` действительно «raw»
Загрузчик пишет CSV как есть (`COPY ... WITH (FORMAT csv, HEADER true)`), без кастов и фильтров.
Повторный запуск не должен дублировать данные: загрузчик обнуляет `raw` (`TRUNCATE`) либо
использует `ON CONFLICT` по `raw_id` — выбран вариант «TRUNCATE + COPY в одной транзакции»,
это проще и идемпотентнее для статичного файла.

### 3.2 Правила `cleaned`
Реализованы в `cleaned.fn_load_invoices()` / `cleaned.fn_load_returns()` (см. `sql/layers.sql`):

```
оставляем:  customer_id IS NOT NULL
            AND quantity > 0
            AND unit_price > 0
            AND invoice_date IS NOT NULL
            AND invoice_no NOT LIKE 'C%'
            AND btrim(stock_code) ~ '^[0-9]{5}[A-Za-z]?$'
дедуп:      UNIQUE (row_hash), где row_hash = md5(invoice_no|stock_code|quantity|invoice_date|unit_price|customer_id)
```

Возвраты/отмены попадают в `cleaned.returns` (`quantity < 0 OR invoice_no LIKE 'C%'`),
`refund_amount = abs(quantity * unit_price)` — нужны для признаков `return_share`, `cancel_share`.

## 4. Каталог признаков (`features.customer_snapshot`)

Все признаки считаются **строго до** `observation_date` (окна: `[observation_date - N; observation_date)`).

| # | Признак | Формула / окно | Тип | Зачем |
|---|---|---|---|---|
| 1 | `recency_days` | `observation_date - max(invoice_ts_date)` | int | сильнейший предиктор ухода |
| 2 | `tenure_days` | `observation_date - min(invoice_ts_date)` | int | зрелость клиента |
| 3 | `n_invoices_total` | число счетов за всю историю | int | лояльность |
| 4 | `n_invoices_30d` / `_90d` / `_180d` / `_365d` | число счетов в окне | int | динамика активности |
| 5 | `n_lines_90d` | число строк-позиций за 90 дней | int | интенсивность |
| 6 | `n_active_days_90d` | число уникальных дат покупок за 90 дней | int | регулярность |
| 7 | `revenue_total` | Σ `line_amount` | num | LTV-прокси |
| 8 | `revenue_90d`, `revenue_365d` | Σ `line_amount` в окне | num | текущая ценность |
| 9 | `avg_order_value_90d` | `revenue_90d / n_invoices_90d` | num | средний чек |
| 10 | `avg_line_amount_90d` | средняя стоимость позиции | num | структура корзины |
| 11 | `avg_basket_lines_90d` | среднее число позиций в счёте | num | глубина корзины |
| 12 | `max_invoice_amount` | максимум по счетам | num | крупные закупки |
| 13 | `n_unique_skus_90d` | `count(distinct stock_code)` за 90 дней | int | широта интересов |
| 14 | `return_share` | Σ refund / (Σ revenue_365d + Σ refund) | num | недовольство/проблемность |
| 15 | `cancel_share` | отмены / (счета + отмены) за 365 дней | num | трение в покупке |
| 16 | `avg_days_between_orders` | средний интервал между счетами | num | «привычный ритм» |
| 17 | `orders_growth_30d` | `n_invoices_30d / max(n_invoices_prev30d, 1)` | num | ускорение/замедление |
| 18 | `revenue_trend_90d` | `revenue_90d / max(revenue_prev90d, 1)` | num | тренд трат |
| 19 | `is_new_customer` | tenure < 90 дней | bool | «новички» уходят иначе |
| 20 | `is_wholesale` | max(quantity) > 1000 | bool | оптовые клиенты ведут себя иначе |
| 21 | `is_uk` | `country = 'United Kingdom'` | bool | 91 % выручки — UK |
| 22 | `country` | категориальный | cat | география |
| 23 | `market_price_gap` | среднее `unit_price / median_price(category)` | num | обогащение из скрапинга |
| 24 | `top_category_share` | доля трат в топ-категории клиента | num | концентрация интересов |
| 25 | `categories_diversity` | число разных категорий / число позиций | num | разнообразие |
| 26 | `orders_last_7d`, `revenue_last_7d` | окно 7 дней (онлайн-фичи) | num | свежесть сигнала (H3) |

**Целевая переменная:** `is_churned` (`features.customer_labels`).
**Не входит в X:** `customer_id`, `observation_date`, `built_at`, `label_window_end`, `days_to_next_purchase`.

## 5. Feature Store

### 5.1 Offline (PostgreSQL)
- Хранилище: `features.customer_snapshot` (PK `customer_id, observation_date`) + `enriched.customer_features`.
- **Point-in-time корректность:** снапшот — уже «замороженное» состояние на дату, поэтому обучающая
  выборка берётся как `WHERE observation_date = '2011-06-01'` без временных join'ов → утечка
  структурно невозможна. История — `features.fn_backfill('2011-03-01','2011-09-01',30,90)`.
- Исторические данные заполняются SQL-функциями (`fn_build_customer_snapshot`, `fn_build_labels`,
  `fn_backfill`) — это требование Блока 4.1 «SQL-функции для заполнения исторических данных».
- Витрина для ML: `SELECT * FROM features.ml_training_set WHERE observation_date = :cutoff`.

### 5.2 Online (Redis)
- Ключ: `fs:cust:{customer_id}` (hash), TTL `REDIS_TTL_SECONDS` (30 дней).
- Поля: все числовые признаки + `observation_date`, `materialized_at`.
- Материализация: `python -m src.feature_store.materialize --observation-date 2011-09-01`
  (`HSET` + `EXPIRE` батчами по 1 000 через pipeline), идемпотентно.
- В online-хранилище активна ровно одна дата наблюдения: при материализации ключи,
  у которых `observation_date` отличается от целевой, удаляются (`purge_other_dates`,
  в отчёте — `purged_keys`). Хэши consumer'а без `observation_date` (только `rt_*`) не трогаются.
- Чтение: `src/feature_store/online.py::get_online_features(customer_id)`; при промахе — fallback
  на файловый кэш (локальный режим) или `features.customer_snapshot` из Postgres (последняя дата).
- Хэш, в котором есть только `rt_*`-поля (зеркало consumer'а, записанное до материализации),
  готовым не считается: чтение уходит в кэш/БД, иначе модель получила бы нули вместо профиля.
- **Feature parity test** (`tests/test_feature_parity.py`): 200 случайных клиентов сравниваются
  offline vs online, допуск `1e-6`. Без этого в проде возникает train/serve skew.

### 5.3 Обогащение через веб-скрапинг (Блок 4.1)
- Источник: `https://books.toscrape.com/` — легальная «песочница» с каталогом (1 000 товаров,
  50 категорий, цены в GBP). Парсим: название, категория, цена, рейтинг.
- `src/scraping/catalog_scraper.py` → `data/scraped/books_catalog.csv`; учитываем `robots.txt`,
  задержка между запросами 0.5 с, `requests.Session`, retry (3 попытки, backoff), лимит страниц.
- `src/scraping/category_mapper.py` → маппинг `StockCode` → категория: TF-IDF по `Description`,
  косинусная близость к названию категории, порог 0.15, иначе `unknown`.
  Результат → `enriched.sku_category` (с `mapping_confidence`).
- `enriched.fn_build_customer_enrichment(date)` → `market_price_gap`, `top_category_share`,
  `categories_diversity` по клиенту: сравнение цены покупки с медианой по категории.
- **Ограничение (обязательно указать в отчёте):** каталог книжного магазина ≠ каталог исходного
  ритейлера, поэтому признак — иллюстрация механики обогащения, а не production-фича. В проде
  источник заменяется на фид товаров ритейлера (интерфейс тот же: `category → price stats`).

## 6. Контракт стриминга (Kafka)

### 6.1 Топики

| Топик | Партиции | Ключ | Назначение | Retention |
|---|---|---|---|---|
| `retail.invoices.v1` | 3 | `customer_id` | события продаж | 7 дней |
| `retail.invoices.dlq` | 1 | `customer_id` | события, которые не удалось обработать | 30 дней |
| `retail.churn.alerts.v1` | 1 | `customer_id` | алерты «риск высокий» для CRM | 7 дней |

### 6.2 Схема события `InvoiceEvent` (JSON, `v1`)

```json
{
  "event_id": "b1f0c7a1e5d34b0fa3c1e9b9b0a1c2d3",
  "event_type": "invoice.created",
  "event_version": 1,
  "occurred_at": "2011-09-15T10:22:00Z",
  "ingested_at": "2026-02-12T08:00:01Z",
  "customer_id": 13085,
  "invoice_no": "536370",
  "stock_code": "22492",
  "description": "MINI PAINT SET VINTAGE",
  "quantity": 24,
  "unit_price": 0.65,
  "line_amount": 15.60,
  "country": "United Kingdom",
  "source": "postgres.cleaned.invoices"
}
```

- `event_id = md5(invoice_no|stock_code|quantity|unit_price|occurred_at|customer_id)` — ключ идемпотентности.
- **Producer:** `acks=all`, `enable.idempotence=true`, `retries=5`, `linger.ms=20`,
  `compression=snappy`; при ошибке отправки — повтор с backoff, счётчик в лог.
- **Consumer:** `enable.auto.commit=false`, `isolation.level=read_committed`, `max.poll.records=500`.
  Порядок обработки одного сообщения:
  1. `BEGIN` в Postgres → upsert `features.customer_realtime` (защита от дублей по `event_id`);
  2. `HSET fs:cust:{id}` в Redis (счётчики и суммы за 7/30/90 дней);
  3. `COMMIT`;
  4. только теперь `consumer.commit(message, asynchronous=False)`.
  При исключении: сообщение в DLQ → `commit` → инкремент метрики `consumer_errors_total`.
- **Масштабирование:** 3 экземпляра consumer'а = 3 партиции. Ключ `customer_id` гарантирует, что
  события одного клиента попадают в одну партицию → корректная агрегация без гонок.

### 6.3 Чем доказываем работу стриминга (для отчёта)
1. `kafka-ui` → топик `retail.invoices.v1` → сообщения видны, ключ = `customer_id`.
2. `docker compose stop kafka` → producer пишет ошибки в лог, API продолжает отвечать (NFR-3).
3. `docker kill -s SIGKILL churn-consumer` во время обработки → после рестарта нет пропусков
   (сверка `count(*)` в `features.customer_realtime` до/после) и нет дублей (по `event_id`).
4. Скриншоты для отчёта: топик с сообщениями, консоль consumer'а, 3 инстанса в consumer group.

## 7. Контроль качества данных (data quality checks)

Запускаются в конце ETL (`python -m src.data.validate`), при нарушении — ненулевой код возврата.

| Проверка | Ожидание |
|---|---|
| `raw.invoices` не пуста | 541 909 строк |
| доля строк без `customer_id` в raw | 0.20–0.30 |
| доля отмен в raw | 0.015–0.030 |
| `cleaned.invoices` строк | 380 000–420 000 (после фильтров) |
| дубликаты в `cleaned.invoices` по `row_hash` | 0 |
| доля оттока в снапшоте | 0.30–0.65 |
| число клиентов в снапшоте | > 3 000 |
| пропуски в `recency_days`, `n_invoices_90d` | 0 |
| `label_window_end = observation_date + 90` | 100 % строк |
| Redis vs Postgres (parity) | 0 расхождений из 200 |

## 8. Критерии приёмки Блоков 2 и 4

- [x] Данные загружены в `raw` без преобразований, объём залогирован (`audit.load_runs`).
- [x] Правила очистки описаны и воспроизводимы (SQL-функции, а не ручные шаги в ноутбуке).
- [x] Слои `raw → cleaned → features → enriched` разделены, у каждого своя ответственность.
- [x] Feature Store имеет offline и online части, есть parity-тест и point-in-time доступ.
- [x] Исторические фичи заполняются SQL-функцией `features.fn_backfill`.
- [x] Kafka-контракт описан: топики, ключи, схема события, семантика доставки, DLQ, коммит оффсета.


