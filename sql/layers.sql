-- =============================================================================
-- Retail Churn Radar — функции заполнения слоёв (Блоки 2.2, 4.1)
-- PostgreSQL 16. Все функции идемпотентные (CREATE OR REPLACE, DELETE+INSERT).
--
-- Порядок вызова:
--   SELECT cleaned.fn_load_invoices();
--   SELECT cleaned.fn_load_returns();
--   SELECT cleaned.fn_refresh_customers();
--   SELECT features.fn_materialize('2011-06-01', 90);
--   SELECT features.fn_materialize('2011-09-01', 90);
--   SELECT features.fn_backfill('2011-03-01', '2011-09-01', 30, 90);
--   SELECT enriched.fn_build_customer_enrichment('2011-06-01');
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. raw.invoices -> cleaned.invoices
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION cleaned.fn_load_invoices()
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_rows bigint;
BEGIN
    INSERT INTO cleaned.invoices (
        invoice_no, stock_code, description, quantity, invoice_date,
        unit_price, customer_id, country, line_amount, invoice_ts_date, row_hash
    )
    SELECT
        upper(btrim(r.invoice_no)),
        upper(btrim(r.stock_code)),
        coalesce(nullif(btrim(r.description), ''), 'unknown'),
        r.quantity,
        r.invoice_date,
        r.unit_price,
        r.customer_id,
        coalesce(nullif(btrim(r.country), ''), 'Unknown'),
        round(r.quantity * r.unit_price, 2),
        r.invoice_date::date,
        md5(concat_ws('|',
            upper(btrim(r.invoice_no)),
            upper(btrim(r.stock_code)),
            r.quantity::text,
            r.invoice_date::text,
            r.unit_price::text,
            r.customer_id::text))
    FROM raw.invoices r
    WHERE r.customer_id IS NOT NULL
      AND r.quantity > 0
      AND r.unit_price > 0
      AND r.invoice_date IS NOT NULL
      AND r.invoice_no IS NOT NULL
      AND r.stock_code IS NOT NULL
      AND upper(btrim(r.invoice_no)) NOT LIKE 'C%'
      AND upper(btrim(r.stock_code)) ~ '^[0-9]{5}[A-Z]?$'
    ON CONFLICT (row_hash) DO NOTHING;

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows;
END;
$$;

COMMENT ON FUNCTION cleaned.fn_load_invoices() IS
    'Заполняет cleaned.invoices: только валидные продажи с CustomerID, без отмен и служебных StockCode. Возвращает число вставленных строк.';

-- -----------------------------------------------------------------------------
-- 2. raw.invoices -> cleaned.returns (отмены и возвраты)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION cleaned.fn_load_returns()
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_rows bigint;
BEGIN
    INSERT INTO cleaned.returns (
        invoice_no, stock_code, description, quantity, invoice_date,
        unit_price, customer_id, country, refund_amount, row_hash
    )
    SELECT
        upper(btrim(r.invoice_no)),
        upper(btrim(r.stock_code)),
        coalesce(nullif(btrim(r.description), ''), 'unknown'),
        r.quantity,
        r.invoice_date,
        r.unit_price,
        r.customer_id,
        coalesce(nullif(btrim(r.country), ''), 'Unknown'),
        round(abs(r.quantity * coalesce(r.unit_price, 0)), 2),
        md5(concat_ws('|',
            'ret',
            upper(btrim(r.invoice_no)),
            upper(btrim(r.stock_code)),
            r.quantity::text,
            r.invoice_date::text,
            r.unit_price::text,
            r.customer_id::text))
    FROM raw.invoices r
    WHERE r.customer_id IS NOT NULL
      AND r.invoice_date IS NOT NULL
      AND r.invoice_no IS NOT NULL
      AND (r.quantity < 0 OR upper(btrim(r.invoice_no)) LIKE 'C%')
    ON CONFLICT (row_hash) DO NOTHING;

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows;
END;
$$;

COMMENT ON FUNCTION cleaned.fn_load_returns() IS
    'Заполняет cleaned.returns (отмены/возвраты) для признаков return_share и cancel_share.';

-- -----------------------------------------------------------------------------
-- 3. cleaned.customers — измерение клиента
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION cleaned.fn_refresh_customers()
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_rows bigint;
BEGIN
    INSERT INTO cleaned.customers (customer_id, country, first_invoice_date, last_invoice_date)
    SELECT
        i.customer_id,
        max(i.country),
        min(i.invoice_ts_date),
        max(i.invoice_ts_date)
    FROM cleaned.invoices i
    GROUP BY i.customer_id
    ON CONFLICT (customer_id) DO UPDATE
       SET country            = EXCLUDED.country,
           first_invoice_date = EXCLUDED.first_invoice_date,
           last_invoice_date  = EXCLUDED.last_invoice_date,
           updated_at         = now();

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows;
END;
$$;

