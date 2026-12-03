# 02. Архитектура решения (Блок 1.2)

> Артефакт блока 1.2 «Проектирование архитектуры решения» (5 баллов).
> Диаграммы для отчёта генерируются скриптом: `docs/architecture.png` (компоненты)
> и `docs/logic_flow.png` (блок-схема логики) — см. §8.

## 1. Архитектурная диаграмма

```mermaid
flowchart LR
    subgraph SRC["Источники данных"]
        CSV["UCI Online Retail<br/>data.csv (541 909 строк)"]
        WEB["books.toscrape.com<br/>(каталог: категория, цена)"]
        EVT["Поток событий<br/>invoice.created"]
    end

    subgraph BATCH["Batch-контур (ETL)"]
        LOADER["src/data/load_raw.py<br/>COPY → raw"]
        ETL["src/data/etl.py<br/>cleaned → features → enriched"]
        SCRAPE["src/scraping/catalog_scraper.py"]
        MAPPER["src/scraping/category_mapper.py"]
    end

    subgraph DWH["PostgreSQL 16 — DWH + Feature Store (offline)"]
        RAW[("raw.invoices / raw.returns")]
        CLEAN[("cleaned.invoices / returns / customers")]
        FEAT[("features.customer_snapshot<br/>features.customer_labels")]
        ENR[("enriched.catalog_benchmark<br/>enriched.sku_category<br/>enriched.customer_features")]
        AUD[("audit.load_runs")]
        MLT[("ml.model_versions<br/>ml.predictions")]
    end

    subgraph MLP["ML-контур"]
        NB["notebooks 01–04<br/>EDA / baseline / эксперименты"]
        TRAIN["src/models/train.py<br/>Optuna + CV"]
        EVAL["src/models/evaluate.py<br/>метрики, калибровка, threshold"]
        ART[["models/*.joblib<br/>model_meta.json"]]
        MON["Мониторинг качества<br/>PSI / drift report"]
    end

    subgraph ONLINE["Online-контур"]
        MAT["src/feature_store/materialize.py<br/>offline → online"]
        REDIS[("Redis 7<br/>fs:cust:{id} (TTL 30d)")]
        API["FastAPI<br/>/predict /predict/batch<br/>/features /model/info<br/>/health /metrics"]
        SHAP["SHAP explainer<br/>top-K reason codes"]
        CRM["CRM / retention-кампания"]
    end

    subgraph STREAM["Streaming-контур"]
        PROD["producer.py<br/>acks=all, idempotence"]
        KAFKA[["Kafka 3.9 KRaft<br/>retail.invoices.v1 (3 partitions)<br/>retail.invoices.dlq"]]
        CONS["consumer.py<br/>group: churn-feature-updater<br/>commit после записи"]
    end

    CSV --> LOADER --> RAW --> ETL
    WEB --> SCRAPE --> ENR
    MAPPER --> ENR
    ETL --> CLEAN --> FEAT --> ENR
    ETL --> AUD
    FEAT --> NB --> TRAIN --> EVAL --> ART
    EVAL --> MLT
    FEAT --> MAT --> REDIS
    ART --> API
    REDIS --> API
    API --> SHAP --> API
    API --> CRM
    API --> MLT
    API --> MON
    RAW --> PROD --> KAFKA --> CONS
    CONS --> FEAT
    CONS --> REDIS
    KAFKA -->|ошибка обработки| KAFKA
    EVT --> PROD
```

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

## 2. Компоненты и их ответственность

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

## 3. Технологический стек и обоснование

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

## 4. Ключевые архитектурные решения (ADR)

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
Требование допускает оба. Kafka выбрана из-за UI (`kafka-ui`) для демонстрации на защите,
простого ручного коммита оффсета (`enable.auto.commit=false`) и DLQ через отдельный топик.
Ограничение: at-least-once → идемпотентность на стороне consumer'а по `event_id`.

**ADR-4. Redis, а не вторая таблица в PostgreSQL.**
Онлайн-чтение должно быть < 5 мс; join по историческим снапшотам в Postgres даёт 10–40 мс
и деградирует с ростом объёма. Redis хранит уже материализованный вектор фич клиента.

**ADR-5. Один активный артефакт модели.**
Флаг `ml.model_versions.is_active` — единственный источник истины о том, какую модель грузит API
при старте. Это даёт «чемпион/челленджер» и мгновенный откат без пересборки образа.

## 5. Сценарии работы (потоки)

### 5.1 Batch-ETL (обучение)
1. `scripts/download_data.ps1` → `data/raw/data.csv`.
2. `src/data/load_raw.py` → `raw.invoices` (COPY, лог в `audit.load_runs`).
3. `cleaned.fn_load_invoices()` + `cleaned.fn_load_returns()` + `cleaned.fn_refresh_customers()`.
4. `features.fn_backfill('2011-03-01','2011-09-01', 30, 90)` — история снапшотов.
5. `catalog_scraper.py` → `enriched.catalog_benchmark`; `category_mapper.py` → `enriched.sku_category`.
6. `enriched.fn_build_customer_enrichment('2011-06-01')` и `('2011-09-01')`.
7. `src/models/train.py` → артефакт + запись в `ml.model_versions`.

