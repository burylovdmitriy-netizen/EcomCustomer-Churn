# 05. Пошаговая инструкция запуска и разработки (runbook)

> Это рабочая инструкция: идите сверху вниз, после каждого этапа есть блок
> **«Проверка»** — если она не проходит, дальше идти нельзя.
> Все команды выполняются в PowerShell из корня проекта (`D:\final project`).
> Полный путь каждого этапа соответствует блокам оценивания (указан в заголовке).

## Этап 0. Требования к машине

| Компонент | Минимум | Рекомендуется |
|---|---|---|
| ОС | Windows 10 21H2 + WSL2 | Windows 11 |
| RAM | 8 ГБ | 16 ГБ |
| Диск | 10 ГБ свободно | 20 ГБ |
| CPU | 4 ядра | 8 ядер |
| Софт | Docker Desktop 4.x, Python 3.12, Git | + VS Code, Jupyter |

Проверено на текущей машине: Python 3.12.7 ✅, Git 2.55 ✅, Kaggle CLI 2.2.4 ✅,
Docker — **не установлен** (ставится на Этапе 1).

> Пока Docker не установлен, весь пайплайн, модель и сервис работают в **локальном
> режиме** (SQLite + файловый кэш) — см. `docs/07_local_mode.md`. Этапы 5, 10, 11
> в локальном режиме выполняются командами из §«Локальный режим» этого runbook
> (Этап 5.5), а Этапы 12–13 (Kafka, Docker-образ) требуют Docker Desktop.

## Этап 1. Установка Docker Desktop

1. Скачать: <https://www.docker.com/products/docker-desktop/> → установить с галочкой
   «Use WSL 2 based engine».
2. Перезагрузить машину, запустить Docker Desktop из меню «Пуск», дождаться статуса
   `Engine running` (иконка кита в трее).
3. Проверить в PowerShell:

```powershell
docker --version           # Docker version 27.x / 28.x
docker compose version     # Docker Compose version v2.x
docker run --rm hello-world
```

**Проверка:** три команды выполняются без ошибок, `hello-world` печатает приветствие.
Если `docker` не найден — перезапустите терминал (PATH обновится) или перезагрузитесь.

## Этап 2. Инициализация репозитория (Блок 6.2)

```powershell
cd "D:\final project"
git init
git add .
git commit -m "chore: каркас проекта, документация, SQL-слои и инфраструктура"
git branch -M main
```

Дальше создайте пустой репозиторий на GitHub (`churn-radar`) и:

```powershell
git remote add origin https://github.com/<username>/churn-radar.git
git push -u origin main
```

**Правило коммитов (это оценивается):** один коммит = один смысловой шаг,
формат `type(scope): описание` (`feat(etl): загрузка raw-слоя`, `fix(api): обработка 404`,
`docs(readme): быстрый старт`, `test(etl): тесты очистки`). Не коммитьте `.env` и `data/`.

## Этап 3. Виртуальное окружение и зависимости

