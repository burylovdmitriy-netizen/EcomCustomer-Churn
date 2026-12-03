# Код проекта (карта модулей)

Документация в `docs/`, инструкция по этапам — `docs/05_runbook.md`.
Здесь зафиксированы контракты модулей, чтобы реализация и документация не расходились.

```
src/
├── config.py              # Settings (pydantic-settings), DSN, пути, пороги
├── logging_conf.py        # JSON-логи, request_id
├── db.py                  # SQLAlchemy-движок (PostgreSQL | SQLite), read/write, audit
├── data/
│   ├── load_raw.py        # CSV/XLSX -> raw.invoices + audit.load_runs
│   ├── etl.py             # CLI: --step clean|features|enriched|all
│   └── validate.py        # data quality checks (docs/04, раздел 7)
├── features/
│   └── snapshot.py        # point-in-time снапшот, метки, витрина, производные признаки
├── models/
│   ├── datasets.py        # чтение features.ml_training_set, сплит по датам, winsorize
│   ├── train.py           # кандидаты, time-based валидация, порог, реестр
│   ├── evaluate.py        # метрики, подбор порога, PR-кривая, отчёты
│   ├── explain.py         # топ-K вкладов признаков (SHAP/coef)
│   ├── predict.py         # ChurnModel: единая точка скоринга для API и стриминга
│   └── registry.py        # активная версия модели, артефакты joblib
├── feature_store/
│   ├── materialize.py     # offline -> online (Redis или файловый кэш)
│   └── online.py          # get_online_features: redis -> cache -> db
└── scraping/
    ├── catalog_scraper.py # сбор каталога -> data/scraped/*.csv (этап enriched)
    └── category_mapper.py # TF-IDF маппинг StockCode -> категория -> enriched.*
```

## Единые правила

1. Все модули запускаются как `python -m src.<...>` из корня проекта.
2. Настройки — только через `src.config.settings` (не `os.environ` напрямую).
3. Никаких секретов в коде: только `.env`.
4. Любая запись в БД логируется в `audit.load_runs` (stage, rows, status).
5. Функции чтения фич возвращают `dict[str, float | int | str]` — формат, который  понимают и модель, и Redis (все значения хранятся как строки, числа кастуются в API).