COMMENT ON FUNCTION cleaned.fn_refresh_customers() IS
    'Пересчитывает измерение клиентов (страна, первая/последняя покупка).';

-- -----------------------------------------------------------------------------
-- 4. features.customer_snapshot — point-in-time признаки клиента на дату
--    ВАЖНО: используются только данные ДО p_observation_date (защита от утечки)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION features.fn_build_customer_snapshot(p_observation_date date)
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_rows bigint;
BEGIN
    DELETE FROM features.customer_snapshot WHERE observation_date = p_observation_date;

    INSERT INTO features.customer_snapshot (
        customer_id, observation_date,
        recency_days, tenure_days,
        n_invoices_total, n_invoices_30d, n_invoices_90d, n_invoices_180d, n_invoices_365d,
        n_invoices_prev30d, n_invoices_prev90d, n_lines_90d, n_active_days_90d,
        revenue_total, revenue_90d, revenue_365d, revenue_prev90d,
        avg_order_value_90d, avg_line_amount_90d, avg_basket_lines_90d, max_invoice_amount,
        n_unique_skus_90d, avg_days_between_orders, return_share, cancel_share,
        orders_growth_30d, revenue_trend_90d,
        is_new_customer, is_wholesale, is_uk, country
    )
    WITH inv AS (
        SELECT
            i.customer_id,
            i.invoice_no,
            i.invoice_ts_date,
            sum(i.line_amount) AS inv_amount,
            count(*)           AS inv_lines,
            sum(i.quantity)    AS inv_qty
        FROM cleaned.invoices i
        WHERE i.invoice_ts_date < p_observation_date
        GROUP BY i.customer_id, i.invoice_no, i.invoice_ts_date
    ),
    agg AS (
        SELECT
            v.customer_id,
            min(v.invoice_ts_date) AS first_date,
            max(v.invoice_ts_date) AS last_date,
            count(*)               AS n_invoices_total,
            count(*) FILTER (WHERE v.invoice_ts_date > p_observation_date - 30)  AS n_invoices_30d,
            count(*) FILTER (WHERE v.invoice_ts_date > p_observation_date - 90)  AS n_invoices_90d,
            count(*) FILTER (WHERE v.invoice_ts_date > p_observation_date - 180) AS n_invoices_180d,
            count(*) FILTER (WHERE v.invoice_ts_date > p_observation_date - 365) AS n_invoices_365d,
            count(*) FILTER (WHERE v.invoice_ts_date > p_observation_date - 60
                               AND v.invoice_ts_date <= p_observation_date - 30)  AS n_invoices_prev30d,
            count(*) FILTER (WHERE v.invoice_ts_date > p_observation_date - 180
                               AND v.invoice_ts_date <= p_observation_date - 90)  AS n_invoices_prev90d,
            count(DISTINCT v.invoice_ts_date)
                FILTER (WHERE v.invoice_ts_date > p_observation_date - 90)        AS n_active_days_90d,
            coalesce(sum(v.inv_amount), 0)                                                   AS revenue_total,
            coalesce(sum(v.inv_amount) FILTER (WHERE v.invoice_ts_date > p_observation_date - 90), 0)  AS revenue_90d,
            coalesce(sum(v.inv_amount) FILTER (WHERE v.invoice_ts_date > p_observation_date - 365), 0) AS revenue_365d,
            coalesce(sum(v.inv_amount) FILTER (WHERE v.invoice_ts_date > p_observation_date - 180
                                                 AND v.invoice_ts_date <= p_observation_date - 90), 0) AS revenue_prev90d,
            avg(v.inv_amount) FILTER (WHERE v.invoice_ts_date > p_observation_date - 90) AS avg_order_value_90d,
            avg(v.inv_lines)  FILTER (WHERE v.invoice_ts_date > p_observation_date - 90) AS avg_basket_lines_90d,
            max(v.inv_amount) AS max_invoice_amount,
            max(v.inv_qty)    AS max_qty
        FROM inv v
        GROUP BY v.customer_id
    ),
    line90 AS (
        SELECT
            i.customer_id,
            count(*)                     AS n_lines_90d,
            avg(i.line_amount)           AS avg_line_amount_90d,
            count(DISTINCT i.stock_code) AS n_unique_skus_90d
        FROM cleaned.invoices i
        WHERE i.invoice_ts_date < p_observation_date
          AND i.invoice_ts_date > p_observation_date - 90
        GROUP BY i.customer_id
    ),
    ret AS (
        SELECT
            r.customer_id,
            coalesce(sum(r.refund_amount) FILTER (
                WHERE r.invoice_date::date > p_observation_date - 365), 0) AS refund_365d,
            count(*) FILTER (
                WHERE r.invoice_date::date > p_observation_date - 365)     AS n_returns_365d,
            count(*) FILTER (
                WHERE r.invoice_date::date > p_observation_date - 365
                  AND upper(btrim(r.invoice_no)) LIKE 'C%')                AS n_cancels_365d
        FROM cleaned.returns r
        WHERE r.invoice_date::date < p_observation_date
        GROUP BY r.customer_id
    )
    SELECT
        a.customer_id,
        p_observation_date,
        (p_observation_date - a.last_date)::integer,
        (p_observation_date - a.first_date)::integer,
        a.n_invoices_total,
        a.n_invoices_30d,
        a.n_invoices_90d,
        a.n_invoices_180d,
        a.n_invoices_365d,
        a.n_invoices_prev30d,
        a.n_invoices_prev90d,
        coalesce(l.n_lines_90d, 0),
        a.n_active_days_90d,
        round(a.revenue_total, 2),
        round(a.revenue_90d, 2),
        round(a.revenue_365d, 2),
        round(a.revenue_prev90d, 2),
        round(coalesce(a.avg_order_value_90d, 0), 2),
        round(coalesce(l.avg_line_amount_90d, 0), 2),
        round(coalesce(a.avg_basket_lines_90d, 0), 2),
        round(a.max_invoice_amount, 2),
        coalesce(l.n_unique_skus_90d, 0),
        round((a.last_date - a.first_date)::numeric / nullif(a.n_invoices_total - 1, 0), 2),
        CASE WHEN coalesce(rt.refund_365d, 0) + a.revenue_365d > 0
             THEN round(coalesce(rt.refund_365d, 0) / (coalesce(rt.refund_365d, 0) + a.revenue_365d), 6)
             ELSE 0 END,
        CASE WHEN a.n_invoices_365d + coalesce(rt.n_cancels_365d, 0) > 0
             THEN round(coalesce(rt.n_cancels_365d, 0)::numeric
                        / (a.n_invoices_365d + coalesce(rt.n_cancels_365d, 0)), 6)
             ELSE 0 END,
        CASE WHEN a.n_invoices_prev30d > 0
             THEN round(a.n_invoices_30d::numeric / a.n_invoices_prev30d, 4)
             ELSE NULL END,
        CASE WHEN a.revenue_prev90d > 0
             THEN round(a.revenue_90d / a.revenue_prev90d, 4)
             ELSE NULL END,
        ((p_observation_date - a.first_date) < 90),
        (a.max_qty > 1000),
        (coalesce(c.country, 'Unknown') = 'United Kingdom'),
        coalesce(c.country, 'Unknown')
    FROM agg a
    LEFT JOIN line90     l  ON l.customer_id = a.customer_id
    LEFT JOIN ret        rt ON rt.customer_id = a.customer_id
    LEFT JOIN cleaned.customers c ON c.customer_id = a.customer_id;