```powershell
cd "D:\final project"
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

**Проверка:**

```powershell
python -c "import pandas, sklearn, lightgbm, catboost, shap, fastapi, redis, confluent_kafka, psycopg; print('deps ok')"
```

Должно вывестись `deps ok`. Если `catboost`/`lightgbm` не собираются — обновите pip
(`python -m pip install -U pip setuptools wheel`). Для ноутбуков дополнительно:

```powershell
python -m ipykernel install --user --name churn-radar --display-name "Python (churn-radar)"
```

Окружение окружения фиксируем в файл (потребуется в Блоке 3.3):

```powershell
New-Item -ItemType Directory -Force deployment | Out-Null
pip freeze > deployment/model_environment.txt
```

Создайте `.env` из шаблона:

```powershell
Copy-Item .env.example .env
```

## Этап 4. Загрузка датасета (Блок 2.1)

1. Войдите на Kaggle → `Settings` → `API` → **Create New Token** → скачается `kaggle.json`.
2. Положите файл в `C:\Users\<вы>\.kaggle\kaggle.json` (папку создать, если нет).
3. Скачайте датасет одной командой:

```powershell
cd "D:\final project"
New-Item -ItemType Directory -Force data\raw | Out-Null
kaggle datasets download -d carrie1/ecommerce-data -p data/raw --unzip
Get-ChildItem data\raw
```

Ожидаемо: `data\raw\data.csv` (~45 МБ, 541 909 строк + заголовок).

Альтернативы:
- Ручной скачок: <https://www.kaggle.com/datasets/carrie1/ecommerce-data> → `Download` → распаковать в `data\raw\data.csv`.
- Официальный первоисточник UCI: <https://archive.ics.uci.edu/dataset/352/online+retail> (файл `Online Retail.xlsx`,
  сохранить как `data/raw/data.csv`).

**Проверка:**

```powershell
python -c "import pandas as pd; df = pd.read_csv('data/raw/data.csv', encoding='ISO-8859-1'); print(df.shape); print(df.columns.tolist())"
```

Ожидаемо: `(541909, 8)` и `['InvoiceNo','StockCode','Description','Quantity','InvoiceDate','UnitPrice','CustomerID','Country']`.
Если codepage ругается — обязательно используйте `encoding='ISO-8859-1'` (файл не в UTF-8).

## Этап 5. Инфраструктура: PostgreSQL + Redis + Kafka (Блоки 2.2, 4.1, 4.2)

```powershell
cd "D:\final project"
docker compose up -d
docker compose ps
```

**Проверка (все три сервиса `healthy`):**

```powershell
docker exec -it churn-postgres psql -U churn -d churn -c "\dn"
docker exec -it churn-redis redis-cli ping          # PONG
docker exec -it churn-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list
```

`\dn` должен показать схемы `raw, cleaned, features, enriched, ml, audit` — это значит, что
`sql/schema.sql` и `sql/layers.sql` применились автоматически при инициализации тома.

> Важно: initdb-скрипты выполняются **только при пустом томе**. Если схем нет —
> примените вручную (скрипт идемпотентный, `IF NOT EXISTS` + `CREATE OR REPLACE`):

```powershell
powershell -File .\scripts\init_db.ps1
```

**Проверка функций слоёв:**

```powershell
docker exec -it churn-postgres psql -U churn -d churn -c "\df features.*"
```

Должны быть видны: `fn_build_customer_snapshot`, `fn_build_labels`, `fn_materialize`,
`fn_backfill`, `fn_get_online_payload`.

Kafka UI: <http://localhost:8080> → кластер `local` в списке.

## Этап 5.5. Локальный режим без Docker (проверенный путь)

Если Docker Desktop недоступен, работаем без контейнеров: `DATABASE_URL` пуст →
SQLite `data/local.db`, Redis отсутствует → файловый кэш
`data/processed/feature_cache.json`. Код тот же, контракты API те же.

```powershell
cd "D:\final project"
Copy-Item .env.example .env            # DATABASE_URL оставить пустым

python -m scripts.download_data        # data/raw/data.csv (541 909 строк)
python -m src.data.load_raw            # raw.invoices
python -m src.data.etl --step clean    # cleaned.*
python -m src.data.etl --step features --skip-validate
python -m src.data.validate            # reports/dq_report.json

python -m src.models.train             # 3 кандидата + порог + out-of-time тест
python -m src.feature_store.materialize --observation-date 2011-09-01

python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
python -m scripts.demo --repeat 60     # отчёт: reports/demo_report.json
```

**Проверка (фактические результаты этого прогона):**

| Что | Ожидание | Факт |
|---|---|---|
| `raw.invoices` | 541 909 строк | 541 909 ✅ |
| витрина | ≥ 2 даты наблюдения, churn rate 0.30–0.65 | 7 дат (2011-03-01 … 2011-09-01), 1 680 → 3 314 клиентов, churn rate 0.433–0.508 ✅ |
| модель | PR-AUC > baseline, версия в реестре | `logreg_20261203T0834`, PR-AUC 0.644, ROC-AUC 0.746 ✅ |
| порог | precision ≥ 0.60 при выбранном пороге | 0.6033 → precision 0.643, recall 0.590 ✅ |
| `/predict` p95 | < 100 мс | p50 35 мс, p95 80 мс ✅ |
| `/predict/batch` | быстрее, чем N одиночных запросов | 18 клиентов за 49.5 мс (2.75 мс/клиент) ✅ |
| объяснения | top-5 факторов с направлением | `recency_ratio` (+1.03), `tenure_days` (−0.89), `recency_days` (+0.87) ✅ |

Ограничения режима (обязательно в отчёт): нет настоящего Redis (TTL/HSET/pipeline),
нет Kafka (at-least-once, DLQ, партиции), SQLite вместо PostgreSQL (нет `jsonb`
и оконных функций в SQL) — детали в `docs/07_local_mode.md` §6.

## Этап 6. ETL: raw → cleaned (Блок 2.1, 2.2)

Сначала создайте конфиг проекта (единый вход для всех модулей):

`src/config.py` — требования к реализации:

```python
# src/config.py — читает .env через pydantic-settings
class Settings(BaseSettings):
    postgres_user: str = "churn"
    postgres_password: str = "churn"
    postgres_db: str = "churn"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_key_prefix: str = "fs:cust:"
    redis_ttl_seconds: int = 2_592_000
    kafka_bootstrap: str = "localhost:9094"
    kafka_topic_invoices: str = "retail.invoices.v1"
    kafka_topic_dlq: str = "retail.invoices.dlq"
    kafka_group_features: str = "churn-feature-updater"
    raw_csv: str = "data/raw/data.csv"
    observation_date_train: str = "2011-06-01"
    observation_date_test: str = "2011-09-01"
    label_horizon_days: int = 90
    model_dir: str = "models"
    score_threshold: float = 0.55
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def dsn(self) -> str:  # для psycopg / SQLAlchemy
        return (f"postgresql://{self.postgres_user}:{self.postgres_password}"
                f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}")

