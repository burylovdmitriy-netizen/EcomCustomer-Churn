# syntax=docker/dockerfile:1
# ---------------------------------------------------------------------------
# API-образ Retail Churn Radar (Блок 5.2).
# Контекст сборки — корень репозитория:
#   docker build -f api/Dockerfile -t churn-radar-api:local .
#   docker compose -f docker-compose.yml -f deployment/docker-compose.app.yml up -d --build
#
# В образ попадает только runtime-часть (deployment/requirements-api.txt):
# обучение (lightgbm/xgboost/catboost/optuna/shap) и ноутбуки остаются на хосте.
# Артефакты моделей и данные монтируются томами, см. deployment/docker-compose.app.yml.
# ---------------------------------------------------------------------------
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    API_HOST=0.0.0.0 \
    API_PORT=8000

WORKDIR /app

# libgomp1 нужен lightgbm, curl удобно иметь для healthcheck-разбора инцидентов
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*

COPY deployment/requirements-api.txt ./requirements-api.txt
RUN pip install -r requirements-api.txt

# код приложения и SQL-схемы (нужны ensure_schema / инициализации в compose)
COPY src ./src
COPY api ./api
COPY scripts ./scripts
COPY sql ./sql
COPY streaming ./streaming

# непривилегированный пользователь + каталоги, куда сервис может писать
RUN mkdir -p /app/models /app/data/processed /app/reports \
    && useradd -m -u 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