END;
$$;

-- -----------------------------------------------------------------------------
-- 5. features.customer_labels — разметка окна оттока
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION features.fn_build_labels(
    p_observation_date date,
    p_horizon_days     integer DEFAULT 90
)
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_window_end date := p_observation_date + p_horizon_days;
    v_rows       bigint;
BEGIN
    INSERT INTO features.customer_labels (
        customer_id, observation_date, label_window_end, is_churned, days_to_next_purchase
    )
    SELECT
        s.customer_id,
        p_observation_date,
        v_window_end,
        NOT EXISTS (
            SELECT 1
            FROM cleaned.invoices i
            WHERE i.customer_id = s.customer_id
              AND i.invoice_ts_date > p_observation_date
              AND i.invoice_ts_date <= v_window_end
        ) AS is_churned,
        (
            SELECT min(i.invoice_ts_date) - p_observation_date
            FROM cleaned.invoices i
            WHERE i.customer_id = s.customer_id
              AND i.invoice_ts_date > p_observation_date
        ) AS days_to_next_purchase
    FROM features.customer_snapshot s
    WHERE s.observation_date = p_observation_date
    ON CONFLICT (customer_id, observation_date) DO UPDATE
        SET label_window_end      = EXCLUDED.label_window_end,
            is_churned            = EXCLUDED.is_churned,
            days_to_next_purchase = EXCLUDED.days_to_next_purchase,
            built_at              = now();

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows;
END;
$$;