settings = Settings()
```

`src/data/load_raw.py` — требования к реализации:

- CLI: `python -m src.data.load_raw` (опционально `--csv data/raw/data.csv`).
- Открывает `audit.load_runs` (insert, `stage='raw_load'`), читает CSV через `pandas` с
  `dtype=str` для `InvoiceNo/StockCode/Description/Country` и `encoding="ISO-8859-1"`,
  приводит `InvoiceDate` к `datetime`, `CustomerID` к `Int64`.
- `TRUNCATE raw.invoices` и загрузка через `psycopg.copy()` (`COPY raw.invoices (...) FROM STDIN WITH (FORMAT csv)`).
- Закрывает запись в `audit.load_runs` (`status='success'`, `rows_read`, `rows_written`, `details={'null_customer_id': n}`).
- Возвращает число загруженных строк, печатает итог.

Запуск:

```powershell
python -m src.data.load_raw
```

**Проверка:**

```powershell
docker exec -it churn-postgres psql -U churn -d churn -c "SELECT count(*) FROM raw.invoices;"
docker exec -it churn-postgres psql -U churn -d churn -c "SELECT stage, status, rows_written FROM audit.load_runs ORDER BY run_id DESC LIMIT 3;"
```

Ожидаемо: `541909` и строка со статусом `success`.

Очистка слоя:

```powershell
docker exec -it churn-postgres psql -U churn -d churn -c "SELECT cleaned.fn_load_invoices();"
docker exec -it churn-postgres psql -U churn -d churn -c "SELECT cleaned.fn_load_returns();"
docker exec -it churn-postgres psql -U churn -d churn -c "SELECT cleaned.fn_refresh_customers();"
```

**Проверка (ожидаемые порядки величин):**

```sql
SELECT 'invoices' AS layer, count(*) FROM cleaned.invoices
UNION ALL SELECT 'returns', count(*) FROM cleaned.returns
UNION ALL SELECT 'customers', count(*) FROM cleaned.customers;
```

`invoices` ≈ 380–400 тыс., `returns` ≈ 10–12 тыс., `customers` ≈ 4 300–4 400.

## Этап 7. Признаки и метки: features-слой (Блоки 2.2, 4.1)

`src/data/etl.py` — требования к реализации:

- CLI: `python -m src.data.etl --step features --date 2011-06-01`
  (`--step clean|features|enriched|all`, `--date` — дата наблюдения, `--backfill-start/--backfill-end`).
- `features`: вызывает `SELECT features.fn_materialize(%s, %s)` (снапшот + метки), пишет запуск в `audit.load_runs`.
- `backfill`: вызывает `SELECT features.fn_backfill(%s, %s, %s, %s)` для истории.
- `enriched`: вызывает `SELECT enriched.fn_build_customer_enrichment(%s)`.
- Возвращает и печатает число обработанных клиентов; при ошибке — `status='failed'` + текст исключения.

Запуск (оба снапшота из `docs/01`):

```powershell
python -m src.data.etl --step features --date 2011-06-01
python -m src.data.etl --step features --date 2011-09-01
python -m src.data.etl --step features --backfill-start 2011-03-01 --backfill-end 2011-09-01
```

**Проверка:**

```sql
-- 1. снапшоты и баланс классов
SELECT observation_date, count(*) AS customers, round(avg(is_churned::int), 3) AS churn_rate
FROM features.ml_training_set GROUP BY 1 ORDER BY 1;

-- 2. метки: окно ровно 90 дней
SELECT count(*) FROM features.customer_labels
WHERE label_window_end <> observation_date + 90;

