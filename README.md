# Retail Churn Radar — сервис прогнозирования оттока клиентов интернет-магазина

Итоговая аттестация по курсу «Инженер-архитектор в сфере искусственного интеллекта».

Репозиторий: https://github.com/burylovdmitriy-netizen/EcomCustomer-Churn.git

Система предсказывает вероятность того, что клиент не совершит ни одной покупки в течение 90 дней после даты наблюдения, и отдаёт предсказание через REST API с объяснением (SHAP) в режиме онлайн, используя признаки из Feature Store (offline + online).

---

## Быстрый старт: локальный запуск со скачиванием данных (без Docker)

Минимальный сценарий «скачал репозиторий → скачал данные → получил предсказание API».
Docker, PostgreSQL, Redis и Kafka не нужны: хранилище — SQLite `data/local.db`,
онлайн-фичи — файловый кэш `data/processed/feature_cache.json`.

```powershell
# 0. Код (или скачать ZIP и перейти в папку EcomCustomer-Churn-main)
git clone https://github.com/burylovdmitriy-netizen/EcomCustomer-Churn.git
cd EcomCustomer-Churn

# 1. Окружение
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass   # если .ps1-скрипты заблокированы
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env

# 2. Данные: UCI Online Retail -> data\raw\data.csv
pip install kaggle
#    токен: https://www.kaggle.com/settings -> API -> Create New Token,
#    файл kaggle.json положить в %USERPROFILE%\.kaggle\kaggle.json
.\scripts\download_data.ps1
#    без Kaggle-токена: скачать датасет вручную (Kaggle carrie1/ecommerce-data или UCI)
#    и положить CSV как data\raw\data.csv

# 3. Пайплайн: raw -> cleaned -> features -> модель -> online-фичи
python -m src.data.load_raw
python -m src.data.etl --step clean
python -m src.data.etl --step features --skip-validate
python -m src.models.train
python -m src.feature_store.materialize --observation-date 2011-09-01

# 4. API (окно оставить открытым)
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000

# 5. Во втором окне (venv активирован) — проверка
python -m scripts.demo            # сквозной smoke-прогон, отчёт reports\demo_report.json
curl.exe -s http://localhost:8000/health
'{"customer_id": 17850}' | Set-Content -Encoding ascii predict.json
curl.exe -s -X POST http://localhost:8000/predict -H "Content-Type: application/json" --data-binary "@predict.json"
```

Ожидаемые результаты на датасете Online Retail (out-of-time снапшот `2011-09-01`):

- `raw → cleaned`: 541 909 строк сырья → 390 857 счетов, 4 334 клиента;
- `features`: 7 дат наблюдения (2011-03-01 … 2011-09-01), снапшот/метки/training — по 18 266 строк;
- `models/`: артефакт `logreg_*.joblib` + запись в реестре, PR-AUC 0.644 / ROC-AUC 0.746, порог 0.6033;
- `GET /health` → `status: ok`; `POST /predict` для клиента 17850 → вероятность 0.667 (`high`), p95 < 100 мс.

Дальше: Swagger UI — <http://localhost:8000/docs>; полный стек в Docker (PostgreSQL + Redis + Kafka +
API в контейнере) — см. §6; автотесты — `ruff check .` и `pytest` (часть тестов пропускается,
если не подняты Redis/Kafka).

---

## 1. Ключевые параметры

| Параметр | Значение |
|---|---|
| Бизнес-задача | Снизить отток за счёт точечных удержаний (retention-кампании) |
| ML-задача | Бинарная классификация: `is_churned` (1 — нет покупок в окне 90 дней) |
| Единица анализа | клиент (`CustomerID`) на дату наблюдения (`observation_date`) |
| Датасет | UCI Online Retail — Kaggle `carrie1/ecommerce-data` (541 909 строк, 2010-12-01 … 2011-12-09) |
| Train-снапшот | `2011-06-01` (история до cutoff, метка в окне 90 дней) |
| Test-снапшот (out-of-time) | `2011-09-01` |
| Целевые ML-метрики | Precision ≥ 0.70, Recall ≥ 0.65, PR-AUC — основная метрика сравнения моделей |
| Целевая latency | p95 < 100 мс на один запрос скоринга |
| Стек | Python 3.12, PostgreSQL 16, Redis 7, Kafka 3.9 (KRaft), FastAPI, Docker Compose |
| Модели | LogReg → RandomForest → LightGBM → CatBoost + Optuna, финал — бустинг + калибровка |

