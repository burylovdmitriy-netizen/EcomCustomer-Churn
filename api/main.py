"""FastAPI-сервис скоринга оттока Retail Churn Radar (Блок 5).

Эндпоинты:
    GET  /health          — состояние сервиса и зависимостей
    GET  /model           — активная модель и её метрики
    GET  /model/versions  — реестр версий
    POST /predict         — скоринг клиента (+ объяснение)
    POST /predict/batch   — батч-скоринг
    GET  /metrics         — метрики Prometheus
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from api.schemas import (
    BatchPredictionOut,
    BatchPredictRequest,
    HealthOut,
    ModelInfoOut,
    PredictionOut,
    PredictRequest,
    VersionOut,
)
from fastapi import FastAPI, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from src.config import settings
from src.db import ensure_schema, fetch_all, table, utcnow_iso
from src.feature_store import online
from src.logging_conf import configure_logging, get_logger, new_request_id, request_id_var
from src.models import registry
from src.models.predict import ChurnModel, load_default, segment_for

log = get_logger("api")

PREDICTIONS_TOTAL = Counter(
    "churn_predictions_total", "Число предсказаний", ["segment", "label"]
)
PREDICT_LATENCY = Histogram(
    "churn_predict_latency_seconds", "Латентность скоринга", buckets=(0.002, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0)
)
REQUESTS_TOTAL = Counter("churn_requests_total", "HTTP-запросы", ["path", "status"])
DB_ERRORS = Counter("churn_db_errors_total", "Ошибки записи журнала предсказаний")

STARTED_AT = datetime.now(tz=UTC)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(settings.api_log_level)
    ensure_schema()
    app.state.model = load_default()
    app.state.model_version = app.state.model.version
    log.info(
        "api started",
        extra={
            "extra_fields": {
                "model_version": app.state.model.version,
                "threshold": app.state.model.threshold,
                "database": settings.db_url.split("://")[0],
                "feature_store": online.feature_store_status(),
            }
        },
    )
    yield
    log.info("api stopped")


app = FastAPI(
    title="Retail Churn Radar",
    description="Прогноз оттока клиентов интернет-магазина: скоринг + объяснение",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    """request_id для трассировки + учёт запросов/латентности."""
    request_id = request.headers.get("x-request-id") or new_request_id()
    token = request_id_var.set(request_id)
    started = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    elapsed = time.perf_counter() - started
    response.headers["x-request-id"] = request_id
    response.headers["x-response-time-ms"] = f"{elapsed * 1000:.1f}"
    REQUESTS_TOTAL.labels(path=request.url.path, status=str(response.status_code)).inc()
    return response


def _model() -> ChurnModel:
    return app.state.model


def _risk_level(probability: float, threshold: float) -> str:
    if probability >= max(threshold * 1.25, 0.80):
        return "критический"
    if probability >= threshold:
        return "высокий"
    if probability >= threshold * 0.70:
        return "средний"
    return "низкий"


def _persist(
    customer_id: int,
    probability: float,
    threshold: float,
    label: int,
    segment: str,
    top: list[dict],
    latency_ms: float,
    source: str,
) -> None:
    """Пишет предсказание в `ml.predictions` (не ломает ответ при ошибке БД)."""
    import json

    from src.db import execute

    sql = (
        f"INSERT INTO {table('ml', 'predictions')} (customer_id, model_version, scored_at, "
        "churn_probability, decision_threshold, predicted_label, segment, top_features, "
        "latency_ms, request_source) VALUES (:cid, :version, :scored_at, :prob, :threshold, "
        ":label, :segment, :top, :latency, :source)"
    )
    try:
        execute(
            sql,
            {
                "cid": customer_id,
                "version": _model().version,
                "scored_at": utcnow_iso(),
                "prob": probability,
                "threshold": threshold,
                "label": label,
                "segment": segment,
                "top": json.dumps(top, ensure_ascii=False),
                "latency": latency_ms,
                "source": source,
            },
        )
    except Exception as exc:  # noqa: BLE001 - журнал не должен влиять на SLA
        DB_ERRORS.inc()
        log.warning("prediction log failed", extra={"extra_fields": {"error": repr(exc)[:150]}})


@app.get("/", include_in_schema=False)
def root() -> dict[str, str]:
    return {"service": "retail-churn-radar", "docs": "/docs", "health": "/health"}


@app.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    """Liveness + состояние зависимостей (БД, feature store, модель)."""
    model = _model()
    return HealthOut(
        status="ok",
        model_version=model.version,
        model_loaded=model.pipeline is not None,
        decision_threshold=model.threshold,
        database=settings.db_url.split("://")[0],
        feature_store=online.feature_store_status(),
        started_at=STARTED_AT,
        uptime_seconds=round((datetime.now(tz=UTC) - STARTED_AT).total_seconds(), 1),
    )


@app.get("/model", response_model=ModelInfoOut)
def model_info() -> ModelInfoOut:
    """Активная модель: версия, порог, метрики, список признаков."""
    model = _model()
    return ModelInfoOut(
        model_version=model.version,
        algorithm=str(model.artifact.get("algorithm", "unknown")),
        trained_at=model.artifact.get("trained_at"),
        decision_threshold=model.threshold,
        observation_date_train=model.artifact.get("observation_date_train"),
        observation_date_test=model.artifact.get("observation_date_test"),
        metrics=model.metrics,
        n_features=len(model.features),
        features=model.features,
    )


@app.get("/model/versions", response_model=list[VersionOut])
def model_versions() -> list[VersionOut]:
    """История версий из реестра `ml.model_versions`."""
    frame = registry.list_versions()
    return [
        VersionOut(
            model_version=row["model_version"],
            algorithm=row["algorithm"],
            trained_at=str(row.get("trained_at")),
            decision_threshold=row.get("decision_threshold"),
            is_active=bool(row.get("is_active")),
            metrics=row.get("metrics") or {},
        )
        for row in frame.to_dict("records")
    ]


@app.post("/predict", response_model=PredictionOut)
def predict(payload: PredictRequest) -> PredictionOut:
    """Скоринг клиента: вероятность оттока, сегмент, объяснение."""
    model = _model()
    features, source = online.get_online_features(payload.customer_id, payload.observation_date)
    if not features:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Клиент {payload.customer_id} не найден в online feature store. "
                "Материализуйте признаки: python -m src.feature_store.materialize"
            ),
        )
    started = time.perf_counter()
    probability = model.predict_proba(features)
    latency_ms = (time.perf_counter() - started) * 1000
    label = int(probability >= model.threshold)
    segment = segment_for(probability, model.threshold)
    top = model.explain(features, k=settings.explain_top_k) if payload.explain else []

    PREDICT_LATENCY.observe(latency_ms / 1000)
    PREDICTIONS_TOTAL.labels(segment=segment, label=str(label)).inc()
    _persist(
        customer_id=payload.customer_id,
        probability=round(probability, 6),
        threshold=model.threshold,
        label=label,
        segment=segment,
        top=top,
        latency_ms=round(latency_ms, 3),
        source=payload.source,
    )
    return PredictionOut(
        customer_id=payload.customer_id,
        churn_probability=round(probability, 6),
        threshold=model.threshold,
        predicted_label=label,
        segment=segment,
        risk_level=_risk_level(probability, model.threshold),
        model_version=model.version,
        feature_source=source,
        observation_date=features.get("observation_date") or None,
        top_features=top,
        latency_ms=round(latency_ms, 3),
    )



@app.post("/predict/batch", response_model=BatchPredictionOut)
def predict_batch(payload: BatchPredictRequest) -> BatchPredictionOut:
    """Батч-скоринг: один вызов модели на список клиентов."""
    model = _model()
    started = time.perf_counter()
    batch = online.get_features_batch(payload.customer_ids, payload.observation_date)
    rows: list[tuple[int, dict, str]] = [(cid, *batch[cid]) for cid in payload.customer_ids if cid in batch]
    missing: list[int] = [cid for cid in payload.customer_ids if cid not in batch]

    probabilities = model.predict_batch([item[1] for item in rows]) if rows else []
    predictions: list[PredictionOut] = []
    for (customer_id, features, source), probability in zip(rows, probabilities, strict=True):
        label = int(probability >= model.threshold)
        segment = segment_for(probability, model.threshold)
        predictions.append(
            PredictionOut(
                customer_id=customer_id,
                churn_probability=round(float(probability), 6),
                threshold=model.threshold,
                predicted_label=label,
                segment=segment,
                risk_level=_risk_level(float(probability), model.threshold),
                model_version=model.version,
                feature_source=source,
                observation_date=features.get("observation_date") or None,
                top_features=[],
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
            )
        )
        PREDICTIONS_TOTAL.labels(segment=segment, label=str(label)).inc()

    latency_ms = (time.perf_counter() - started) * 1000
    PREDICT_LATENCY.observe(latency_ms / 1000)
    return BatchPredictionOut(
        model_version=model.version,
        n_requested=len(payload.customer_ids),
        n_scored=len(predictions),
        n_missing=len(missing),
        missing_customer_ids=missing[:20],
        predictions=predictions,
        latency_ms=round(latency_ms, 3),
    )


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    """Метрики Prometheus (для дашборда и алертов)."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/predictions/recent")
def recent_predictions(limit: int = 10) -> list[dict]:
    """Последние предсказания из `ml.predictions` (демонстрация журнала)."""
    return fetch_all(
        "SELECT customer_id, churn_probability, predicted_label, segment, model_version, "
        f"scored_at FROM {table('ml', 'predictions')} "
        f"ORDER BY prediction_id DESC LIMIT {int(limit)}"
    )

