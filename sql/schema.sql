-- =============================================================================
-- Retail Churn Radar — DDL (слой БД, Блок 2.2)
-- PostgreSQL 16. Скрипт идемпотентный: можно применять повторно.
-- Применение:  psql -U churn -d churn -f sql/schema.sql
--              (или .\scripts\init_db.ps1)
--
-- Слои: raw -> cleaned -> features -> enriched, плюс ml (реестр моделей) и audit.
-- =============================================================================

BEGIN;

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS cleaned;
CREATE SCHEMA IF NOT EXISTS features;
CREATE SCHEMA IF NOT EXISTS enriched;
CREATE SCHEMA IF NOT EXISTS ml;
CREATE SCHEMA IF NOT EXISTS audit;

COMMENT ON SCHEMA raw      IS 'Сырые данные из источника (как в файле, без преобразований)';
COMMENT ON SCHEMA cleaned  IS 'Очищенные и типизированные данные (продажи, возвраты, клиенты)';
COMMENT ON SCHEMA features IS 'Point-in-time признаки и метки для ML + realtime-агрегаты';
COMMENT ON SCHEMA enriched IS 'Данные после обогащения (скрапинг каталога, маппинг категорий)';
COMMENT ON SCHEMA ml       IS 'Реестр версий моделей и журнал предсказаний';
COMMENT ON SCHEMA audit    IS 'Журнал запусков ETL и служебная телеметрия';