## 2. Быстрый старт (инфраструктура)

```powershell
# из корня проекта (папка EcomCustomer-Churn), окружение из шага 1 верхнего раздела уже создано

# 1. Виртуальное окружение
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. Переменные окружения
Copy-Item .env.example .env

# 3. Инфраструктура: PostgreSQL + Redis + Kafka + Kafka UI
docker compose up -d

# 4. Проверка, что контейнеры живы
docker compose ps

# 5. Схемы и функции БД (на пустом томе применяются автоматически)
.\scripts\init_db.ps1
```

Проверка после шага 5:

```powershell
docker exec -it churn-postgres psql -U churn -d churn -c "\dn"
```

Ожидаемый вывод: схемы `raw`, `cleaned`, `features`, `enriched`, `ml`, `audit`.

Адреса: Kafka UI — <http://localhost:8080>, PostgreSQL — `localhost:5433`
(порт 5433, чтобы не конфликтовать с локальным сервером; внутри compose — 5432),
Redis — `localhost:6379`, Kafka bootstrap с хоста — `localhost:9094`.

## 3. Структура проекта

```
final project/
├── README.md                      # этот файл
├── requirements.txt               # зависимости проекта
├── pyproject.toml                 # конфигурация pytest / coverage / ruff
├── docker-compose.yml             # PostgreSQL + Redis + Kafka + Kafka UI
├── .env.example                   # шаблон переменных окружения
├── .gitignore
│
├── data/
│   ├── raw/                       # исходный CSV (не коммитится)
│   ├── processed/                 # промежуточные выгрузки
│   ├── samples/                   # маленькие срезы для тестов
│   └── scraped/                   # результат веб-скрапинга каталога
│
├── sql/
│   ├── schema.sql                 # DDL: схемы, таблицы, индексы, ограничения
│   ├── layers.sql                 # SQL-функции заполнения слоёв + backfill
│   └── queries.sql                # аналитические запросы для EDA и проверок
│
├── notebooks/                     # 01 EDA, 02 baseline, 03 эксперименты, 04 финал
├── src/                           # data / features / models / feature_store / streaming / scraping
├── api/                           # FastAPI-сервис скоринга
├── streaming/                     # producer / consumer для Kafka
├── tests/                         # unit + интеграционные тесты
├── deployment/                    # Dockerfile, docker-compose.app.yml, версии окружения модели
├── models/                        # артефакты моделей (не коммитятся)
├── reports/                       # метрики, графики, отчёты экспериментов
└── scripts/                       # init_db.ps1, download_data.ps1, render_diagrams.py, eda_profile.py, ablation_features.py, leak_experiment.py
```

## 4. Данные и лицензия

- Источник: UCI ML Repository «Online Retail» (2015). Зеркало на Kaggle — `carrie1/ecommerce-data`.
- Лицензия набора — public domain / CC0; проверьте карточку датасета перед публикацией репозитория.
- Данные **не коммитятся** (`data/raw/` в `.gitignore`), воспроизводятся командой `scripts/download_data.ps1`.
- Персональных данных нет: `CustomerID` — анонимный суррогатный идентификатор.

## 5. Статус готовности по блокам

