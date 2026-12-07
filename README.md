# Retail Churn Radar — сервис прогнозирования оттока клиентов интернет-магазина

Итоговая аттестация по курсу «Инженер-архитектор в сфере искусственного интеллекта».
**Выбранный вариант: А — E-commerce, Customer Churn Prediction.**

Система предсказывает вероятность того, что клиент не совершит ни одной покупки
в течение 90 дней после даты наблюдения, и отдаёт предсказание через REST API
с объяснением (SHAP) в режиме онлайн, используя признаки из Feature Store (offline + online).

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
| Документация | `docs/` (требования, архитектура, эксперименты, слои данных, runbook, отчёт) |

## 2. Быстрый старт (инфраструктура)

> Полная пошаговая инструкция со всеми командами и проверками — `docs/05_runbook.md`.

```powershell
cd "D:\final project"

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
├── scripts/                       # init_db.ps1, download_data.ps1, render_diagrams.py, render_report.py
└── docs/                          # проектная документация + architecture.png, logic_flow.png
```

## 4. Документация

| Файл | Содержание | Закрывает |
|---|---|---|
| `docs/01_business_requirements.md` | Формализация задачи, бизнес- и ML-метрики, ФТ/НФТ, критерии приёмки | 1.1 |
| `docs/02_architecture.md` | Архитектурная диаграмма, компоненты, обоснование технологий (ADR) | 1.2 |
| `docs/03_experiments_plan.md` | Гипотезы H1–H5, дизайн валидации, A/B-тест с расчётом мощности | 1.3 |
| `docs/04_data_layers.md` | Датасет, правила очистки, слои `raw→cleaned→features→enriched`, контракт фич, Kafka-контракт | 2.1, 2.2, 4.1, 4.2 |
| `docs/05_runbook.md` | Пошаговая инструкция: установка, данные, ETL, обучение, API, стриминг, тесты | все |
| `docs/06_report_and_grading.md` | Структура PDF-отчёта и презентации, чек-лист 100 баллов, вопросы на защите | отчёт, защита |

## 5. Данные и лицензия

- Источник: UCI ML Repository «Online Retail» (2015). Зеркало на Kaggle — `carrie1/ecommerce-data`.
- Лицензия набора — public domain / CC0; проверьте карточку датасета перед публикацией репозитория.
- Данные **не коммитятся** (`data/raw/` в `.gitignore`), воспроизводятся командой `scripts/download_data.ps1`.
- Персональных данных нет: `CustomerID` — анонимный суррогатный идентификатор.

## 6. Статус готовности по блокам

| Блок | Баллы | Статус |
|---|---|---|
| 1.1 Требования | 5 | ✅ `docs/01_business_requirements.md` |
| 1.2 Архитектура | 5 | ✅ `docs/02_architecture.md` + PNG `docs/architecture.png`, `docs/logic_flow.png` (генератор `scripts/render_diagrams.py`, см. §8) |
| 1.3 Эксперименты и A/B | 5 | ✅ `docs/03_experiments_plan.md` |
| 2.1 Загрузка + EDA + очистка | 10 | 🟡 конвейер `raw → cleaned → features` работает на реальных данных (541 909 строк), EDA-ноутбук — следующий шаг |
| 2.2 Слои данных | 10 | ✅ DDL и функции: `sql/schema.sql`, `sql/layers.sql`, pandas-эквиваленты в `src/features/snapshot.py` |
| 3.1–3.3 ML | 25 | 🟡 модель обучена и версионирована (`logreg`, PR-AUC 0.644 на out-of-time 2011-09-01; time-based валидация по 7 срезам), ноутбуки 01–04 — следующий шаг |
| 4.1 Feature Store | 7 | ✅ offline (Postgres/SQLite) + online (Redis/файловый кэш), материализация, top-фичи в ответе API |
| 4.2 Kafka | 8 | ✅ `streaming/` producer/consumer + DLQ + дедуп по `event_id`; e2e в Docker: 5 000 событий → 238 клиентов в `customer_realtime`, повторный прогон → 0 новых применений, `LAG = 0` |
| 5.1 FastAPI | 7 | ✅ `/health`, `/model`, `/features/{id}`, `/predict`, `/predict/batch`, `/predictions/recent`, `/metrics` |
| 5.2 Docker Compose | 8 | ✅ `api/Dockerfile`, `deployment/docker-compose.app.yml` (api, registry, materialize, kafka-init, producer, consumer) |
| 6.1 Тесты | 5 | ✅ 67 тестов: 64 зелёных, 3 пропущено (parity с Redis), покрытие 73.5 % (порог 60 % в `pyproject.toml`), включая сквозной тест локального пайплайна, тесты очистки online-хранилища и сборки HTML-отчёта |
| 6.2 Документация и Git | 5 | 🟡 README, `docs/01–07` готовы, коммиты по этапам |

