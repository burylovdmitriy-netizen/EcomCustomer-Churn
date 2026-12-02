-- =============================================================================
-- Retail Churn Radar — аналитические запросы и проверки
-- Запуск:  psql -U churn -d churn -f sql/queries.sql
--         (или по одному: psql -U churn -d churn -c "<запрос>")
-- Используется в EDA (ноутбук 01) и в чек-листах приёмки.
-- =============================================================================

-- ----------------------------------------------------------------------------
-- Q1. Объём и структура raw-слоя
-- ----------------------------------------------------------------------------
SELECT
    count(*)                                                  AS rows_total,
    count(DISTINCT invoice_no)                                AS invoices,
    count(DISTINCT customer_id)                               AS customers,
    count(*) FILTER (WHERE customer_id IS NULL)               AS rows_without_customer,
    round(count(*) FILTER (WHERE customer_id IS NULL)::numeric / count(*), 4) AS share_without_customer,
    count(*) FILTER (WHERE quantity < 0)                      AS rows_negative_qty,
    count(*) FILTER (WHERE upper(btrim(invoice_no)) LIKE 'C%') AS rows_cancelled,
    count(*) FILTER (WHERE unit_price <= 0 OR unit_price IS NULL) AS rows_bad_price,
    min(invoice_date)                                         AS period_start,
    max(invoice_date)                                         AS period_end
FROM raw.invoices;

-- ----------------------------------------------------------------------------
-- Q2. Эффект очистки: сколько строк «дошло» до cleaned
-- ----------------------------------------------------------------------------
SELECT
    (SELECT count(*) FROM raw.invoices)        AS raw_rows,
    (SELECT count(*) FROM cleaned.invoices)    AS cleaned_sales_rows,
    (SELECT count(*) FROM cleaned.returns)     AS cleaned_return_rows,
    (SELECT count(*) FROM cleaned.customers)   AS customers,
    round((SELECT count(*) FROM cleaned.invoices)::numeric
          / (SELECT count(*) FROM raw.invoices), 4) AS kept_share;

-- ----------------------------------------------------------------------------
-- Q3. Выручка и клиенты по странам (топ-15)
-- ----------------------------------------------------------------------------
SELECT
    country,
    count(DISTINCT customer_id)                     AS customers,
    round(sum(line_amount), 2)                      AS revenue,
    round(100.0 * sum(line_amount)
          / sum(sum(line_amount)) OVER (), 2)       AS revenue_share_pct
FROM cleaned.invoices
GROUP BY country
ORDER BY revenue DESC
LIMIT 15;

-- ----------------------------------------------------------------------------
-- Q4. Распределение RFM на выбранную дату наблюдения
-- ----------------------------------------------------------------------------
SELECT
    observation_date,
    count(*)                                                                     AS customers,
    round(avg(recency_days), 1)                                                  AS avg_recency_days,
    round(percentile_cont(0.5) WITHIN GROUP (ORDER BY recency_days)::numeric, 1) AS median_recency,
    round(avg(n_invoices_90d), 2)                                                AS avg_orders_90d,
    round(avg(revenue_90d), 2)                                                   AS avg_revenue_90d,
    round(percentile_cont(0.5) WITHIN GROUP (ORDER BY revenue_90d)::numeric, 2)  AS median_revenue_90d
FROM features.customer_snapshot
WHERE observation_date = DATE '2011-06-01'
GROUP BY observation_date;

-- ----------------------------------------------------------------------------
-- Q5. Баланс классов и метрики по снапшотам (главная проверка таргета)
-- ----------------------------------------------------------------------------
SELECT
    observation_date,
    count(*)                                    AS customers,
    count(*) FILTER (WHERE is_churned)          AS churned,
    round(avg(is_churned::int), 4)              AS churn_rate,
    round(percentile_cont(0.5) WITHIN GROUP (
        ORDER BY days_to_next_purchase)::numeric, 1) AS median_days_to_next_purchase
FROM features.customer_labels
GROUP BY observation_date
ORDER BY observation_date;

-- ----------------------------------------------------------------------------
-- Q6. Сила сигнала recency: churn rate по бакетам (для EDA и защиты)
-- ----------------------------------------------------------------------------
SELECT
    CASE
        WHEN recency_days <= 7   THEN '0-7'
        WHEN recency_days <= 30  THEN '8-30'
        WHEN recency_days <= 60  THEN '31-60'
        WHEN recency_days <= 90  THEN '61-90'
        WHEN recency_days <= 180 THEN '91-180'
        ELSE '181+'
    END                         AS recency_bucket,
    count(*)                    AS customers,
    round(avg(target), 3)       AS churn_rate,
    round(avg(recency_days), 1) AS avg_recency
FROM features.ml_training_set
WHERE observation_date = DATE '2011-09-01'
GROUP BY 1
ORDER BY min(recency_days);

-- ----------------------------------------------------------------------------
-- Q7. ПРОВЕРКА УТЕЧКИ №1: recency в снапшоте совпадает с пересчётом
--     по данным строго до observation_date (иначе в фичи попало будущее)
-- ----------------------------------------------------------------------------
WITH recomputed AS (
    SELECT
        s.customer_id,
        s.observation_date,
        s.recency_days,
        (s.observation_date - max(i.invoice_ts_date))::integer AS expected_recency
    FROM features.customer_snapshot s
    JOIN cleaned.invoices i
          ON i.customer_id = s.customer_id
         AND i.invoice_ts_date < s.observation_date
    GROUP BY s.customer_id, s.observation_date, s.recency_days
)
SELECT
    count(*) FILTER (WHERE recency_days <> expected_recency) AS recency_mismatch,
    count(*)                                                 AS rows_checked
