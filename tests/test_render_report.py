"""HTML-отчёт демонстрации: сборка из JSON, экранирование, устойчивость к пустым секциям."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts import render_report

REPORT = {
    "base_url": "http://127.0.0.1:8000",
    "health": {
        "status": "ok",
        "model_version": "logreg_test",
        "model_loaded": True,
        "decision_threshold": 0.6033,
        "database": "postgresql+psycopg",
        "feature_store": "redis",
        "started_at": "2026-12-07T09:51:53.502727Z",
        "uptime_seconds": 258.1,
    },
    "model": {
        "model_version": "logreg_test",
        "algorithm": "logreg",
        "trained_at": "2026-12-07T09:50:18+00:00",
        "decision_threshold": 0.6033,
        "observation_date_train": "2011-03-01..2011-08-30",
        "observation_date_test": "2011-09-01",
        "metrics": {
            "pr_auc": 0.6444,
            "roc_auc": 0.7457,
            "precision": 0.6432,
            "recall": 0.5897,
            "f1": 0.6153,
            "brier": 0.203,
            "threshold": 0.6033,
            "base_rate": 0.439,
            "lift_at_threshold": 1.465,
            "lift_at_10": 1.583,
            "tp": 858,
            "fp": 476,
            "fn": 597,
            "tn": 1383,
            "n": 3314,
        },
        "n_features": 34,
    },
    "predictions": [
        {
            "customer_id": 17968,
            "churn_probability": 0.786826,
            "threshold": 0.6033,
            "predicted_label": 1,
            "segment": "high",
            "risk_level": "высокий",
            "model_version": "logreg_test",
            "feature_source": "redis",
            "observation_date": "2011-09-01",
            "top_features": [
                {
                    "feature": "recency_ratio",
                    "label": "просроченность",
                    "value": 273.0,
                    "impact": 1.0326,
                    "direction": "риск ↑",
                },
                {
                    "feature": "tenure_days",
                    "label": "стаж клиента, дней",
                    "value": 273.0,
                    "impact": -0.8854,
                    "direction": "риск ↓",
                },
            ],
            "latency_ms": 52.063,
        },
        {
            "customer_id": 12477,
            "churn_probability": 0.011144,
            "threshold": 0.6033,
            "predicted_label": 0,
            "segment": "low",
            "risk_level": "низкий",
            "feature_source": "redis",
            "observation_date": "2011-09-01",
            "top_features": [],
            "latency_ms": 11.411,
        },
    ],
    "batch": {
        "model_version": "logreg_test",
        "n_requested": 18,
        "n_scored": 18,
        "n_missing": 0,
        "latency_ms": 41.312,
        "wall_ms": 46.06,
    },
    "latency": {"n": 106, "p50_ms": 77.51, "p95_ms": 107.42, "max_ms": 194.17},
    "registry": {
        "versions": [
            {
                "model_version": "logreg_test",
                "algorithm": "logreg",
                "trained_at": "2026-12-07T09:50:18Z",
                "decision_threshold": 0.6033,
                "is_active": True,
                "metrics": {
                    "pr_auc": 0.6444,
                    "roc_auc": 0.7457,
                    "precision": 0.6432,
                    "recall": 0.5897,
                    "lift_at_10": 1.583,
                },
            },
            {
                "model_version": "logreg_old",
                "algorithm": "logreg",
                "trained_at": "2026-12-03T08:25:00Z",
                "decision_threshold": 0.6101,
                "is_active": False,
                "metrics": {"pr_auc": 0.6285, "roc_auc": 0.7321},
            },
            {
                "model_version": "lgbm_20261203T0831",
                "algorithm": "lgbm",
                "trained_at": "2026-12-03T08:31:58Z",
                "decision_threshold": 0.588,
                "is_active": False,
                "metrics": {
                    "pr_auc": 0.6292,
                    "roc_auc": 0.7399,
                    "precision": 0.6172,
                    "recall": 0.5714,
                    "lift_at_10": 1.542,
                },
            },
            {
                "model_version": "hgb_20261203T0833",
                "algorithm": "hgb",
                "trained_at": "2026-12-03T08:33:26Z",
                "decision_threshold": 0.571,
                "is_active": False,
                "metrics": {
                    "pr_auc": 0.615,
                    "roc_auc": 0.7269,
                    "precision": 0.6009,
                    "recall": 0.5583,
                    "lift_at_10": 1.507,
                },
            },
        ]
    },
}


@pytest.fixture(scope="module")
def page() -> str:
    """Один рендер на все проверки: диаграммы не бесплатные."""
    return render_report.build_html(REPORT, source=Path("reports/demo_report.json"))


def test_page_has_all_sections_and_charts(page: str) -> None:
    assert page.startswith("<!DOCTYPE html>")
    # качество, матрица ошибок, алгоритмы, вероятности, вклады, SLA
    assert page.count("<svg") == 6
    for marker in (
        "1. Качество модели out-of-time",
        "2. Сравнение алгоритмов",
        "3. Предсказания и объяснения",
        "4. Скорость отклика и батч",
        "5. Состояние сервиса",
    ):
        assert marker in page
    assert "logreg_test" in page
    assert "0.7868" in page  # вероятность в таблице


def test_algorithms_section_shows_every_algorithm(page: str) -> None:
    assert "LightGBM" in page
    assert "HistGradientBoosting" in page
    assert "логрегрессия" in page
    assert "lgbm_20261203T0831" in page
    assert "hgb_20261203T0833" in page
    # дубли одного алгоритма схлопнуты: старая версия логрегрессии осталась в реестре,
    # но в таблицу не попала
    assert "logreg_old" not in page
    assert "версий: 2" in page


def test_active_algorithm_is_marked(page: str) -> None:
    assert "в проде" in page  # бейдж активной версии
    assert "кандидат" in page  # остальные алгоритмы помечены как кандидаты


def test_algorithms_section_is_optional() -> None:
    page = render_report.build_html({"health": {"status": "ok"}})
    assert "Сравнение алгоритмов" not in page
    assert render_report._algorithm_rows({"versions": "oops"}) == []
    assert render_report._algorithm_rows(None) == []


def test_best_version_wins_when_algorithm_has_no_active_version() -> None:
    registry = {
        "versions": [
            {"model_version": "lgbm_a", "algorithm": "lgbm", "is_active": False,
             "metrics": {"pr_auc": 0.60}},
            {"model_version": "lgbm_b", "algorithm": "lgbm", "is_active": False,
             "metrics": {"pr_auc": 0.65}},
        ]
    }
    page = render_report.build_html({"registry": registry})
    assert "lgbm_b" in page
    assert "lgbm_a" not in page


def test_page_is_self_contained(page: str) -> None:
    lowered = page.lower()
    assert "<script" not in lowered
    assert 'src="http' not in lowered
    assert 'href="http' not in lowered
    assert "fonts.googleapis" not in lowered
    assert "cdn." not in lowered


def test_labels_are_escaped() -> None:
    report = {
        "health": {"status": "ok"},
        "predictions": [
            {
                "customer_id": 1,
                "churn_probability": 0.9,
                "top_features": [
                    {"feature": "country", "label": "<script>alert(1)</script>", "impact": 0.5}
                ],
            }
        ],
    }
    page = render_report.build_html(report)
    assert "<script>alert" not in page
    assert "&lt;script&gt;" in page


def test_partial_report_renders_without_charts() -> None:
    page = render_report.build_html({"health": {"status": "ok"}})
    assert "<svg" not in page
    assert "Состояние сервиса" in page
    assert "1. Качество модели" not in page


def test_render_writes_html_next_to_json(tmp_path: Path) -> None:
    source = tmp_path / "demo_report.json"
    source.write_text(json.dumps(REPORT, ensure_ascii=False), encoding="utf-8")

    out = render_report.render(source)

    assert out == source.with_suffix(".html")
    assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


def test_main_explains_missing_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = render_report.main(["--report", str(tmp_path / "nope.json")])

    assert code == 2
    assert "scripts.demo" in capsys.readouterr().err