COMMENT ON FUNCTION features.fn_build_labels(date, integer) IS
    'Размечает клиентов снапшота: отток = отсутствие покупок в окне (observation_date; +horizon].';

-- -----------------------------------------------------------------------------
-- 6. features.fn_materialize — снапшот + метки одной командой
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION features.fn_materialize(
    p_observation_date date,
    p_horizon_days     integer DEFAULT 90
)
RETURNS jsonb
LANGUAGE plpgsql
AS $$
DECLARE
    v_customers bigint;
    v_labels    bigint;
BEGIN
    v_customers := features.fn_build_customer_snapshot(p_observation_date);
    v_labels    := features.fn_build_labels(p_observation_date, p_horizon_days);

    RETURN jsonb_build_object(
        'observation_date', p_observation_date,
        'label_window_end', p_observation_date + p_horizon_days,
        'customers',        v_customers,
        'labels',           v_labels
    );
END;
$$;

COMMENT ON FUNCTION features.fn_materialize(date, integer) IS
    'Идемпотентно строит снапшот признаков и метки для указанной даты наблюдения.';

-- -----------------------------------------------------------------------------
-- 7. features.fn_backfill — заполнение исторических снапшотов
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION features.fn_backfill(
    p_first_date    date,
    p_last_date     date,
    p_step_days     integer DEFAULT 30,
    p_horizon_days  integer DEFAULT 90
)
RETURNS integer
LANGUAGE plpgsql
AS $$
DECLARE
    v_date  date := p_first_date;
    v_count integer := 0;
BEGIN
    IF p_step_days <= 0 THEN
        RAISE EXCEPTION 'p_step_days должен быть > 0, получено %', p_step_days;
    END IF;
    IF p_first_date > p_last_date THEN
        RAISE EXCEPTION 'p_first_date (%) больше p_last_date (%)', p_first_date, p_last_date;
    END IF;

    WHILE v_date <= p_last_date LOOP
        PERFORM features.fn_build_customer_snapshot(v_date);
        PERFORM features.fn_build_labels(v_date, p_horizon_days);
        v_count := v_count + 1;
        v_date  := v_date + p_step_days;
    END LOOP;

    RETURN v_count;
END;
$$;

COMMENT ON FUNCTION features.fn_backfill(date, date, integer, integer) IS
    'Заполняет историю снапшотов шагом p_step_days. Возвращает число построенных дат наблюдения.';

-- -----------------------------------------------------------------------------
-- 8. features.fn_get_online_payload — фичи для онлайн-скоринга (fallback API)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION features.fn_get_online_payload(p_customer_id bigint)
RETURNS jsonb
LANGUAGE sql
STABLE
AS $$
    SELECT to_jsonb(t)
    FROM (
        SELECT
            s.*,
            e.market_price_gap,
            e.top_category,
            e.top_category_share,
            e.categories_diversity
        FROM features.customer_snapshot s
        LEFT JOIN enriched.customer_features e
               ON e.customer_id = s.customer_id
              AND e.observation_date = s.observation_date
        WHERE s.customer_id = p_customer_id
        ORDER BY s.observation_date DESC
        LIMIT 1
    ) t;
$$;

COMMENT ON FUNCTION features.fn_get_online_payload(bigint) IS
    'Возвращает JSON с последним снапшотом клиента (fallback, если Redis-кэш пуст).';

-- -----------------------------------------------------------------------------
-- 9. features.fn_refresh_realtime — пересчёт онлайн-агрегатов клиента
--    Вызывается consumer-ом после записи события (p_as_of = occurred_at события)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION features.fn_refresh_realtime(
    p_customer_id bigint,
    p_as_of       timestamptz DEFAULT now()
)
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_rows bigint;
    v_date date := p_as_of::date;
