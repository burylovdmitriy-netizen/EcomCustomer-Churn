# Код проекта (карта модулей)

Документация в `docs/`, инструкция по этапам — `docs/05_runbook.md`.
Здесь зафиксированы контракты модулей, чтобы реализация и документация не расходились.

```
src/
├── config.py              # Settings (pydantic-settings), dsn, пути
├── logging_conf.py        # JSON-логи, request_id
├── db.py                  # пул psycopg, helpers execute/executemany/copy
├── data/
│   ├── load_raw.py        # CSV -> raw.invoices (COPY) + audit.load_runs
│   ├── etl.py             # CLI: --step clean|features|enriched|all
│   └── validate.py        # data quality checks (docs/04, раздел 7)
├── models/
│   ├── datasets.py        # чтение features.ml_training_set, сплиттеры
│   ├── train.py           # обучение + Optuna + реестр ml.model_versions
│   ├── evaluate.py        # метрики на out-of-time + SHAP + артефакты
│   └── registry.py        # активная версия модели, запись метрик
├── feature_store/
│   ├── materialize.py     # Postgres -> Redis (HSET/EXPIRE, pipeline)
│   └── online.py          # get_online_features, get_features_batch
└── scraping/
    ├── catalog_scraper.py # сбор каталога -> data/scraped/*.csv
    └── category_mapper.py # TF-IDF маппинг StockCode -> категория -> enriched.*
```

## Единые правила

1. Все модули запускаются как `python -m src.<...>` из корня проекта.
2. Настройки — только через `src.config.settings` (не `os.environ` напрямую).
3. Никаких секретов в коде: только `.env`.
4. Любая запись в БД логируется в `audit.load_runs` (stage, rows, status).
5. Функции чтения фич возвращают `dict[str, float | int | str]` — формат, который
   понимают и модель, и Redis (все значения хранятся как строки, числа кастуются в API).
