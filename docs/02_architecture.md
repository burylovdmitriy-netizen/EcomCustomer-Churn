# 02. Архитектура решения (Блок 1.2)

> Артефакт блока 1.2 «Проектирование архитектуры решения» (5 баллов).
> Диаграммы для отчёта (генерируются `python -m scripts.render_diagrams`):
> `docs/architecture.png` — компоненты по контурам (batch / online / streaming),
> `docs/logic_flow.png` — логика обработки (batch → streaming → online).

### Резервная ASCII-версия (для вставки в PDF без Mermaid)

```
[CSV Online Retail] --COPY--> (raw) --SQL--> (cleaned) --SQL--> (features) --+--> [train/notebooks] --> [model.joblib]
[books.toscrape.com] --scrape--> (enriched.catalog_benchmark) --------------+                  |
                                                                                               v
[CRM] <--REST-- [FastAPI] <--features-- (Redis online) <--materialize-- (features, offline)  [SHAP]
                    |                          ^
                    |--log--> (ml.predictions)|--update-- [Consumer group] <-- [Kafka] <-- [Producer] <-- (cleaned)
[Prometheus] <--/metrics--+
```

## 1. Компоненты и их ответственность

| # | Компонент | Ответственность | Технология |
|---|---|---|---|
| 1 | Загрузчик | доставка CSV в `raw` без преобразований, логирование объёма | Python, psycopg `COPY` |
| 2 | ETL | идемпотентное заполнение `cleaned` / `features` / `enriched`, backfill истории | SQL-функции (`sql/layers.sql`) + Python-оркестратор |
| 3 | Скрапер | сбор цен по категориям каталога, запись CSV в `data/scraped` | requests + BeautifulSoup (rate-limit, retry) |
| 4 | Маппер категорий | сопоставление `StockCode` ↔ категория каталога по описанию | scikit-learn (TF-IDF + косинус) |
| 5 | Feature Store (offline) | исторические снапшоты и метки, point-in-time доступ | PostgreSQL |
| 6 | Feature Store (online) | низколатентное чтение фич по клиенту | Redis (hash + TTL 30 дней) |
| 7 | Обучение | обучение, CV, подбор гиперпараметров, версионирование | scikit-learn, LightGBM, CatBoost, Optuna |
| 8 | Оценка | метрики на out-of-time, калибровка, выбор порога, SHAP-отчёт | scikit-learn, shap |
| 9 | Реестр моделей | версии, метрики, порог, путь к артефакту, активная версия | `ml.model_versions` |
| 10 | API | онлайн- и пакетный скоринг, объяснения, health, метрики | FastAPI + Pydantic v2 |
| 11 | Producer | публикация транзакционных событий с гарантией доставки | confluent-kafka |
| 12 | Consumer | пересчёт онлайн-фич, запись в Redis/Postgres, ручной коммит оффсета | confluent-kafka |
| 13 | Мониторинг | метрики API, логи предсказаний, отчёт по дрейфу | Prometheus, JSON-логи, Evidently |
| 14 | Оркестрация | единая среда запуска всех компонентов | Docker Compose |

## 2. Технологический стек и обоснование

| Слой | Выбор | Почему именно так | Альтернатива |
|---|---|---|---|
| DWH | PostgreSQL 16 | ACID, оконные функции для RFM, схемы = логические слои | ClickHouse (быстрее на 100M+, избыточен на 541k строк) |
| Online store | Redis 7 | < 1 мс чтение, TTL из коробки, простая материализация хешей | DynamoDB (нужен AWS) |
| Шина событий | Kafka 3.9 (KRaft) | группы консьюмеров, ручной коммит оффсета, DLQ — ровно требования Блока 4.2 | Pulsar (durable subscriptions) |
| API | FastAPI + Pydantic v2 | валидация из коробки, OpenAPI, async | Flask (нет валидации) |
| Модели | LightGBM / CatBoost + LogReg baseline | табличные данные, малая latency, работа с пропусками | XGBoost, нейросети (избыточны) |
| Подбор | Optuna (TPE) | быстрее random/grid при 30–50 триалах | Hyperopt |
| Объяснения | SHAP TreeExplainer | точные вклады для деревьев, < 5 мс на объект | LIME (нестабилен) |
| Тесты | pytest + httpx + pytest-cov | стандарт, покрытие считает сам | unittest |
| Запуск | Docker Compose | требование Блока 5.2, воспроизводимость | Kubernetes (избыточен) |

## 3. Ключевые архитектурные решения (ADR)