-- -----------------------------------------------------------------------------
-- RAW: выгрузка источника как есть
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS raw.invoices (
    raw_id        bigserial PRIMARY KEY,
    invoice_no    text,
    stock_code    text,
    description   text,
    quantity      integer,
    invoice_date  timestamp,
    unit_price    numeric(12,2),
    customer_id   bigint,
    country       text,
    loaded_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS raw_invoices_customer_idx ON raw.invoices (customer_id);
CREATE INDEX IF NOT EXISTS raw_invoices_date_idx     ON raw.invoices (invoice_date);

COMMENT ON TABLE raw.invoices IS 'Строки исходного файла Online Retail без изменений (включая отмены и гостевые покупки)';

-- -----------------------------------------------------------------------------
-- AUDIT: журнал запусков ETL
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit.load_runs (
    run_id       bigserial PRIMARY KEY,
    stage        text        NOT NULL,
    source       text,
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text        NOT NULL DEFAULT 'running',
    rows_read    bigint      NOT NULL DEFAULT 0,
    rows_written bigint      NOT NULL DEFAULT 0,
    details      jsonb       NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT load_runs_status_chk CHECK (status IN ('running', 'success', 'failed'))
);

CREATE INDEX IF NOT EXISTS load_runs_stage_idx ON audit.load_runs (stage, started_at DESC);

COMMENT ON TABLE audit.load_runs IS 'История ETL-запусков: что, когда, сколько строк, с какими ошибками';

COMMIT;

-- -----------------------------------------------------------------------------
-- CLEANED: продажи (после фильтров и дедупликации)
-- -----------------------------------------------------------------------------
BEGIN;

CREATE TABLE IF NOT EXISTS cleaned.invoices (
    invoice_id     bigserial PRIMARY KEY,
    invoice_no     text          NOT NULL,
    stock_code     text          NOT NULL,
    description    text,
    quantity       integer       NOT NULL CHECK (quantity > 0),
    invoice_date   timestamptz   NOT NULL,
    unit_price     numeric(12,2) NOT NULL CHECK (unit_price > 0),
    customer_id    bigint        NOT NULL,
    country        text          NOT NULL,
    line_amount    numeric(14,2) NOT NULL,
    invoice_ts_date date         NOT NULL,
    row_hash       text          NOT NULL,
    created_at     timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT cleaned_invoices_row_hash_uk UNIQUE (row_hash)
);

CREATE INDEX IF NOT EXISTS cleaned_invoices_customer_idx ON cleaned.invoices (customer_id);
CREATE INDEX IF NOT EXISTS cleaned_invoices_date_idx     ON cleaned.invoices (invoice_ts_date);
CREATE INDEX IF NOT EXISTS cleaned_invoices_stock_idx    ON cleaned.invoices (stock_code);

COMMENT ON TABLE cleaned.invoices IS 'Продажи: только положительные количества и цены, без отмен, с CustomerID, без служебных StockCode';
COMMENT ON COLUMN cleaned.invoices.invoice_ts_date IS 'Дата счёта (без времени) — используется для оконных агрегатов';
COMMENT ON COLUMN cleaned.invoices.row_hash IS 'md5 натурального ключа строки: используется для дедупликации';

-- -----------------------------------------------------------------------------
-- CLEANED: возвраты и отмены (отрицательные количества / InvoiceNo с префиксом C)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cleaned.returns (
    return_id     bigserial PRIMARY KEY,
    invoice_no    text          NOT NULL,
    stock_code    text,
    description   text,
    quantity      integer       NOT NULL,
    invoice_date  timestamptz   NOT NULL,
    unit_price    numeric(12,2),
    customer_id   bigint        NOT NULL,
    country       text,
    refund_amount numeric(14,2) NOT NULL,
    row_hash      text          NOT NULL,
    created_at    timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT cleaned_returns_row_hash_uk UNIQUE (row_hash)
);

CREATE INDEX IF NOT EXISTS cleaned_returns_customer_idx ON cleaned.returns (customer_id);
CREATE INDEX IF NOT EXISTS cleaned_returns_date_idx     ON cleaned.returns (invoice_date);

COMMENT ON TABLE cleaned.returns IS 'Возвраты/отмены: используются для признаков return_share и cancel_share';

-- -----------------------------------------------------------------------------
-- CLEANED: справочник клиентов
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cleaned.customers (
    customer_id        bigint      PRIMARY KEY,
    country            text        NOT NULL,
    first_invoice_date date        NOT NULL,
    last_invoice_date  date        NOT NULL,
    updated_at         timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE cleaned.customers IS 'Измерение клиента: страна и границы активности (обновляется пересчётом)';

COMMIT;

-- -----------------------------------------------------------------------------
-- FEATURES: point-in-time снапшот клиента (offline feature store)
-- -----------------------------------------------------------------------------
BEGIN;

CREATE TABLE IF NOT EXISTS features.customer_snapshot (
    customer_id           bigint        NOT NULL,
    observation_date      date          NOT NULL,

    -- recency / tenure
    recency_days          integer       NOT NULL,
    tenure_days           integer       NOT NULL,

    -- frequency
    n_invoices_total      integer       NOT NULL,
    n_invoices_30d        integer       NOT NULL,
    n_invoices_90d        integer       NOT NULL,
    n_invoices_180d       integer       NOT NULL,
    n_invoices_365d       integer       NOT NULL,
    n_invoices_prev30d    integer       NOT NULL DEFAULT 0,
    n_invoices_prev90d    integer       NOT NULL DEFAULT 0,
    n_lines_90d           integer       NOT NULL DEFAULT 0,
    n_active_days_90d     integer       NOT NULL DEFAULT 0,

    -- monetary
    revenue_total         numeric(14,2) NOT NULL DEFAULT 0,
    revenue_90d           numeric(14,2) NOT NULL DEFAULT 0,
    revenue_365d          numeric(14,2) NOT NULL DEFAULT 0,
    revenue_prev90d       numeric(14,2) NOT NULL DEFAULT 0,
    avg_order_value_90d   numeric(14,2) NOT NULL DEFAULT 0,
    avg_line_amount_90d   numeric(14,2) NOT NULL DEFAULT 0,
    avg_basket_lines_90d  numeric(10,2) NOT NULL DEFAULT 0,
    max_invoice_amount    numeric(14,2) NOT NULL DEFAULT 0,

    -- assortment / behaviour
    n_unique_skus_90d     integer       NOT NULL DEFAULT 0,
    avg_days_between_orders numeric(10,2),
    return_share          numeric(8,6)  NOT NULL DEFAULT 0,
    cancel_share          numeric(8,6)  NOT NULL DEFAULT 0,
    orders_growth_30d     numeric(10,4),
    revenue_trend_90d     numeric(10,4),

    -- segments
    is_new_customer       boolean       NOT NULL DEFAULT false,
    is_wholesale          boolean       NOT NULL DEFAULT false,
    is_uk                 boolean       NOT NULL DEFAULT false,
    country               text          NOT NULL,

    built_at              timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT customer_snapshot_pk PRIMARY KEY (customer_id, observation_date)
);

CREATE INDEX IF NOT EXISTS customer_snapshot_obs_idx ON features.customer_snapshot (observation_date);

COMMENT ON TABLE features.customer_snapshot IS
    'Признаки клиента на дату наблюдения. Считаются строго по данным ДО observation_date (защита от утечки).';
COMMENT ON COLUMN features.customer_snapshot.recency_days IS 'Дней с последней покупки на дату наблюдения';

-- -----------------------------------------------------------------------------
-- FEATURES: метки (target)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS features.customer_labels (
    customer_id           bigint      NOT NULL,
    observation_date      date        NOT NULL,
    label_window_end      date        NOT NULL,
    is_churned            boolean     NOT NULL,
    days_to_next_purchase integer,
    built_at              timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT customer_labels_pk PRIMARY KEY (customer_id, observation_date),
    CONSTRAINT customer_labels_window_chk CHECK (label_window_end > observation_date)
);

COMMENT ON TABLE features.customer_labels IS
    'Таргет: is_churned = true, если в окне (observation_date; label_window_end] нет ни одной покупки';

-- -----------------------------------------------------------------------------
-- FEATURES: realtime-агрегаты, обновляемые consumer-ом из Kafka
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS features.customer_realtime (
    customer_id    bigint        PRIMARY KEY,
    orders_7d      integer       NOT NULL DEFAULT 0,
    orders_30d     integer       NOT NULL DEFAULT 0,
    orders_90d     integer       NOT NULL DEFAULT 0,
    revenue_7d     numeric(14,2) NOT NULL DEFAULT 0,
    revenue_30d    numeric(14,2) NOT NULL DEFAULT 0,
    revenue_90d    numeric(14,2) NOT NULL DEFAULT 0,
    last_order_at  timestamptz,
    last_event_id  text,
    updated_at     timestamptz   NOT NULL DEFAULT now()
);

COMMENT ON TABLE features.customer_realtime IS
    'Онлайн-агрегаты по событиям продаж: обновляются consumer-ом, зеркалируются в Redis';

-- -----------------------------------------------------------------------------
-- FEATURES: идемпотентность стриминга (at-least-once -> exactly-once по эффекту)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS features.processed_events (
    event_id     text        PRIMARY KEY,
    customer_id  bigint      NOT NULL,
    processed_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS processed_events_customer_idx ON features.processed_events (customer_id);

COMMENT ON TABLE features.processed_events IS
    'Журнал обработанных event_id: защита от повторной обработки при перечитывании оффсета';

COMMIT;

-- -----------------------------------------------------------------------------
-- ENRICHED: бенчмарк цен по категориям каталога (результат веб-скрапинга)
-- -----------------------------------------------------------------------------
BEGIN;

CREATE TABLE IF NOT EXISTS enriched.catalog_benchmark (
    category_slug text          PRIMARY KEY,
    category_name text          NOT NULL,
    n_products    integer       NOT NULL CHECK (n_products >= 0),
    price_median  numeric(10,2) NOT NULL,
    price_p25     numeric(10,2),
    price_p75     numeric(10,2),
    source_url    text          NOT NULL,
    scraped_at    timestamptz   NOT NULL DEFAULT now()
);

COMMENT ON TABLE enriched.catalog_benchmark IS
    'Агрегаты цен по категориям внешнего каталога (demo-источник books.toscrape.com)';

-- -----------------------------------------------------------------------------
-- ENRICHED: маппинг артикулов на категории каталога
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enriched.sku_category (
    stock_code         text         PRIMARY KEY,
    category_slug      text         NOT NULL,
    mapping_confidence numeric(6,4) NOT NULL DEFAULT 0,
    mapped_at          timestamptz  NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS sku_category_slug_idx ON enriched.sku_category (category_slug);

COMMENT ON TABLE enriched.sku_category IS
    'Маппинг StockCode -> категория каталога (TF-IDF по описанию), confidence = косинусная близость';

-- -----------------------------------------------------------------------------
-- ENRICHED: обогащённые признаки клиента на дату
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enriched.customer_features (
    customer_id          bigint      NOT NULL,
    observation_date     date        NOT NULL,
    market_price_gap     numeric(10,4),
    top_category         text,
    top_category_share   numeric(8,6),
    categories_diversity numeric(8,6),
    enriched_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT customer_features_pk PRIMARY KEY (customer_id, observation_date)
);

COMMENT ON TABLE enriched.customer_features IS
    'Признаки из обогащения: соотношение цен клиента с медианой категории, структура интересов';

COMMIT;

-- -----------------------------------------------------------------------------
-- ML: реестр версий моделей
-- -----------------------------------------------------------------------------
BEGIN;

CREATE TABLE IF NOT EXISTS ml.model_versions (
    model_version          text        PRIMARY KEY,
    algorithm              text        NOT NULL,
    trained_at             timestamptz NOT NULL DEFAULT now(),
    observation_date_train date,
    observation_date_test  date,
    hyperparams            jsonb       NOT NULL DEFAULT '{}'::jsonb,
    metrics                jsonb       NOT NULL DEFAULT '{}'::jsonb,
    decision_threshold     numeric(6,4),
    artifact_path          text        NOT NULL,
    feature_list           jsonb       NOT NULL DEFAULT '[]'::jsonb,
    is_active              boolean     NOT NULL DEFAULT false
);

CREATE UNIQUE INDEX IF NOT EXISTS model_versions_single_active_idx
    ON ml.model_versions (is_active) WHERE is_active;

COMMENT ON TABLE ml.model_versions IS
    'Реестр моделей: метрики, гиперпараметры, порог, путь к артефакту; ровно одна активная версия';

-- -----------------------------------------------------------------------------
-- ML: журнал предсказаний (для мониторинга и разбора инцидентов)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ml.predictions (
    prediction_id      bigserial     PRIMARY KEY,
    customer_id        bigint        NOT NULL,
    model_version      text          NOT NULL REFERENCES ml.model_versions (model_version),
    scored_at          timestamptz   NOT NULL DEFAULT now(),
    churn_probability  numeric(8,6)  NOT NULL CHECK (churn_probability >= 0 AND churn_probability <= 1),
    decision_threshold numeric(6,4)  NOT NULL,
    predicted_label    integer       NOT NULL CHECK (predicted_label IN (0, 1)),
    segment            text,
    top_features       jsonb         NOT NULL DEFAULT '[]'::jsonb,
    latency_ms         numeric(10,2),
    request_source     text
);

CREATE INDEX IF NOT EXISTS predictions_scored_at_idx ON ml.predictions (scored_at DESC);
CREATE INDEX IF NOT EXISTS predictions_customer_idx  ON ml.predictions (customer_id, scored_at DESC);

COMMENT ON TABLE ml.predictions IS
    'Лог предсказаний: вероятность, порог, сегмент, топ-фичи, латентность — источник мониторинга';

COMMIT;

-- -----------------------------------------------------------------------------
-- Витрина для обучения: снапшот + метки + обогащение
-- (создаётся последней: зависит от enriched.customer_features)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW features.ml_training_set AS
SELECT
    s.customer_id,
    s.observation_date,
    s.recency_days,
    s.tenure_days,
    s.n_invoices_total,
    s.n_invoices_30d,
    s.n_invoices_90d,
    s.n_invoices_180d,
    s.n_invoices_365d,
    s.n_invoices_prev30d,
    s.n_invoices_prev90d,
    s.n_lines_90d,
    s.n_active_days_90d,
    s.revenue_total,
    s.revenue_90d,
    s.revenue_365d,
    s.revenue_prev90d,
    s.avg_order_value_90d,
    s.avg_line_amount_90d,
    s.avg_basket_lines_90d,
    s.max_invoice_amount,
    s.n_unique_skus_90d,
    s.avg_days_between_orders,
    s.return_share,
    s.cancel_share,
    s.orders_growth_30d,
    s.revenue_trend_90d,
    s.is_new_customer,
    s.is_wholesale,
    s.is_uk,
    s.country,
    e.market_price_gap,
    e.top_category,
    e.top_category_share,
    e.categories_diversity,
    l.label_window_end,
    l.days_to_next_purchase,
    l.is_churned,
    (l.is_churned::int) AS target
FROM features.customer_snapshot s
JOIN features.customer_labels l
    ON l.customer_id = s.customer_id
   AND l.observation_date = s.observation_date
LEFT JOIN enriched.customer_features e
    ON e.customer_id = s.customer_id
   AND e.observation_date = s.observation_date;

COMMENT ON VIEW features.ml_training_set IS
    'Готовая витрина для ML: признаки снапшота + обогащение + метка. Фильтровать по observation_date.';