BEGIN
    INSERT INTO features.customer_realtime (
        customer_id, orders_7d, orders_30d, orders_90d,
        revenue_7d, revenue_30d, revenue_90d, last_order_at, updated_at
    )
    SELECT
        i.customer_id,
        count(DISTINCT i.invoice_no) FILTER (WHERE i.invoice_ts_date > v_date - 7),
        count(DISTINCT i.invoice_no) FILTER (WHERE i.invoice_ts_date > v_date - 30),
        count(DISTINCT i.invoice_no) FILTER (WHERE i.invoice_ts_date > v_date - 90),
        coalesce(sum(i.line_amount) FILTER (WHERE i.invoice_ts_date > v_date - 7), 0),
        coalesce(sum(i.line_amount) FILTER (WHERE i.invoice_ts_date > v_date - 30), 0),
        coalesce(sum(i.line_amount) FILTER (WHERE i.invoice_ts_date > v_date - 90), 0),
        max(i.invoice_date)
    FROM cleaned.invoices i
    WHERE i.customer_id = p_customer_id
      AND i.invoice_ts_date <= v_date
    GROUP BY i.customer_id
    ON CONFLICT (customer_id) DO UPDATE
        SET orders_7d     = EXCLUDED.orders_7d,
            orders_30d    = EXCLUDED.orders_30d,
            orders_90d    = EXCLUDED.orders_90d,
            revenue_7d    = EXCLUDED.revenue_7d,
            revenue_30d   = EXCLUDED.revenue_30d,
            revenue_90d   = EXCLUDED.revenue_90d,
            last_order_at = EXCLUDED.last_order_at,
            updated_at    = now();

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows;
END;
$$;

COMMENT ON FUNCTION features.fn_refresh_realtime(bigint, timestamptz) IS
    'Пересчитывает онлайн-агрегаты (7/30/90 дней) клиента на момент p_as_of. Идемпотентна.';

-- -----------------------------------------------------------------------------
-- 10. enriched.fn_build_customer_enrichment — признаки из обогащения каталогом
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION enriched.fn_build_customer_enrichment(p_observation_date date)
RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
    v_rows bigint;
BEGIN
    DELETE FROM enriched.customer_features WHERE observation_date = p_observation_date;

    INSERT INTO enriched.customer_features (
        customer_id, observation_date, market_price_gap,
        top_category, top_category_share, categories_diversity
    )
    WITH lines AS (
        SELECT
            i.customer_id,
            i.line_amount,
            i.unit_price,
            sc.category_slug,
            cb.price_median
        FROM cleaned.invoices i
        JOIN enriched.sku_category     sc ON sc.stock_code   = i.stock_code
        JOIN enriched.catalog_benchmark cb ON cb.category_slug = sc.category_slug
        WHERE i.invoice_ts_date < p_observation_date
          AND i.invoice_ts_date > p_observation_date - 365
    ),
    per_cat AS (
        SELECT
            h.customer_id,
            h.category_slug,
            sum(h.line_amount) AS cat_amount,
            avg(CASE WHEN h.price_median > 0 THEN h.unit_price / h.price_median END) AS gap_ratio
        FROM lines h
        GROUP BY h.customer_id, h.category_slug
    ),
    tops AS (
        SELECT DISTINCT ON (p.customer_id)
            p.customer_id,
            p.category_slug AS top_category,
            p.cat_amount
        FROM per_cat p
        ORDER BY p.customer_id, p.cat_amount DESC
    ),
    totals AS (
        SELECT
            p.customer_id,
            sum(p.cat_amount)  AS total_amount,
            count(*)           AS n_categories,
            avg(p.gap_ratio)   AS market_price_gap
        FROM per_cat p
        GROUP BY p.customer_id
    ),
    n_lines AS (
        SELECT h.customer_id, count(*) AS n_lines
        FROM lines h
        GROUP BY h.customer_id
    )
    SELECT
        t.customer_id,
        p_observation_date,
        round(tt.market_price_gap, 4),
        t.top_category,
        round(t.cat_amount / nullif(tt.total_amount, 0), 6),
        round(tt.n_categories::numeric / nullif(nl.n_lines, 0), 6)
    FROM tops t
    JOIN totals  tt ON tt.customer_id = t.customer_id
    JOIN n_lines nl ON nl.customer_id = t.customer_id
    ON CONFLICT (customer_id, observation_date) DO UPDATE
        SET market_price_gap     = EXCLUDED.market_price_gap,
            top_category         = EXCLUDED.top_category,
            top_category_share   = EXCLUDED.top_category_share,
            categories_diversity = EXCLUDED.categories_diversity,
            enriched_at          = now();

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows;
END;
$$;

COMMENT ON FUNCTION enriched.fn_build_customer_enrichment(date) IS
    'Считает обогащённые признаки клиента (price gap, топ-категория, разнообразие) на дату наблюдения.';