| Блок | Баллы | Статус |
|---|---|---|
| 1.1 Требования | 5 | ✅ бизнес- и ML-метрики, ФТ/НФТ и критерии приёмки — §1 |
| 1.2 Архитектура | 5 | ✅ компоненты и потоки — §6–§8, диаграммы: `python -m scripts.render_diagrams` (PNG в `reports/diagrams/`) |
| 1.3 Эксперименты и A/B | 5 | ✅ гипотезы H1–H5, дизайн валидации и ablation H1 — `python -m scripts.ablation_features` |
| 2.1 Загрузка + EDA + очистка | 10 | 🟡 конвейер `raw → cleaned → features` работает на реальных данных (541 909 строк), терминальный профиль — `python -m scripts.eda_profile`; EDA-ноутбук — следующий шаг |
| 2.2 Слои данных | 10 | ✅ DDL и функции: `sql/schema.sql`, `sql/layers.sql`, pandas-эквиваленты в `src/features/snapshot.py` |
| 3.1–3.3 ML | 25 | 🟡 модель обучена и версионирована (`logreg`, PR-AUC 0.644 на out-of-time 2011-09-01; time-based валидация по 7 срезам), ablation H1 воспроизводится командой `python -m scripts.ablation_features`, контрпример утечки (B-0/B-1/B-2, PR-AUC до 1.0000) — `python -m scripts.leak_experiment`; ноутбуки 01–04 — следующий шаг |
| 4.1 Feature Store | 7 | ✅ offline (Postgres/SQLite) + online (Redis/файловый кэш), материализация, top-фичи в ответе API |
| 4.2 Kafka | 8 | ✅ `streaming/` producer/consumer + DLQ + дедуп по `event_id`; e2e в Docker: 5 000 событий → 238 клиентов в `customer_realtime`, повторный прогон → 0 новых применений, `LAG = 0` |
| 5.1 FastAPI | 7 | ✅ `/health`, `/model`, `/features/{id}`, `/predict`, `/predict/batch`, `/predictions/recent`, `/metrics` |
| 5.2 Docker Compose | 8 | ✅ `api/Dockerfile`, `deployment/docker-compose.app.yml` (api, registry, materialize, kafka-init, producer, consumer) |
| 6.1 Тесты | 5 | ✅ 94 теста: 90 зелёных, 4 пропущено (parity с Redis и Kafka-интеграция), покрытие 76.9 % (порог 60 % в `pyproject.toml`), включая сквозной тест локального пайплайна, тесты очистки online-хранилища и тесты экспорта CSV для отдельного контейнера обучения |
| 6.2 Документация и Git | 5 | 🟡 README актуален, коммиты по этапам |

## 6. Проверка на своих данных: полный стек в Docker

Сценарий прогнан целиком на одной машине (Docker Desktop под Windows): инфраструктура,
API и стриминг — в контейнерах, обучение — на хосте. Фактические числа ниже получены
на реальном датасете, а не из ноутбуков.

```powershell
# 1. Инфраструктура + схема и SQL-функции (идемпотентно)
docker compose up -d
.\scripts\init_db.ps1

# 2. Данные: raw -> cleaned -> features -> проверки качества
python -m src.data.load_raw
python -m src.data.etl --step clean
python -m src.data.etl --step features
python -m src.data.validate

# 3. Обучение: кандидаты lgbm/logreg/hgb, out-of-time тест 2011-09-01
python -m src.models.train

# 4. Online-фичи и приложение: materialize -> registry -> api
docker compose -f docker-compose.yml -f deployment/docker-compose.app.yml `
    --profile jobs run --rm materialize
docker compose -f docker-compose.yml -f deployment/docker-compose.app.yml up -d --build

# 5. Скоринг
curl.exe -s http://localhost:8000/health
curl.exe -s -X POST http://localhost:8000/predict `
    -H "Content-Type: application/json" --data-binary "@predict.json"   # {"customer_id": 17850}
