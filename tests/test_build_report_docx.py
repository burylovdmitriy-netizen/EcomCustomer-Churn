"""Тесты Word-отчёта: сборка .docx из JSON демо-прогона не должна падать.

`python-docx` — опциональная зависимость для генерации отчёта, поэтому тесты
пропускаются, если пакет не установлен (`pip install python-docx`).
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("docx", reason="нужен python-docx: pip install python-docx")

from docx import Document  # noqa: E402
from scripts.build_report_docx import _build_assets, build_full, build_short, main  # noqa: E402

MINIMAL_REPORT = {
    "base_url": "http://127.0.0.1:8000",
    "health": {"status": "ok", "model_version": "test_20260101T0000", "database": "postgresql",
               "feature_store": "redis"},
    "model": {
        "model_version": "test_20260101T0000",
        "algorithm": "logreg",
        "decision_threshold": 0.6,
        "observation_date_test": "2011-09-01",
        "n_features": 34,
        "metrics": {
            "pr_auc": 0.64, "roc_auc": 0.74, "precision": 0.64, "recall": 0.59, "f1": 0.61,
            "brier": 0.2, "threshold": 0.6, "base_rate": 0.44, "lift_at_threshold": 1.46,
            "tp": 858, "fp": 476, "fn": 597, "tn": 1383, "n": 3314, "lift_at_10": 1.58,
        },
    },
    "registry": {
        "versions": [
            {
                "model_version": "test_20260101T0000",
                "algorithm": "logreg",
                "decision_threshold": 0.6,
                "is_active": True,
                "metrics": {"pr_auc": 0.64, "roc_auc": 0.74, "precision": 0.64, "recall": 0.59,
                            "threshold": 0.6, "lift_at_10": 1.58, "base_rate": 0.44},
            },
            {
                "model_version": "test_20260101T0001",
                "algorithm": "lgbm",
                "decision_threshold": 0.55,
                "is_active": False,
                "metrics": {"pr_auc": 0.6, "roc_auc": 0.7, "precision": 0.6, "recall": 0.73,
                            "threshold": 0.55, "lift_at_10": 1.4, "base_rate": 0.44},
            },
        ]
    },
    "predictions": [
        {
            "customer_id": 17968,
            "churn_probability": 0.78,
            "threshold": 0.6,
            "predicted_label": 1,
            "segment": "high",
            "risk_level": "высокий",
            "feature_source": "redis",
            "latency_ms": 12.0,
            "top_features": [
                {"feature": "recency_ratio", "label": "просроченность", "impact": 0.94},
                {"feature": "n_invoices_90d", "label": "заказы за 90 дней", "impact": -0.41},
            ],
        }
    ],
    "batch": {"n_requested": 2, "n_scored": 2, "wall_ms": 40.0, "latency_ms": 35.0},
    "latency": {"n": 100, "p50_ms": 64.0, "p95_ms": 108.0, "max_ms": 210.0},
}


def _write_report(tmp_path):
    path = tmp_path / "demo_report.json"
    path.write_text(json.dumps(MINIMAL_REPORT, ensure_ascii=False), encoding="utf-8")
    return path


def test_build_full_writes_document(tmp_path):
    report = json.loads(_write_report(tmp_path).read_text(encoding="utf-8"))
    out = build_full(report, {"author": "Тест", "group": "Т-1", "repo": "—", "date": "01.01.2026"},
                     _build_assets(report), tmp_path / "report.docx")

    assert out.exists() and out.stat().st_size > 20_000
    document = Document(str(out))
    titles = [p.text for p in document.paragraphs if p.style.name == "Heading 1"]
    assert "9. Соблюдение целевых требований" in titles
    assert "15. Выводы" in titles
    assert len(document.tables) >= 10
    assert document.inline_shapes, "в отчёте должны быть диаграммы"
    text = "\n".join(p.text for p in document.paragraphs)
    assert "0.64" in text or "0,64" in text


def test_build_short_writes_document(tmp_path):
    report = json.loads(_write_report(tmp_path).read_text(encoding="utf-8"))
    out = build_short(report, {"author": "Тест", "group": "Т-1", "repo": "—", "date": "01.01.2026"},
                      _build_assets(report), tmp_path / "short.docx")

    assert out.exists() and out.stat().st_size > 10_000
    document = Document(str(out))
    assert any("Требования" in p.text for p in document.paragraphs)
    assert document.inline_shapes
    tables = len(document.tables)
    assert tables >= 2


def test_main_reports_missing_json(tmp_path, capsys):
    code = main(["--report", str(tmp_path / "nope.json"), "--out-dir", str(tmp_path)])

    assert code == 1
    assert "scripts.demo" in capsys.readouterr().err
