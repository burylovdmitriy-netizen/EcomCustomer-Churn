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

Адреса: Kafka UI — <http://localhost:8080>, PostgreSQL — `localhost:5432`,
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
├── scripts/                       # init_db.ps1, download_data.ps1, render_diagrams.py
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
| 2.1 Загрузка + EDA + очистка | 10 | 🟡 SQL-слои готовы; загрузка и EDA — runbook, шаги 4–6 |
| 2.2 Слои данных | 10 | ✅ DDL и функции: `sql/schema.sql`, `sql/layers.sql` |
| 3.1–3.3 ML | 25 | ⬜ ноутбуки 01–04 по плану `docs/03_experiments_plan.md` |
| 4.1 Feature Store | 7 | 🟡 offline готов (Postgres), online (Redis) — runbook, шаг 10 |
| 4.2 Kafka | 8 | 🟡 инфраструктура готова, producer/consumer — runbook, шаг 12 |
| 5.1 FastAPI | 7 | ⬜ runbook, шаг 11 |
| 5.2 Docker Compose | 8 | 🟡 инфраструктура готова, сервисы приложения — шаг 13 |
| 6.1 Тесты ≥ 60 % | 5 | ⬜ runbook, шаг 14 |
| 6.2 Документация и Git | 5 | 🟡 README и docs готовы, коммиты — шаг 2 и 15 |

Следующий шаг: `docs/05_runbook.md`, «Этап 1 — окружение».