```

| Шаг | Фактический результат |
|---|---|
| `raw → cleaned` | 541 909 строк сырья → 390 857 счетов, 8 872 возврата, 4 334 клиента |
| `features` | 7 дат наблюдения (2011-03-01 … 2011-09-01), снапшот/метки/training — по 18 266 строк |
| churn rate по датам | 0.433 / 0.456 / 0.465 / 0.506 / 0.508 / 0.442 / 0.439 |
| `validate` | 16/16 проверок пройдено, отчёт `reports/dq_report.json` |
| Модель | `logreg_20261207T0819`: PR-AUC 0.6444, ROC-AUC 0.7457, precision 0.643 / recall 0.590 при пороге 0.6033, lift@10 % 1.583 |
| Реестр | `ml.model_versions`: активная версия ровно одна, `trained_at` — реальное время обучения версии |
| Online store | 3 314 ключей `fs:cust:*` на дату 2011-09-01, TTL 30 дней; материализация удалила 24 ключа прошлых дат |
| API | клиент 17850 → вероятность 0.667211 (`high`), 60 мс на первый запрос; `/predict/batch` — 3 клиента за 63 мс |
| Kafka | producer 5 000 событий (3 764 msg/s), consumer: 3 000 применено + 2 000 дублей отсеяно, повторный прогон — 0 событий, `LAG = 0` по всем партициям |
| Тесты | `ruff` без замечаний, `pytest` — 90 зелёных из 94 (4 пропущено), покрытие 76.9 % |

Адреса после запуска: API — <http://localhost:8000/docs>, Kafka UI — <http://localhost:8080>,
Postgres — `localhost:5433`, Redis — `localhost:6379`.

Версии библиотек, на которых обучены артефакты в `models/`, зафиксированы в
`deployment/model_environment.txt`, а версия `scikit-learn` в образе API совпадает с ней
(`deployment/requirements-api.txt`) — иначе при загрузке модели появляется
`InconsistentVersionWarning` и предсказания могут разойтись с хостом.

## 7. Локальный режим без Docker (проверенный сценарий)

Тот же код работает без Docker: SQLite `data/local.db` + файловый кэш
`data/processed/feature_cache.json`, те же контракты API.

```powershell
python -m src.data.load_raw
python -m src.data.etl --step clean
python -m src.data.etl --step features --skip-validate
python -m src.models.train
python -m src.feature_store.materialize --observation-date 2011-09-01
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
python -m scripts.demo            # smoke-демонстрация + reports/demo_report.json
```

Полученные результаты (модель `logreg_20261203T0834`, out-of-time снапшот `2011-09-01`):

| Метрика | Значение |
|---|---|
| PR-AUC / ROC-AUC | 0.644 / 0.746 |
| Precision / Recall при пороге 0.6033 | 0.643 / 0.590 |
| Lift@10 % | 1.58 |
| Latency `/predict` (60 последовательных запросов) | p50 35 мс, p95 80 мс, max 158 мс (цель p95 < 100 мс — выполнена) |
| Батч `/predict/batch` (18 клиентов) | 49.5 мс, 2.75 мс/клиент (векторные преобразования вместо построчного цикла) |

Полный отчёт демонстрации: `reports/demo_report.json` (health, метрики модели,
предсказания с объяснениями, SLA-замер, журнал `ml.predictions`).

Docker-путь (registry, API в контейнере, Kafka-стриминг) проверен отдельно — см. §6.

## 8. Отдельный контейнер обучения (`D:\TRAIN_DOKER`)

Для сценария «обучить модель по выгрузке витрины, без инфраструктуры» рядом с проектом
собран автономный образ: ML-код проекта + CSV-выгрузка `features.ml_training_set`.
Внутри нет PostgreSQL, Kafka, Redis и API — только обучение и печать метрик.

```powershell
# 1. Выгрузить витрину в CSV (из корня проекта)
$env:DATABASE_URL='sqlite:///D:/final project/data/local.db'
python -m scripts.export_training_csv --out D:\TRAIN_DOKER\data\ml_training_set.csv

# 2. Собрать образ и обучить
cd D:\TRAIN_DOKER
.\run_train.bat                      # или: powershell -ExecutionPolicy Bypass -File .\run_train.ps1
# вручную:
docker build -t churn-train:local .
docker run --rm -v "${PWD}\models:/app/models" -v "${PWD}\reports:/app/reports" churn-train:local
```

Контейнер читает CSV, подменяет `src.models.datasets.load_training_set` на этот датафрейм,
обучает кандидатов (`lgbm`/`logreg`/`hgb`), фиксирует порог по валидационному снапшоту и печатает
в консоль итоговую таблицу out-of-time метрик. Артефакты монтируются на хост:
`models/<версия>.joblib`, `reports/metrics_<версия>.json`, `reports/pr_curve_<версия>.png`;
реестр моделей в БД не используется (`register=False`). Параметры обучения: `--select`, `--test-date`,
`--train-date`, `--folds`, `--csv` — подробности в `D:\TRAIN_DOKER\README.md`.

Проверенный прогон на выгрузке из `features.ml_training_set` (18 266 строк, 7 дат, 34 признака):

| Метрика (out-of-time `2011-09-01`) | Значение |
|---|---|
| PR-AUC / ROC-AUC | 0.644 / 0.746 |
| Precision / Recall при пороге 0.6033 | 0.643 / 0.590 |
| F1 / Brier | 0.615 / 0.203 |
| Lift@10 % | 1.58 |
| Размер теста | 3 314 клиентов, базовый отток 0.439 |

Метрики совпадают с хост-прогоном (`python -m src.models.train`), т.е. образ воспроизводит
обучение проекта один-в-один.