FROM recomputed;

-- Ожидаемо: recency_mismatch = 0

-- ----------------------------------------------------------------------------
-- Q7b. ПРОВЕРКА УТЕЧКИ №2: метка соответствует фактическим покупкам в окне
-- ----------------------------------------------------------------------------
SELECT
    count(*) FILTER (
        WHERE l.is_churned <> (NOT EXISTS (
            SELECT 1
            FROM cleaned.invoices i
            WHERE i.customer_id = l.customer_id
              AND i.invoice_ts_date > l.observation_date
              AND i.invoice_ts_date <= l.label_window_end))
    )        AS label_mismatch,
    count(*) AS rows_checked
FROM features.customer_labels l;

-- Ожидаемо: label_mismatch = 0

-- ----------------------------------------------------------------------------
-- Q8. Корректность окна метки
-- ----------------------------------------------------------------------------
SELECT
    count(*) FILTER (WHERE label_window_end <> observation_date + 90)          AS wrong_window,
    count(*) FILTER (WHERE is_churned AND days_to_next_purchase IS NOT NULL
                       AND days_to_next_purchase <= 90)                        AS inconsistent_churn,
    count(*)                                                                   AS rows_total
FROM features.customer_labels;

-- Ожидаемо: 0 и 0

-- ----------------------------------------------------------------------------
-- Q9. Покрытие и качество обогащения
-- ----------------------------------------------------------------------------
SELECT
    count(*)                        AS categories,
    round(avg(price_median), 2)     AS avg_median_price,
    min(scraped_at)                 AS scraped_first,
    max(scraped_at)                 AS scraped_last
FROM enriched.catalog_benchmark;

SELECT
    count(*)                                              AS customers,
    count(*) FILTER (WHERE market_price_gap IS NOT NULL)  AS with_price_gap,
    round(count(*) FILTER (WHERE market_price_gap IS NOT NULL)::numeric
          / NULLIF(count(*), 0), 4)                       AS coverage,
    round(avg(market_price_gap), 3)                       AS avg_gap,
    count(DISTINCT top_category)                          AS categories_covered
FROM enriched.customer_features
WHERE observation_date = DATE '2011-09-01';

-- ----------------------------------------------------------------------------
-- Q10. Топ клиентов по риску (как это делает маркетинг)
--      Отбор кампании: верхний дециль по скору
-- ----------------------------------------------------------------------------
WITH scored AS (
    SELECT
        p.customer_id,
        max(p.churn_probability) AS churn_probability,
        max(p.segment)           AS segment
    FROM ml.predictions p
    WHERE p.scored_at > now() - INTERVAL '30 days'
    GROUP BY p.customer_id
),
ranked AS (
    SELECT
        s.*,
        ntile(10) OVER (ORDER BY s.churn_probability DESC) AS decile
    FROM scored s
)
SELECT
    r.customer_id,
    round(r.churn_probability, 4) AS churn_probability,
    r.segment,
    c.country,
    round(s.revenue_365d, 2)      AS revenue_365d,
    s.recency_days
FROM ranked r
JOIN features.customer_snapshot s ON s.customer_id = r.customer_id
JOIN cleaned.customers        c ON c.customer_id = r.customer_id
WHERE r.decile = 1
ORDER BY r.churn_probability DESC
LIMIT 100;

-- ----------------------------------------------------------------------------
-- Q11. Мониторинг API: латентность и распределение скоров по часам
-- ----------------------------------------------------------------------------
SELECT
    date_trunc('hour', scored_at)                                               AS hour,
    count(*)                                                                    AS requests,
    round(avg(latency_ms), 1)                                                   AS avg_ms,
    round(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)::numeric, 1) AS p95_ms,
    round(avg(churn_probability), 4)                                            AS avg_score,
    count(*) FILTER (WHERE predicted_label = 1)                                 AS flagged
FROM ml.predictions
GROUP BY 1
ORDER BY 1 DESC
LIMIT 24;

-- ----------------------------------------------------------------------------
-- Q12. Реестр моделей: активная версия и её метрики
-- ----------------------------------------------------------------------------
SELECT
    model_version,
    algorithm,
    trained_at,
    decision_threshold,
    is_active,
    metrics ->> 'pr_auc'    AS pr_auc,
    metrics ->> 'roc_auc'   AS roc_auc,
    metrics ->> 'precision' AS precision,
    metrics ->> 'recall'    AS recall
FROM ml.model_versions
ORDER BY trained_at DESC;

-- ----------------------------------------------------------------------------
-- Q13. Стриминг: обработанные события и онлайн-агрегаты
-- ----------------------------------------------------------------------------
SELECT
    count(*)                    AS processed_events,
    count(DISTINCT customer_id) AS customers_touched,
    max(processed_at)           AS last_event_at
FROM features.processed_events;

SELECT
    count(*)                  AS customers_with_realtime,
    round(avg(orders_30d), 2) AS avg_orders_30d,
    max(last_order_at)        AS last_order_at
FROM features.customer_realtime;

-- ----------------------------------------------------------------------------
-- Q14. Служебное: журнал ETL-запусков
-- ----------------------------------------------------------------------------
SELECT
    run_id, stage, status, started_at, finished_at,
    rows_read, rows_written, details
FROM audit.load_runs
ORDER BY run_id DESC
LIMIT 20;

-- ----------------------------------------------------------------------------
-- Q15. Проверка feature parity вручную: значения снапшота для одного клиента
--      (сравнить с ответом Redis: HGETALL fs:cust:<id>)
-- ----------------------------------------------------------------------------
SELECT *
FROM features.customer_snapshot
WHERE customer_id = 17850
ORDER BY observation_date DESC
LIMIT 1;