**ADR-1. Снапшоты вместо «одной строки на клиента».**
Рассматривал агрегацию всей истории в одну строку на клиента. Отказались: такой подход
не позволяет делать out-of-time валидацию и неизбежно тянет будущее в признаки.
Решение: `features.customer_snapshot` с ключом `(customer_id, observation_date)` — одна и та же
логика работает и для обучения на нескольких снапшотах, и для инференса.

**ADR-2. Признаки считаются в SQL, а не в pandas.**
Плюс: единый источник истины для обучения и онлайна (нет train/serve skew), переиспользование
в Feature Store и в consumer. Минус: сложная логика (TF-IDF-маппинг категорий) остаётся в Python —
она вынесена в отдельный `enriched`-слой, который читается SQL-ем.

**ADR-3. Kafka, а не Pulsar.**
Kafka выбрана из-за UI (`kafka-ui`) для демонстрации на защите,
простого ручного коммита оффсета (`enable.auto.commit=false`) и DLQ через отдельный топик.
Ограничение: at-least-once → идемпотентность на стороне consumer'а по `event_id`.

**ADR-4. Redis, а не вторая таблица в PostgreSQL.**
Онлайн-чтение должно быть < 5 мс; join по историческим снапшотам в Postgres даёт 10–40 мс
и деградирует с ростом объёма. Redis хранит уже материализованный вектор фич клиента.

**ADR-5. Один активный артефакт модели.**
Флаг `ml.model_versions.is_active` — единственный источник истины о том, какую модель грузит API
при старте. Это даёт «чемпион/челленджер» и мгновенный откат без пересборки образа.

## 4. Сценарии работы (потоки)

### 5.1 Batch-ETL (обучение)
1. `scripts/download_data.ps1` → `data/raw/data.csv`.
2. `src/data/load_raw.py` → `raw.invoices` (COPY, лог в `audit.load_runs`).
3. `cleaned.fn_load_invoices()` + `cleaned.fn_load_returns()` + `cleaned.fn_refresh_customers()`.
4. `features.fn_backfill('2011-03-01','2011-09-01', 30, 90)` — история снапшотов.
5. `catalog_scraper.py` → `enriched.catalog_benchmark`; `category_mapper.py` → `enriched.sku_category`.
6. `enriched.fn_build_customer_enrichment('2011-06-01')` и `('2011-09-01')`.
7. `src/models/train.py` → артефакт + запись в `ml.model_versions`.

### 4.2 Online-скоринг (production path)
1. `src/feature_store/materialize.py` материализует последний снапшот в Redis.
2. `POST /predict` → API берёт модель (загружена при старте) и фичи из Redis
   (fallback: `features.fn_get_online_payload` при промахе кэша).
3. Считаются `churn_probability`, порог, `top_features` (SHAP).
4. Запись в `ml.predictions` (асинхронно) + метрики в `/metrics`.
5. Ответ CRM: `customer_id`, `churn_probability`, `segment` (high/medium/low), `reason_codes`.

### 4.3 Streaming (обновление онлайн-фич)
1. Producer читает `cleaned.invoices` пачками, публикует в `retail.invoices.v1`
   (key = `customer_id`, `acks=all`, `enable.idempotence=true`, retry с backoff).
2. Consumer (group `churn-feature-updater`, 3 инстанса = 3 партиции) обновляет скользящие
   показатели клиента: `HSET fs:cust:{id}` в Redis + upsert в `features.customer_realtime`.
3. Оффсет коммитится **только после** успешной записи; при исключении событие уходит в
   `retail.invoices.dlq`, оффсет коммитится, ошибка логируется.

### 4.4 Скрапинг (обогащение)
`books.toscrape.com` → категории и цены → `data/scraped/books_catalog.csv` →
`enriched.catalog_benchmark` (медиана, p25, p75 по категории) →
`enriched.sku_category` (TF-IDF-маппинг описаний) → `enriched.customer_features.market_price_gap`.

## 5. Нефункциональные свойства архитектуры

| Свойство | Как обеспечено |
|---|---|
| Латентность < 100 мс | Redis вместо join, модель в памяти, SHAP только для топ-5 признаков |
| Деградация без Kafka | API не обращается к Kafka в пути запроса |
| Идемпотентность | `row_hash` в `cleaned`, `event_id` в consumer, `UNIQUE`-ограничения |
| Воспроизводимость | фиксированные теги образов, seeds, `model_environment.txt` |
| Наблюдаемость | `/metrics`, `ml.predictions`, `audit.load_runs`, JSON-логи |
| Безопасность | `.env`, отсутствие PII, валидация входа, non-root user в образе |