## 7. Проверка на своих данных: полный стек в Docker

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
| Тесты | `ruff` без замечаний, `pytest` — 67 тестов: 64 зелёных (3 пропущено), покрытие 73.5 % |

Адреса после запуска: API — <http://localhost:8000/docs>, Kafka UI — <http://localhost:8080>,
Postgres — `localhost:5433`, Redis — `localhost:6379`.

Версии библиотек, на которых обучены артефакты в `models/`, зафиксированы в
`deployment/model_environment.txt`, а версия `scikit-learn` в образе API совпадает с ней
(`deployment/requirements-api.txt`) — иначе при загрузке модели появляется
`InconsistentVersionWarning` и предсказания могут разойтись с хостом.

### Самопроверка одной командой

Отдельный скрипт проходит по всем слоям и печатает PASS/FAIL с фактическими числами —
это ответ на вопрос «как убедиться, что всё работает», не прибегая к ручному обходу:

```powershell
.\scripts\verify_stack.ps1                            # 12 проверок, код возврата 0 = всё ок
.\scripts\verify_stack.ps1 -SkipTests -SkipStream     # только запущенные сервисы, быстро
```

Проверяются: контейнеры и healthcheck → схемы PostgreSQL → объём слоёв
`raw/cleaned/features` → `reports/dq_report.json` → реестр `ml.model_versions`
(ровно одна активная версия, дата обучения, а не диапазон) → артефакт
`models/<version>.joblib` → ключи и TTL в Redis → `/health` → `/predict`
(вероятность, источник фич, объяснение, версия модели) → журнал `ml.predictions` →
Kafka (топик, `customer_realtime`, LAG группы) → `ruff` + `pytest`.
Каждый пункт — реальный запрос к БД, Redis, API или Kafka; провал печатает
подсказку, как починить. Единственное изменение, которое скрипт оставляет, —
одна запись в `ml.predictions` от проверочного `/predict`.

## 8. Локальный режим без Docker (проверенный сценарий)

Тот же код работает без Docker: SQLite `data/local.db` + файловый кэш
`data/processed/feature_cache.json`, те же контракты API (подробности — `docs/07_local_mode.md`).

```powershell
python -m src.data.load_raw
python -m src.data.etl --step clean
python -m src.data.etl --step features --skip-validate
python -m src.models.train
python -m src.feature_store.materialize --observation-date 2011-09-01
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
python -m scripts.demo            # smoke-демонстрация: JSON + HTML-отчёт в reports/
python -m scripts.render_report --open   # пересобрать HTML из свежего JSON и открыть в браузере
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

Тот же отчёт в читаемом виде — `reports/demo_report.html`: KPI-карточки, диаграммы
(метрики с базовым уровнем, матрица ошибок, вероятности клиентов против порога,
вклады признаков, перцентили задержки), сравнение всех обученных алгоритмов
(PR-AUC/ROC-AUC по версиям из реестра с пометкой активной) и таблица предсказаний.
Демо дополнительно забирает `GET /model/versions`, поэтому в отчёте видны не только
активная модель, но и проигравшие кандидаты — `logreg`, `lgbm`, `hgb`.
Страница самодостаточная — стили и SVG внутри файла, ни интернета, ни внешних картинок
не требуется; открывается двойным щелчком и печатается в PDF из браузера.
Собирается автоматически в конце `python -m scripts.demo`
(или отдельно: `python -m scripts.render_report`, `--open` — сразу открыть).

Docker-путь (registry, API в контейнере, Kafka-стриминг) проверен отдельно — см. §7.