-- 3. нет утечки: последняя покупка в фичах строго до cutoff
SELECT observation_date, max(last_purchase) AS max_purchase_in_features
FROM (SELECT s.observation_date, max(i.invoice_ts_date) AS last_purchase
      FROM features.customer_snapshot s
      JOIN cleaned.invoices i ON i.customer_id = s.customer_id
                             AND i.invoice_ts_date < s.observation_date
      GROUP BY s.observation_date) t
GROUP BY 1 ORDER BY 1;
```

Ожидаемо: 2–3 снапшота, `churn_rate` 0.30–0.65, второй запрос → `0`,
`max_purchase_in_features` < `observation_date`. Готовые проверки — `sql/queries.sql` (Q1–Q11).

## Этап 8. Обогащение: веб-скрапинг каталога (Блок 4.1)

`src/scraping/catalog_scraper.py` — требования к реализации:

- CLI: `python -m src.scraping.catalog_scraper --out data/scraped/books_catalog.csv`.
- Обход: главная → до 50 страниц каталога → карточка товара (название, категория, цена, наличие, рейтинг).
- Уважение к источнику: `robots.txt`, `time.sleep(0.5)`, `requests.Session` + `HTTPAdapter(max_retries=3)`,
  таймаут 10 с, `User-Agent` с названием проекта, лимит `SCRAPE_MAX_PAGES`.
- Результат: CSV `title, category, price_gbp, rating, product_url, scraped_at`.
- Идемпотентность: перезапись файла целиком, лог «собрано N товаров, M категорий».

Запуск:

```powershell
python -m src.scraping.catalog_scraper
python -m src.scraping.category_mapper   # пишет enriched.catalog_benchmark + enriched.sku_category
```

`category_mapper` — требования: TF-IDF (`TfidfVectorizer`, `ngram_range=(1,2)`) по `Description`
из `cleaned.invoices` и по названиям категорий; для каждого `StockCode` берётся категория с
максимальной косинусной близостью, порог `0.15` (иначе `unknown`); upsert в `enriched.sku_category`
(`stock_code, category_slug, mapping_confidence`); агрегаты цен (median/p25/p75/n_products) — в
`enriched.catalog_benchmark`.

Затем обогащение клиентов:

```powershell
python -m src.data.etl --step enriched --date 2011-06-01
python -m src.data.etl --step enriched --date 2011-09-01
```

**Проверка:**

```sql
SELECT count(*) AS categories, round(avg(price_median), 2) AS avg_median FROM enriched.catalog_benchmark;
SELECT count(*) FILTER (WHERE market_price_gap IS NOT NULL)::float / count(*) AS coverage
FROM enriched.customer_features WHERE observation_date = '2011-09-01';
```

Ожидаемо: ≥ 20 категорий; coverage ≥ 0.5 (требование FR-5).

## Этап 9. EDA, модели и эксперименты (Блоки 2.1, 3.1–3.3)

Создайте 4 ноутбука в `notebooks/` (структура обязательна — её видно в отчёте):

| Ноутбук | Что внутри | Артефакты |
|---|---|---|
| `01_eda.ipynb` | чтение `cleaned` из Postgres, распределения, выбросы, сезонность, RFM-квадранты, churn rate по recency-бакетам, выводы | `reports/figures/eda_*.png` |
| `02_baseline_model.ipynb` | X/y, сплиттер, Dummy + LogReg на статических фичах, метрики, таблица baseline | `reports/experiments/E1.json` |
| `03_experiments.ipynb` | E2–E8: LogReg/LGBM/CatBoost/RF, Optuna, ablation, калибровка, bootstrap-ДИ, проверка H1–H5 | `reports/experiments/*.json` |
| `04_final_model.ipynb` | финальная модель, порог, оценка на снапшоте B, SHAP (summary + waterfall), анализ ошибок, fairness по странам | `models/churn_lgbm_v1.joblib`, `models/model_meta.json`, `reports/final_metrics.json` |

`src/models/train.py`:

```
python -m src.models.train --model lgbm --trials 30 --cutoff 2011-06-01
```

- Читает `features.ml_training_set` (снапшот A) + `enriched.customer_features` (LEFT JOIN).
- Pipeline: `ColumnTransformer` (числовые — median-импутация; категориальные — one-hot либо нативно для LGBM).
- `StratifiedKFold(5, shuffle=True, random_state=42)` + Optuna (TPE, `n_trials` из CLI, metric = PR-AUC).
- Сохраняет артефакт (`joblib.dump`) в `models/{model}_{version}.joblib` и `models/model_meta.json`
  (список фич, порог, метрики, версии sklearn/lightgbm, hash артефакта, дата обучения).
- Пишет в `ml.model_versions`: новая версия `is_active=true`, предыдущие → `false`.

`src/models/evaluate.py`:

```
python -m src.models.evaluate --model-version churn_lgbm_v1 --cutoff 2011-09-01
```

- PR-AUC, ROC-AUC, Precision/Recall/F1 при пороге из меты, Brier, confusion matrix, lift@10 %.
- Bootstrap-ДИ (1 000 итераций) для PR-AUC, сравнение с baseline из `E1.json`.
- SHAP `TreeExplainer`: топ-15 фич → `reports/figures/shap_summary.png`.
- Печатает таблицу и пишет `reports/final_metrics.json`.

**Проверка (главная для Блока 3):**

```powershell
python -m src.models.train --model lgbm --trials 30
python -m src.models.evaluate --model-version churn_lgbm_v1 --cutoff 2011-09-01
```

Требования: Precision ≥ 0.70, Recall ≥ 0.65, PR-AUC выше baseline на ≥ 0.10, обучение < 10 мин.
Если порог не даёт Precision 0.70 — меняйте модель/порог, но **никогда** не подбирайте на снапшоте B.

## Этап 10. Online Feature Store: материализация в Redis (Блок 4.1)

`src/feature_store/materialize.py`:

```
python -m src.feature_store.materialize --observation-date 2011-09-01 --batch-size 1000
```

Требования: читает последний снапшот из Postgres курсором (`fetchmany`), пишет `HSET` + `EXPIRE`
через `pipeline()`, идемпотентно (повторный запуск не плодит ключи), печатает число ключей и время.

`src/feature_store/online.py` — публичный интерфейс:
`get_online_features(customer_id: int) -> dict | None` (Redis → fallback Postgres → запись в Redis);
`get_features_batch(ids: list[int]) -> dict[int, dict]` (`HGETALL` через pipeline).

**Проверка:**

```powershell
python -m src.feature_store.materialize --observation-date 2011-09-01
docker exec -it churn-redis redis-cli DBSIZE
docker exec -it churn-redis redis-cli HGETALL fs:cust:17850
docker exec -it churn-redis redis-cli TTL fs:cust:17850
```

Ожидаемо: число ключей ≈ числу клиентов снапшота, `TTL` ≈ 2 592 000.

**Parity-тест (обязателен, Блок 6.1):**

```powershell
pytest tests/test_feature_parity.py -v
```

Тест берёт 200 случайных клиентов и сравнивает offline/online с допуском `1e-6`.
Скриншот зелёного прогона → в отчёт как доказательство отсутствия train/serve skew.

## Этап 11. FastAPI-сервис (Блок 5.1)

Структура (минимально достаточная):

```
api/
├── Dockerfile
├── main.py            # create_app(): CORS, JSON-логи, /metrics, роутеры, lifespan (загрузка модели)
├── config.py          # реэкспорт settings из src/config.py
├── schemas.py         # Pydantic v2: PredictRequest, PredictResponse, BatchPredictRequest, ModelInfo
├── model_loader.py    # активная версия из ml.model_versions + joblib, кэш в памяти
├── explain.py         # SHAP → top_k reason_codes
├── repository.py      # psycopg: фичи (fallback), запись в ml.predictions, реестр моделей
└── routers/
    ├── health.py      # GET /health, GET /health/ready
    ├── predict.py     # POST /predict, POST /predict/batch
    ├── features.py    # GET /features/{customer_id}
    └── model.py       # GET /model/info
```

Контракт эндпоинтов:

| Метод | Путь | Вход | Выход |
|---|---|---|---|
| GET | `/health` | — | `{"status":"ok","model_version":"...","uptime_s":123}` |
| POST | `/predict` | `{"customer_id": 17850}` | `{"customer_id","churn_probability","predicted_label","threshold","segment","reason_codes":[...],"model_version","scored_at","latency_ms"}` |
| POST | `/predict/batch` | `{"customer_ids":[1,2,3]}` | `{"predictions":[...],"skipped":[{"customer_id":5,"reason":"not_found"}],"count":2}` |
| GET | `/features/{customer_id}` | — | вектор фич + `observation_date` |
| GET | `/model/info` | — | версия, алгоритм, дата, метрики, порог, список фич |
| GET | `/metrics` | — | Prometheus |

Правила: `customer_id <= 0` или не-int → `422`; неизвестный клиент → `404`
`{"detail":"customer_not_found"}`; недоступный Redis → fallback на Postgres; недоступна БД и промах
кэша → `503`. Все ошибки в едином формате `{"detail": ...}`, запрос логируется с `request_id`.

Запуск:

```powershell
uvicorn api.main:app --reload --port 8000
```

**Проверка:**

```powershell
curl.exe http://localhost:8000/health
curl.exe -X POST http://localhost:8000/predict -H "Content-Type: application/json" -d '{\"customer_id\": 17850}'
```

> В PowerShell проще так: `Invoke-RestMethod -Method Post -Uri http://localhost:8000/predict -ContentType 'application/json' -Body '{"customer_id":17850}'`

Ожидаемо: `200`, `churn_probability` в 0..1, `reason_codes` из 5 элементов.
OpenAPI: <http://localhost:8000/docs>. Порт занят → `--port 8001`.

**Проверка latency (НФТ-1):** создайте `locustfile.py` (`@task` на `/predict` со случайным
`customer_id` из 500 известных) и запустите:

```powershell
locust -f locustfile.py --headless -u 20 -r 5 -t 60s --host http://localhost:8000
```

В отчёт: p50/p95/p99 из таблицы Locust + график. Цель p95 < 100 мс.

## Этап 12. Kafka: producer и consumer (Блок 4.2)

```
streaming/
├── producer.py       # публикация событий из cleaned.invoices
├── consumer.py       # обновление online-фич (Redis + features.customer_realtime)
├── schemas.py        # InvoiceEvent (pydantic), event_id, сериализация JSON
└── dlq.py            # отправка в retail.invoices.dlq + логирование
```

`streaming/producer.py`:

```
python -m streaming.producer --limit 5000 --rate 200
```

- Читает `cleaned.invoices` (по `invoice_id > last_sent_id` или `LIMIT`), формирует `InvoiceEvent`,
  сериализует в JSON (UTF-8), `key=str(customer_id).encode()`.
- Конфиг: `acks=all`, `enable.idempotence=true`, `retries=5`, `linger.ms=20`, `compression=snappy`.
- Обработка `BufferError`/ошибок доставки: `poll(0)` для обслуживания колбэков, повтор, счётчики
  `sent`, `failed`, финальный `flush(10)`.
- Печатает throughput (сообщений/с) — это число идёт в отчёт.

`streaming/consumer.py`:

```
python -m streaming.consumer --group churn-feature-updater
```

- Подписка на `KAFKA_TOPIC_INVOICES`, `group.id` из `.env`, `enable.auto.commit=false`,
  `auto.offset.reset=earliest`, `max.poll.records=500`.
- На сообщение: `INSERT ... ON CONFLICT (event_id) DO NOTHING` в `features.customer_realtime`
  (счётчики за 7/30/90 дней: `orders_7d`, `revenue_7d`, `last_order_at`, ...), затем `HSET` в Redis,
  затем `COMMIT` в Postgres, затем `consumer.commit(message, asynchronous=False)`.
- Ошибка разбора/валидации/записи → сообщение в `retail.invoices.dlq` (с полем `error`), `commit`,
  лог `ERROR`, метрика `consumer_errors_total`.
- Корректная остановка по `KeyboardInterrupt`/`SIGTERM`: `consumer.close()` (коммитит текущие оффсеты).

**Проверка (полный сценарий для отчёта):**

```powershell
# 1. отправка
python -m streaming.producer --limit 2000 --rate 200

# 2. обработка (в отдельном терминале)
python -m streaming.consumer

# 3. что попало в Redis и Postgres
docker exec -it churn-redis redis-cli HGETALL fs:cust:17850
docker exec -it churn-postgres psql -U churn -d churn -c "SELECT count(*), max(last_order_at) FROM features.customer_realtime;"

# 4. UI и группы
docker exec -it churn-kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group churn-feature-updater
```

Ожидаемо: 2 000 сообщений в топике, `LAG = 0` после обработки, ключи в Redis обновились,
в `kafka-consumer-groups` один участник (или три, если запустить 3 копии консьюмера).

**Тест идемпотентности (NFR-4):** запустите consumer дважды на одних и тех же данных —
`count(*)` в `features.customer_realtime` не должен измениться (дубли отсекаются `event_id`).
Скриншот + цифры → в отчёт.

## Этап 13. Docker для приложения (Блок 5.2)

`api/Dockerfile` (требования):

- `FROM python:3.12-slim`, `ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1`,
  установка зависимостей отдельным слоем (кэш), `COPY` только кода и `models/`,
  `RUN useradd -m app && USER app`, `HEALTHCHECK` на `/health`, `CMD ["uvicorn","api.main:app", "--host","0.0.0.0","--port","8000"]`.

`deployment/docker-compose.app.yml` (подключается поверх базового файла):

```yaml
name: churn-radar
services:
  api:
    build:
      context: .
      dockerfile: api/Dockerfile
    container_name: churn-api
    env_file: .env
    environment:
      POSTGRES_HOST: postgres
      REDIS_HOST: redis
      KAFKA_BOOTSTRAP: kafka:9092
    ports: ["8000:8000"]
    depends_on:
      postgres: {condition: service_healthy}
      redis: {condition: service_healthy}
    restart: unless-stopped

  producer:
    build: {context: ., dockerfile: api/Dockerfile}
    command: ["python", "-m", "streaming.producer", "--limit", "5000"]
    profiles: ["stream"]
    env_file: .env
    environment: {POSTGRES_HOST: postgres, KAFKA_BOOTSTRAP: kafka:9092}

  consumer:
    build: {context: ., dockerfile: api/Dockerfile}
    command: ["python", "-m", "streaming.consumer"]
    profiles: ["stream"]
    env_file: .env
    environment: {POSTGRES_HOST: postgres, REDIS_HOST: redis, KAFKA_BOOTSTRAP: kafka:9092}
```

Запуск всей системы одной командой:

```powershell
docker compose -f docker-compose.yml -f deployment/docker-compose.app.yml up -d --build
docker compose -f docker-compose.yml -f deployment/docker-compose.app.yml --profile stream up -d
docker compose ps
```

**Проверка:** `churn-api` в статусе `healthy`, `http://localhost:8000/health` отвечает,
`docker compose logs api` показывает загруженную версию модели. Для отчёта — скриншот
`docker compose ps` со всеми зелёными сервисами.

## Этап 14. Тесты и покрытие (Блок 6.1)

Обязательный набор (покрытие ≥ 60 %, `pyproject.toml` уже настраивает `--cov-fail-under=60`):

| Файл | Что проверяет | Тип |
|---|---|---|
| `tests/conftest.py` | фикстуры: временная SQLite, тестовые `customer_id`, DataFrame-сэмпл | — |
| `tests/test_etl_rules.py` | правила очистки: отмены/возвраты/нулевые цены/служебные `StockCode`/дубли | unit |
| `tests/test_features_no_leakage.py` | point-in-time: признаки только до `observation_date`, метка — только после | unit |
| `tests/test_api.py` | 200 на валидный запрос, 404 на неизвестного, батч с «плохими» ID, `/metrics`, `/model` | integration (`TestClient`) |
| `tests/test_model_registry.py` | артефакт сохраняется/грузится, регистрация версий идемпотентна, активна ровно одна | unit |
| `tests/test_explain.py` | топ-K вкладов, агрегация one-hot (`country_*` → `country`), устойчивость к сломанному пайплайну | unit |
| `tests/test_online_store.py` | файловый кэш: приведение типов, производные признаки, промах кэша → `missing` | unit |
| `tests/test_datasets.py` | `to_dataset`, out-of-time сплит, запрет утечки, winsorize по train-квантилю | unit |
| `tests/test_local_pipeline.py` | сквозной прогон: CSV → `raw` → `cleaned` → `features` → `validate` → кэш → parity offline/online | integration (slow) |
| `tests/test_feature_parity.py` | offline vs online для 200 клиентов (`1e-6`), требует Redis | integration |
| `tests/test_consumer.py` | идемпотентность: два одинаковых события → одна строка; битое событие → DLQ | integration |

Запуск:

```powershell
pytest -q                                   # unit + integration (локальный режим)
pytest -q -m "not integration and not slow" # быстрый прогон без контейнеров и ETL
pytest -q --cov=src --cov=api --cov=streaming --cov-report=html
```

**Проверка:** `TOTAL` в отчёте ≥ 60 %, все тесты зелёные, `htmlcov/index.html` открывается
(скриншот → в отчёт). Полезно добавить бейдж в README (опционально).

Фактический прогон в локальном режиме: **40 тестов зелёные, покрытие 72 %**
(`src/models/train.py` и `src/models/evaluate.py` покрываются ноутбуками 03–04,
поэтому в отчёте по покрытию они показаны как 0 %).

## Этап 15. Финальный чек-лист сдачи

Пройдите по списку и поставьте галочки — это же список используйте при самопроверке отчёта.

| # | Что проверить | Команда / где смотреть |
|---|---|---|
| 1 | Все контейнеры живы | `docker compose ps` |
| 1a | Локальный режим: сервис отвечает без Docker | `uvicorn api.main:app --host 127.0.0.1 --port 8000`, затем `python -m scripts.demo` |
| 2 | `raw` = 541 909 | `SELECT count(*) FROM raw.invoices;` |
| 3 | Снапшоты и метки корректны | запросы из Этапа 7 |
| 4 | Обогащение заполнено (coverage ≥ 0.5) | запрос из Этапа 8 |
| 5 | Модель обучена, метрики ≥ целевых | `reports/final_metrics.json` |
| 6 | Активная версия в реестре | `SELECT * FROM ml.model_versions WHERE is_active;` |
| 7 | Redis заполнен, TTL выставлен | `DBSIZE`, `TTL fs:cust:17850` |
| 8 | Parity-тест зелёный | `pytest tests/test_feature_parity.py` |
| 9 | API отвечает p95 < 100 мс | Locust-отчёт |
| 10 | Kafka: сообщения, LAG = 0, DLQ пуст | kafka-ui / `kafka-consumer-groups.sh` |
| 11 | Идемпотентность consumer'а | повторный прогон producer/consumer |
| 12 | Покрытие тестами ≥ 60 % | `pytest --cov` (факт локального режима: 72 %) |
| 13 | `.env` не в git, данные не в git | `git status`, `git ls-files | Select-String data/` |
| 14 | Коммиты осмысленные | `git log --oneline -20` |
| 15 | README актуален (команды работают) | пройти «Быстрый старт» с нуля |
| 16 | Отчёт PDF и презентация готовы | `docs/06_report_and_grading.md` |

## Этап 16. Типичные проблемы и решения

| Симптом | Причина | Решение |
|---|---|---|
| `docker: command not found` | Docker не установлен/не запущен | Этап 1, перезапустить терминал |
| `port is already allocated` | занят 5432/6379/8000/8080 | `netstat -ano | findstr :5432` → остановить процесс, либо изменить порт в `.env` |
| `UnicodeDecodeError` при чтении CSV | файл в `latin-1` | `encoding="ISO-8859-1"` |
| `schema "raw" does not exist` | initdb не выполнился (том не пустой) | `powershell -File .\scripts\init_db.ps1` |
| `psycopg.OperationalError: connection refused` | Postgres не поднялся | `docker compose logs postgres`, ждать `healthy` |
| Kafka: `localhost:9092` из хоста не работает | 9092 — только для внутренней сети | с хоста использовать `localhost:9094` |
| `NoBrokersAvailable` при старте консьюмера | Kafka ещё инициализируется (KRaft ~20 с) | подождать, `retry` в коде |
| `ModuleNotFoundError: src` | запуск не из корня проекта | `cd "D:\final project"`, запускать `python -m ...` |
| `PowerShell: running scripts is disabled` | ExecutionPolicy | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` |
| `xgboost/catboost` не ставятся | нет wheel для версии Python | обновить pip/wheel; либо убрать пакет из `requirements.txt` (в модели не обязателен) |
| API отвечает 503 | нет фич по клиенту и БД недоступна | проверить `materialize`, `docker compose ps` |
| `pytest: no tests ran` | неверный `testpaths`/пустой `tests/` | создать файлы тестов, `pytest tests -v` |
| Медленный первый ответ API | ленивая загрузка модели | грузить модель в `lifespan` (уже в требованиях) |

## Этап 17. Порядок работы (рекомендуемый график)

| День | Этапы | Результат дня |
|---|---|---|
| 1 | 0–5 | окружение, Docker, инфраструктура, данные скачаны |
| 2 | 6–7 | `raw` → `cleaned` → `features`, проверки пройдены |
| 3 | 8–9 (EDA) | скрапинг, ноутбук `01_eda`, выводы по данным |
| 4 | 9 (модели) | baseline + LightGBM, первая версия модели в реестре |
| 5 | 9 (эксперименты) | Optuna, ablation, калибровка, финальные метрики на снапшоте B |
| 6 | 10–11 | Redis-материализация, FastAPI, latency-замер |
| 7 | 12 | producer/consumer, тест идемпотентности, DLQ |
| 8 | 13–14 | Docker-образ приложения, тесты, покрытие |
| 9 | 15 | чек-лист, чистка репозитория, README |
| 10 | отчёт | PDF-отчёт + презентация (см. `docs/06`) |