### 5.2 Online-скоринг (production path)
1. `src/feature_store/materialize.py` материализует последний снапшот в Redis.
2. `POST /predict` → API берёт модель (загружена при старте) и фичи из Redis
   (fallback: `features.fn_get_online_payload` при промахе кэша).
3. Считаются `churn_probability`, порог, `top_features` (SHAP).
4. Запись в `ml.predictions` (асинхронно) + метрики в `/metrics`.
5. Ответ CRM: `customer_id`, `churn_probability`, `segment` (high/medium/low), `reason_codes`.

### 5.3 Streaming (обновление онлайн-фич)
1. Producer читает `cleaned.invoices` пачками, публикует в `retail.invoices.v1`
   (key = `customer_id`, `acks=all`, `enable.idempotence=true`, retry с backoff).
2. Consumer (group `churn-feature-updater`, 3 инстанса = 3 партиции) обновляет скользящие
   показатели клиента: `HSET fs:cust:{id}` в Redis + upsert в `features.customer_realtime`.
3. Оффсет коммитится **только после** успешной записи; при исключении событие уходит в
   `retail.invoices.dlq`, оффсет коммитится, ошибка логируется.

### 5.4 Скрапинг (обогащение)
`books.toscrape.com` → категории и цены → `data/scraped/books_catalog.csv` →
`enriched.catalog_benchmark` (медиана, p25, p75 по категории) →
`enriched.sku_category` (TF-IDF-маппинг описаний) → `enriched.customer_features.market_price_gap`.

## 6. Нефункциональные свойства архитектуры

| Свойство | Как обеспечено |
|---|---|
| Латентность < 100 мс | Redis вместо join, модель в памяти, SHAP только для топ-5 признаков |
| Деградация без Kafka | API не обращается к Kafka в пути запроса |
| Идемпотентность | `row_hash` в `cleaned`, `event_id` в consumer, `UNIQUE`-ограничения |
| Воспроизводимость | фиксированные теги образов, seeds, `model_environment.txt` |
| Наблюдаемость | `/metrics`, `ml.predictions`, `audit.load_runs`, JSON-логи |
| Безопасность | `.env`, отсутствие PII, валидация входа, non-root user в образе |

## 7. Диаграмма развёртывания

```
Windows-хост: D:\final project
└── Docker Engine (Docker Desktop)
    └── network: churn-radar (bridge)
        ├── churn-postgres  :5432 -> host 5432   (volume pgdata)
        ├── churn-redis     :6379 -> host 6379   (volume redisdata)
        ├── churn-kafka     :9092 (internal), :9094 (host)  (volume kafkadata)
        ├── churn-kafka-ui  :8080 -> host 8080
        --- deployment/docker-compose.app.yml (Этап 12) ---
        ├── churn-api       :8000 -> host 8000  (build api/Dockerfile)
        ├── churn-producer  (profile: stream)
        └── churn-consumer  (profile: stream, scale 3)
```

## 8. Готовые PNG для отчёта (`architecture.png`, `logic_flow.png`)

Обе схемы **генерируются кодом** (matplotlib, без интернета и без Graphviz) — их не нужно
рисовать вручную в mermaid.live:

```powershell
python -m scripts.render_diagrams            # обе диаграммы
python -m scripts.render_diagrams logic      # только блок-схема логики
python -m scripts.render_diagrams arch       # только архитектура
python -m scripts.render_diagrams --dpi 300  # версия для печати
```

| Файл | Что показывает | Куда вставлять в отчёте |
|---|---|---|
| `docs/architecture.png` | обзор компонентов по 4 контурам: источники и загрузка → PostgreSQL-слои → обучение/Redis/consumer → потребители и метрики; легенда цветов = слой системы | Рис. 1 «Архитектура Retail Churn Radar» |
| `docs/logic_flow.png` | блок-схема логики работы: 5 дорожек (подготовка данных → признаки и метки → обучение/реестр → онлайн-фичи в Redis → скоринг) с ромбами-контролями и ветками «нет» / «промах» | Рис. 2 «Логика обработки данных и принятия решения» |

Mermaid-блок из раздела 1 остаётся источником истины для текста; PNG — его отрисовка для
PDF/презентации. Если поменяли состав компонентов, поправьте список `ARCH_LANES` /
`LOGIC_BANDS` в `scripts/render_diagrams.py` и перезапустите скрипт (файлы перезаписываются).

Подписи для отчёта:

- Рис. 1 — «Архитектура Retail Churn Radar (batch-контур, online-контур, streaming-контур)».
- Рис. 2 — «Блок-схема логики: ромбы — точки контроля, красный блок — ветка «нет»
  (остановка или возврат на шаг назад), синий пунктир — деградация без отказа сервиса».

Проверка на защите: на Рис. 1 должны быть **базовые** компоненты (источники, хранилища,
обработка, обучение) и **дополнительные** (оценка/мониторинг модели, API, система
мониторинга) — в схеме они присутствуют и подписаны.



