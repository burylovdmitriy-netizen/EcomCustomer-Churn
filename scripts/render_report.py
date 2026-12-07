"""HTML-отчёт демонстрации: reports/demo_report.json -> один самодостаточный файл.

Что делает:
    reports/demo_report.json  ->  reports/demo_report.html

Диаграммы рисует matplotlib и встраивает в страницу как SVG (вектор, без
внешних картинок, шрифтов и интернета), поэтому файл открывается двойным
щелчком, прикладывается к отчёту и печатается в PDF из браузера как есть.

Запуск из корня проекта:
    python -m scripts.render_report                      # json -> html рядом
    python -m scripts.render_report --open               # то же + открыть в браузере
    python -m scripts.render_report --report reports/demo_report.json --out reports/demo.html
"""
from __future__ import annotations

import argparse
import html
import io
import json
import math
import sys
import webbrowser
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.figure import Figure

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / "reports" / "demo_report.json"

# палитра та же, что в scripts/render_diagrams.py — отчёт и документация выглядят как одно целое
INK = "#1a202c"
MUTED = "#4a5568"
GRID = "#e2e8f0"
RED = "#c53030"
AMBER = "#b7791f"
GREEN = "#2f855a"
BLUE = "#2b6cb0"
PURPLE = "#6b46c1"

SLA_TARGET_MS = 100.0

plt.rcParams["font.family"] = "DejaVu Sans"
plt.rcParams["figure.facecolor"] = "white"
plt.rcParams["svg.fonttype"] = "path"  # текст в SVG контурами: шрифты у читателя не нужны


# ------------------------------------------------------------------ утилиты
def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _num(value: Any, digits: int = 4) -> str:
    """Число с фиксированной точностью, «—» вместо пустого значения."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, (int, float)):
        return f"{value:.{digits}f}"
    return str(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fig_to_svg(fig: Figure) -> str:
    """Figure -> инлайновый <svg> без XML-заголовка (HTML его не принимает)."""
    buffer = io.StringIO()
    fig.savefig(buffer, format="svg", bbox_inches="tight", pad_inches=0.12, facecolor="white")
    plt.close(fig)
    svg = buffer.getvalue()
    return svg[svg.find("<svg") :].strip()


def _style_axes(ax, *, grid_axis: str = "x") -> None:
    """Общая косметика: светлая сетка, без верхней и правой рамки."""
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.9)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=8)


# --------------------------------------------------------------- диаграммы
def chart_quality(metrics: dict[str, Any]) -> str:
    """Метрики out-of-time горизонтальными полосами + базовый уровень оттока."""
    rows = [
        ("PR-AUC", metrics.get("pr_auc"), BLUE, "точность на оттоках"),
        ("ROC-AUC", metrics.get("roc_auc"), PURPLE, "разделимость классов"),
        ("Precision", metrics.get("precision"), GREEN, "доля верных срабатываний"),
        ("Recall", metrics.get("recall"), AMBER, "доля пойманных оттоков"),
        ("F1", metrics.get("f1"), RED, "баланс precision/recall"),
    ]
    rows = [row for row in rows if _is_number(row[1])]
    if not rows:
        return ""

    fig, ax = plt.subplots(figsize=(9.6, 2.9))
    y = list(range(len(rows)))[::-1]
    values = [float(value) for _, value, _, _ in rows]
    ax.barh(y, values, color=[color for _, _, color, _ in rows], height=0.62, alpha=0.9)
    ax.set_yticks(y)
    ax.set_yticklabels([f"{name}\n{note}" for name, _, _, note in rows], fontsize=9,
                       color=MUTED)
    ax.set_xlim(0, 1.0)
    ax.set_xlabel("значение метрики, 0…1", fontsize=9, color=MUTED)
    _style_axes(ax)

    for position, value in zip(y, values, strict=True):
        ax.text(value + 0.012, position, f"{value:.3f}", va="center", fontsize=9.2, color=INK)

    base_rate = metrics.get("base_rate")
    if _is_number(base_rate):
        ax.axvline(float(base_rate), color=RED, linewidth=1.2, linestyle=":")
        ax.annotate(f"базовый уровень {base_rate:.3f}", xy=(float(base_rate), y[0] + 0.42),
                    xytext=(6, 0), textcoords="offset points", fontsize=8.4, color=RED,
                    va="center", ha="left")
    return _fig_to_svg(fig)


def chart_confusion(metrics: dict[str, Any]) -> str:
    """Матрица ошибок на out-of-time снапшоте: 4 числа из /model."""
    cells = {key: metrics.get(key) for key in ("tp", "fp", "fn", "tn")}
    if not all(_is_number(value) for value in cells.values()):
        return ""
    tp, fp, fn, tn = (int(cells[key]) for key in ("tp", "fp", "fn", "tn"))

    # строки — факт (остался / ушёл), столбцы — прогноз (останется / уйдёт)
    grid = [[tn, fp], [fn, tp]]
    peak = max(max(line) for line in grid)
    fig, ax = plt.subplots(figsize=(5.2, 3.0))
    ax.imshow(grid, cmap="Blues", alpha=0.85, vmin=-peak * 0.25, vmax=peak)
    for row in range(2):
        for column in range(2):
            value = grid[row][column]
            color = "white" if peak and value >= peak * 0.72 else INK
            ax.text(column, row, f"{value:,}".replace(",", " "), ha="center", va="center",
                    fontsize=14, color=color, fontweight="bold" if color == "white" else "normal")

    ax.set_xticks([0, 1], ["останется", "уйдёт"])
    ax.set_yticks([0, 1], ["остался", "ушёл"])
    ax.set_xlabel("прогноз модели", fontsize=9, color=MUTED)
    ax.set_ylabel("факт за 90 дней", fontsize=9, color=MUTED)
    ax.tick_params(colors=MUTED, labelsize=9, length=0)
    for side in ax.spines.values():
        side.set_color(GRID)
    return _fig_to_svg(fig)


def chart_predictions(predictions: Sequence[dict[str, Any]]) -> str:
    """Вероятности клиентов из демо относительно порога решения."""
    rows = [row for row in predictions if _is_number(row.get("churn_probability"))]
    if not rows:
        return ""
    rows = sorted(rows, key=lambda row: float(row["churn_probability"]), reverse=True)
    threshold = next(
        (float(row["threshold"]) for row in rows if _is_number(row.get("threshold"))), None
    )

    fig, ax = plt.subplots(figsize=(5.6, 0.42 * len(rows) + 1.0))
    y = list(range(len(rows)))[::-1]
    values = [float(row["churn_probability"]) for row in rows]
    colors = [RED if row.get("predicted_label") == 1 else GREEN for row in rows]

    ax.barh(y, values, color=colors, height=0.58, alpha=0.9)
    ax.set_yticks(y)
    ax.set_yticklabels([f"клиент {row.get('customer_id', '—')}" for row in rows], fontsize=9,
                       color=MUTED)
    ax.set_xlim(0, 1.0)
    ax.set_xlabel("вероятность оттока", fontsize=9, color=MUTED)
    _style_axes(ax)

    for position, value in zip(y, values, strict=True):
        ax.text(min(value + 0.012, 0.94), position, f"{value:.3f}", va="center", fontsize=9,
                color=INK)

    if threshold is not None:
        ax.axvline(threshold, color=INK, linewidth=1.2, linestyle="--")
        ax.annotate(f"порог {threshold:.4f}", xy=(threshold, y[0] + 0.45), xytext=(4, 0),
                    textcoords="offset points", fontsize=8.4, color=INK, va="center")
    return _fig_to_svg(fig)


def chart_contributions(prediction: dict[str, Any]) -> str:
    """Вклад признаков в риск выбранного клиента (top-5 из /predict)."""
    top = [
        item
        for item in prediction.get("top_features") or []
        if isinstance(item, dict) and _is_number(item.get("impact"))
    ]
    if not top:
        return ""
    top = sorted(top, key=lambda item: abs(float(item["impact"])))

    fig, ax = plt.subplots(figsize=(4.2, 0.44 * len(top) + 1.0))
    y = list(range(len(top)))
    values = [float(item["impact"]) for item in top]
    ax.barh(y, values, color=[RED if value > 0 else GREEN for value in values], height=0.55,
            alpha=0.9)
    ax.set_yticks(y)
    ax.set_yticklabels([str(item.get("label") or item.get("feature")) for item in top],
                       fontsize=9, color=MUTED)
    limit = max(abs(value) for value in values) * 1.35 or 1.0
    ax.set_xlim(-limit, limit)
    ax.set_xlabel("вклад в логарифм шансов: > 0 — риск выше, < 0 — ниже", fontsize=8.6,
                  color=MUTED)
    _style_axes(ax)
    ax.axvline(0, color=INK, linewidth=0.9)

    for position, value in zip(y, values, strict=True):
        ax.text(value + (0.02 * limit if value >= 0 else -0.02 * limit), position,
                f"{value:+.2f}", va="center", ha="left" if value >= 0 else "right",
                fontsize=9, color=INK)
    return _fig_to_svg(fig)


def chart_latency(latency: dict[str, Any], target_ms: float = SLA_TARGET_MS) -> str:
    """Перцентили /predict из SLA-замера против цели p95."""
    pairs = [
        (name, latency.get(key))
        for name, key in (("p50", "p50_ms"), ("p95", "p95_ms"), ("max", "max_ms"))
    ]
    pairs = [(name, float(value)) for name, value in pairs if _is_number(value)]
    if not pairs:
        return ""

    names = [name for name, _ in pairs]
    values = [value for _, value in pairs]
    colors: list[str] = []
    for name, value in pairs:
        if name == "p50":
            colors.append(BLUE)
        elif name == "p95":
            colors.append(GREEN if value < target_ms else RED)
        else:
            colors.append(MUTED)

    fig, ax = plt.subplots(figsize=(9.6, 2.7))
    ax.bar(names, values, color=colors, width=0.55, alpha=0.9)
    ax.axhline(target_ms, color=RED, linewidth=1.3, linestyle="--")
    ax.annotate(f"цель < {target_ms:.0f} мс", xy=(0.02, target_ms), xytext=(0, 3),
                textcoords="offset points", fontsize=9, color=RED, ha="left", va="bottom")
    ax.set_ylabel("миллисекунды", fontsize=9, color=MUTED)
    ax.set_ylim(0, max([*values, target_ms]) * 1.22)
    _style_axes(ax, grid_axis="y")
    for index, value in enumerate(values):
        ax.text(index, value + max(values) * 0.02, f"{value:.1f}", ha="center", fontsize=9.5,
                color=INK)
    return _fig_to_svg(fig)


# ------------------------------------------------------------------ алгоритмы
ALGO_LABELS = {"logreg": "логрегрессия", "lgbm": "LightGBM", "hgb": "HistGradientBoosting"}


def _algorithm_rows(registry: Any) -> list[dict[str, Any]]:
    """По одной строке на алгоритм из реестра: активная версия, иначе лучшая по PR-AUC.

    В реестре лежит история обучения (несколько версий одного алгоритма), а в
    отчёт нужны именно разные алгоритмы — поэтому версии схлопываются до одной
    представительной строки с количеством версий.
    """
    versions = registry.get("versions") if isinstance(registry, dict) else None
    if not isinstance(versions, list):
        return []
    best: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for item in versions:
        if not isinstance(item, dict):
            continue
        algorithm = str(item.get("algorithm") or "").strip()
        metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else None
        if not algorithm or not metrics or not _is_number(metrics.get("pr_auc")):
            continue
        counts[algorithm] = counts.get(algorithm, 0) + 1
        candidate = {
            "algorithm": algorithm,
            "version": str(item.get("model_version") or "—"),
            "metrics": metrics,
            "threshold": item.get("decision_threshold"),
            "is_active": bool(item.get("is_active")),
        }
        current = best.get(algorithm)
        better = current is None or (
            candidate["is_active"] and not current["is_active"]
        ) or (
            candidate["is_active"] == current["is_active"]
            and float(candidate["metrics"]["pr_auc"]) > float(current["metrics"]["pr_auc"])
        )
        if better:
            best[algorithm] = candidate
    rows = [dict(row, n_versions=counts[row["algorithm"]]) for row in best.values()]
    return sorted(rows, key=lambda row: float(row["metrics"]["pr_auc"]), reverse=True)


def chart_algorithms(rows: Sequence[dict[str, Any]], base_rate: Any = None) -> str:
    """PR-AUC и ROC-AUC по алгоритмам: видно, почему выбран победитель."""
    if not rows:
        return ""
    fig, ax = plt.subplots(figsize=(9.6, 0.62 * len(rows) + 1.6))
    y = np.arange(len(rows))[::-1]
    pr_auc = [float(row["metrics"]["pr_auc"]) for row in rows]
    roc_auc = [
        float(row["metrics"]["roc_auc"]) if _is_number(row["metrics"].get("roc_auc"))
        else float("nan")
        for row in rows
    ]
    height = 0.34
    ax.barh(y + height / 2, pr_auc, height=height, color=BLUE, alpha=0.9,
            label="PR-AUC — точность на оттоках")
    ax.barh(y - height / 2, roc_auc, height=height, color=PURPLE, alpha=0.9,
            label="ROC-AUC — разделимость классов")
    ax.set_yticks(y)
    ax.set_yticklabels(
        [
            ALGO_LABELS.get(row["algorithm"], row["algorithm"])
            + ("  ✓ в проде" if row["is_active"] else "")
            for row in rows
        ],
        fontsize=9,
    )
    for tick, row in zip(ax.get_yticklabels(), rows, strict=True):
        tick.set_color(INK if row["is_active"] else MUTED)
        if row["is_active"]:
            tick.set_fontweight("bold")
    ax.set_xlim(0, 1.0)
    ax.set_ylim(min(y) - 0.7, max(y) + 0.7)
    ax.set_xlabel("значение метрики, 0…1", fontsize=9, color=MUTED)
    _style_axes(ax)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=2, fontsize=8.4, frameon=False)

    for position, value in zip(y + height / 2, pr_auc, strict=True):
        ax.text(value + 0.012, position, f"{value:.3f}", va="center", fontsize=8.8, color=INK)
    for position, value in zip(y - height / 2, roc_auc, strict=True):
        if not math.isnan(value):
            ax.text(value + 0.012, position, f"{value:.3f}", va="center", fontsize=8.8,
                    color=INK)

    if _is_number(base_rate):
        ax.axvline(float(base_rate), color=RED, linewidth=1.1, linestyle=":")
        ax.annotate(f"доля оттока {float(base_rate):.3f}", xy=(float(base_rate), max(y) + 0.58),
                    xytext=(5, 0), textcoords="offset points", fontsize=8.4, color=RED,
                    va="center", ha="left")
    return _fig_to_svg(fig)


# --------------------------------------------------------------------- CSS
CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0; background: #eef2f7; color: #1a202c;
  font: 15px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
}
.page { max-width: 1080px; margin: 0 auto; padding: 26px 18px 48px; }
header {
  background: linear-gradient(135deg, #1a365d 0%, #2b6cb0 58%, #2c7a7b 100%);
  color: #fff; border-radius: 14px; padding: 26px 28px 22px;
  box-shadow: 0 6px 18px rgba(26, 54, 93, 0.22);
}
header .brand { text-transform: uppercase; letter-spacing: .16em; font-size: 11.5px; opacity: .85; }
header h1 { margin: 8px 0 6px; font-size: 27px; line-height: 1.2; }
header p { margin: 0; font-size: 14px; opacity: .92; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
.chip {
  background: rgba(255, 255, 255, 0.14); border: 1px solid rgba(255, 255, 255, 0.3);
  border-radius: 999px; padding: 4px 12px; font-size: 12.5px;
}
.chip b { font-weight: 600; }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(158px, 1fr)); gap: 12px;
        margin: 16px 0 0; }
.kpi { background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 14px 16px;
       box-shadow: 0 1px 2px rgba(26, 32, 44, 0.06); }
.kpi .label { font-size: 11px; letter-spacing: .09em; text-transform: uppercase;
              color: #4a5568; font-weight: 650; }
.kpi .value { font-size: 24px; font-weight: 650; margin-top: 6px;
              font-variant-numeric: tabular-nums; }
.kpi .hint { font-size: 12px; color: #4a5568; margin-top: 4px; }
.kpi.ok .value { color: #2f855a; }
.kpi.bad .value { color: #c53030; }
section { background: #fff; border: 1px solid #e2e8f0; border-radius: 14px;
          padding: 20px 22px 18px; margin-top: 14px; box-shadow: 0 1px 2px rgba(26, 32, 44, .05); }
section h2 { margin: 0 0 4px; font-size: 19px; }
section .lead { margin: 0 0 14px; color: #4a5568; font-size: 13.5px; }
.grid-2 { display: grid; grid-template-columns: 1.3fr 1fr; gap: 18px; align-items: start; }
@media (max-width: 840px) { .grid-2 { grid-template-columns: 1fr; } }
figure.chart { margin: 0; }
figure.chart svg { width: 100%; height: auto; display: block; }
figure.chart figcaption { font-size: 12.5px; color: #4a5568; margin-top: 6px; }
table { width: 100%; border-collapse: collapse; font-size: 13.5px; margin-top: 4px; }
thead th { text-align: left; font-size: 11px; text-transform: uppercase; letter-spacing: .07em;
           color: #4a5568; font-weight: 650; border-bottom: 1px solid #cbd5e0; padding: 6px 8px; }
tbody td { padding: 8px; border-bottom: 1px solid #edf2f7; vertical-align: middle; }
tbody tr:hover { background: #f7fafc; }
.mono { font-family: ui-monospace, "Cascadia Code", Consolas, "Courier New", monospace;
        font-variant-numeric: tabular-nums; }
.pbar { position: relative; display: inline-block; width: 132px; height: 10px;
        background: #edf2f7; border-radius: 999px; margin-right: 9px; vertical-align: middle; }
.pbar span { display: block; height: 100%; border-radius: 999px; background: #2b6cb0; }
.pbar span.high { background: #c53030; }
.pbar span.medium { background: #b7791f; }
.pbar span.low { background: #2f855a; }
.pbar i { position: absolute; top: -3px; bottom: -3px; width: 2px; background: #1a202c;
          opacity: .6; }
.badge { display: inline-block; border-radius: 999px; padding: 2px 10px; font-size: 12px;
         font-weight: 600; white-space: nowrap; }
.badge.high { background: #fdeaea; color: #9b2c2c; }
.badge.medium { background: #fef3c7; color: #975a16; }
.badge.low { background: #e6fffa; color: #285e61; }
.pos { color: #c53030; font-variant-numeric: tabular-nums; }
.neg { color: #2f855a; font-variant-numeric: tabular-nums; }
.facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(215px, 1fr));
         gap: 10px 22px; margin-top: 14px; font-size: 13.5px; }
.facts div { border-left: 3px solid #e2e8f0; padding-left: 10px; }
.facts b { display: block; font-weight: 600; }
.facts span { color: #4a5568; }
.note { font-size: 12.5px; color: #4a5568; }
footer { margin-top: 16px; font-size: 12.5px; color: #4a5568; text-align: center; }
code { background: #edf2f7; border-radius: 5px; padding: 1px 5px; font-size: 12.5px; }
@media print {
  body { background: #fff; }
  header, section, .kpi { box-shadow: none; }
  section, .kpi, figure.chart { break-inside: avoid; }
}
"""




# -------------------------------------------------------------------- HTML
def _kpi(label: str, value: str, hint: str = "", state: str = "") -> str:
    css = f"kpi {state}".strip()
    tail = f'<div class="hint">{_esc(hint)}</div>' if hint else ""
    return (
        f'<div class="{css}"><div class="label">{_esc(label)}</div>'
        f'<div class="value">{_esc(value)}</div>{tail}</div>'
    )


def _figure(svg: str, caption: str) -> str:
    if not svg:
        return ""
    return f'<figure class="chart">{svg}<figcaption>{_esc(caption)}</figcaption></figure>'


def _facts(pairs: Sequence[tuple[str, str]]) -> str:
    cells = "".join(
        f"<div><b>{_esc(name)}</b><span>{_esc(value)}</span></div>" for name, value in pairs
    )
    return f'<div class="facts">{cells}</div>' if cells else ""


def _uptime(seconds: Any) -> str:
    if not _is_number(seconds):
        return "—"
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, sec = divmod(remainder, 60)
    if hours:
        return f"{hours} ч {minutes} мин"
    if minutes:
        return f"{minutes} мин {sec} с"
    return f"{sec} с"


def _header(report: dict[str, Any], health: dict[str, Any], model: dict[str, Any]) -> str:
    version = model.get("model_version") or health.get("model_version") or "—"
    algorithms = _algorithm_rows(report.get("registry"))
    chips = [
        ("API", report.get("base_url") or "—"),
        ("модель", version),
        ("алгоритм", model.get("algorithm") or "—"),
        ("признаков", _num(model.get("n_features"), 0)),
        ("фичи", health.get("feature_store") or "—"),
        ("хранилище", health.get("database") or "—"),
    ]
    if len(algorithms) > 1:
        chips.insert(3, ("алгоритмов в реестре", str(len(algorithms))))
    chip_html = "".join(
        f'<span class="chip">{_esc(name)}: <b>{_esc(value)}</b></span>' for name, value in chips
    )
    return (
        '<header><div class="brand">Retail Churn Radar</div>'
        "<h1>Отчёт демонстрации сервиса</h1>"
        "<p>Прогноз оттока клиентов интернет-магазина: качество модели, предсказания "
        "с объяснениями, скорость отклика и состояние контура.</p>"
        f'<div class="chips">{chip_html}</div></header>'
    )


def _kpis(model: dict[str, Any], metrics: dict[str, Any], batch: dict[str, Any],
          latency: dict[str, Any]) -> str:
    cards: list[str] = []
    base_rate = metrics.get("base_rate")

    if _is_number(metrics.get("pr_auc")):
        state = "ok" if _is_number(base_rate) and metrics["pr_auc"] > base_rate else ""
        hint = (f"базовый уровень {_num(base_rate, 3)}" if _is_number(base_rate)
                else "out-of-time")
        cards.append(_kpi("PR-AUC", _num(metrics["pr_auc"], 4), hint, state))
    if _is_number(metrics.get("roc_auc")):
        cards.append(_kpi("ROC-AUC", _num(metrics["roc_auc"], 4), "разделимость классов"))
    if _is_number(model.get("decision_threshold")):
        cards.append(_kpi("Порог решения", _num(model["decision_threshold"], 4),
                          "подобран по out-of-time"))
    if _is_number(metrics.get("lift_at_10")):
        cards.append(_kpi("Lift@10 %", _num(metrics["lift_at_10"], 3),
                          f"precision {_num(metrics.get('precision'), 3)}"))
    if _is_number(latency.get("p95_ms")):
        fast = latency["p95_ms"] < SLA_TARGET_MS
        cards.append(_kpi("p95 /predict", f"{_num(latency['p95_ms'], 1)} мс",
                          f"цель < {SLA_TARGET_MS:.0f} мс", "ok" if fast else "bad"))
    n_scored = batch.get("n_scored")
    if _is_number(n_scored):
        per_client = ""
        if _is_number(batch.get("wall_ms")) and n_scored:
            per_client = f"{batch['wall_ms'] / n_scored:.2f} мс на клиента"
        cards.append(_kpi("Батч", f"{int(n_scored)} / {_num(batch.get('n_requested'), 0)}",
                          per_client or "оценено / запрошено"))

    return f'<div class="kpis">{"".join(cards)}</div>' if cards else ""


def _section_model(model: dict[str, Any], metrics: dict[str, Any]) -> str:
    if not metrics and not model:
        return ""
    version = model.get("model_version") or "—"
    train = model.get("observation_date_train")
    test = model.get("observation_date_test")
    trained_at = model.get("trained_at")

    sentence = f"Модель <b>{_esc(version)}</b>"
    if trained_at:
        sentence += f" обучена {_esc(str(trained_at)[:16].replace('T', ' '))}"
    if train and test:
        sentence += (f" на снапшотах <b>{_esc(train)}</b>, проверена на следующем месяце "
                     f"<b>{_esc(test)}</b> — out-of-time, без утечки данных.")
    else:
        sentence += "."

    facts = [
        ("TP / FP", f"{_num(metrics.get('tp'), 0)} / {_num(metrics.get('fp'), 0)}"),
        ("FN / TN", f"{_num(metrics.get('fn'), 0)} / {_num(metrics.get('tn'), 0)}"),
        ("Клиентов в тесте", _num(metrics.get("n"), 0)),
        ("Доля оттока (base rate)", _num(metrics.get("base_rate"), 3)),
        ("Lift@10 %", _num(metrics.get("lift_at_10"), 3)),
        ("Brier", _num(metrics.get("brier"), 4)),
    ]
    charts = (
        _figure(chart_quality(metrics),
                "Метрики на отложенном месяце. Пунктир — доля оттока в тесте: "
                "столько даёт случайное угадывание.")
        + '<div class="grid-2">'
        + _figure(chart_confusion(metrics),
                  "Матрица ошибок: сколько клиентов модель отнесла к зоне риска "
                  "и сколько из них действительно ушли.")
        + _facts(facts)
        + "</div>"
    )
    return (
        '<section id="model"><h2>1. Качество модели out-of-time</h2>'
        f'<p class="lead">{sentence}</p>{charts}</section>'
    )


def _section_algorithms(registry: Any, base_rate: Any = None) -> str:
    """Сравнение всех обученных алгоритмов из реестра версий."""
    rows = _algorithm_rows(registry)
    if not rows:
        return ""
    total_versions = sum(row["n_versions"] for row in rows)
    winner = next((row for row in rows if row["is_active"]), rows[0])
    winner_name = ALGO_LABELS.get(winner["algorithm"], winner["algorithm"])

    lead = (
        f"В реестре <b>{total_versions}</b> версий обучения, ниже — по одной на каждый из "
        f"<b>{len(rows)}</b> алгоритмов. Кандидаты обучаются на одних признаках и сравниваются "
        "по PR-AUC на валидационном снапшоте, победитель затем проверяется на out-of-time "
        f"месяце — тест в выборе не участвует. В проде сейчас <b>{_esc(winner['version'])}</b> "
        f"({_esc(winner_name)})."
    )

    body: list[str] = []
    for row in rows:
        metrics = row["metrics"]
        algorithm = ALGO_LABELS.get(row["algorithm"], row["algorithm"])
        name = f"<b>{_esc(algorithm)}</b>" if row["is_active"] else _esc(algorithm)
        status = ('<span class="badge low">в проде</span>' if row["is_active"]
                  else '<span class="badge medium">кандидат</span>')
        threshold = row["threshold"] if _is_number(row["threshold"]) else metrics.get("threshold")
        body.append(
            "<tr>"
            f"<td>{name}"
            f'<div class="note">{_esc(row["algorithm"])} · версий: {row["n_versions"]}</div></td>'
            f'<td class="mono">{_esc(row["version"])}</td>'
            f'<td class="mono">{_num(metrics.get("pr_auc"))}</td>'
            f'<td class="mono">{_num(metrics.get("roc_auc"))}</td>'
            f'<td class="mono">{_num(metrics.get("precision"), 3)}</td>'
            f'<td class="mono">{_num(metrics.get("recall"), 3)}</td>'
            f'<td class="mono">{_num(metrics.get("lift_at_10"), 3)}</td>'
            f'<td class="mono">{_num(threshold)}</td>'
            f"<td>{status}</td>"
            "</tr>"
        )

    head = (
        "<thead><tr><th>Алгоритм</th><th>Версия</th><th>PR-AUC</th><th>ROC-AUC</th>"
        "<th>Precision</th><th>Recall</th><th>Lift@10 %</th><th>Порог</th>"
        "<th>Статус</th></tr></thead>"
    )
    chart = _figure(
        chart_algorithms(rows, base_rate),
        "По каждому алгоритму — одна версия: активная, если она есть, иначе лучшая по "
        "PR-AUC. Пунктир — доля оттока в тесте: столько даёт случайное угадывание по PR-AUC.",
    )
    note = (
        '<p class="note">Метрики версий посчитаны на out-of-time снапшоте, порог у каждой '
        "версии свой. Победитель выбран по PR-AUC на валидации, поэтому цифры на тесте — "
        "запас качества, а не причина выбора. Версии-дубли одного алгоритма схлопнуты; "
        "полная история — <code>GET /model/versions</code> и таблица "
        "<code>ml.model_versions</code>.</p>"
    )
    return (
        '<section id="algorithms"><h2>2. Сравнение алгоритмов</h2>'
        f'<p class="lead">{lead}</p>{chart}'
        f"<table>{head}<tbody>{''.join(body)}</tbody></table>{note}</section>"
    )


def _predictions_table(predictions: Sequence[dict[str, Any]]) -> str:
    rows: list[str] = []
    for item in predictions:
        probability = item.get("churn_probability")
        segment = str(item.get("segment") or "")
        segment_css = segment if segment in {"high", "medium", "low"} else ""
        width = (
            f"{max(0.0, min(1.0, float(probability))) * 100:.2f}"
            if _is_number(probability) else "0"
        )
        threshold = item.get("threshold")
        marker = (
            f'<i style="left:{float(threshold) * 100:.2f}%"></i>'
            if _is_number(threshold) else ""
        )
        bar = (
            f'<div class="pbar"><span class="{segment_css}" style="width:{width}%">'
            f"</span>{marker}</div>"
            f'<span class="mono">{_num(probability)}</span>'
        )

        top = item.get("top_features") or []
        if top and isinstance(top[0], dict):
            label = _esc(top[0].get("label") or top[0].get("feature") or "—")
            impact = top[0].get("impact")
            if _is_number(impact):
                sign = "pos" if impact > 0 else "neg"
                factor = f'{label} <span class="{sign}">{impact:+.2f}</span>'
            else:
                factor = label
        else:
            factor = "—"

        latency_ms = item.get("latency_ms")
        latency_text = f"{float(latency_ms):.1f} мс" if _is_number(latency_ms) else "—"
        rows.append(
            "<tr>"
            f'<td class="mono">{_esc(item.get("customer_id", "—"))}</td>'
            f"<td>{bar}</td>"
            f'<td><span class="badge {segment_css}">'
            f'{_esc(item.get("risk_level") or segment or "—")}</span></td>'
            f'<td class="mono">{_esc(item.get("feature_source") or "—")}</td>'
            f"<td>{factor}</td>"
            f'<td class="mono">{_esc(latency_text)}</td>'
            "</tr>"
        )

    head = (
        "<thead><tr><th>Клиент</th><th>Вероятность оттока</th><th>Риск</th>"
        "<th>Источник фич</th><th>Главный фактор</th><th>Ответ</th></tr></thead>"
    )
    return f"<table>{head}<tbody>{''.join(rows)}</tbody></table>"


def _section_predictions(predictions: Sequence[dict[str, Any]]) -> str:
    if not predictions:
        return ""
    source = next(
        (str(item["feature_source"]) for item in predictions if item.get("feature_source")), "—"
    )
    observation = next(
        (str(item["observation_date"]) for item in predictions if item.get("observation_date")),
        "—",
    )
    riskiest = max(predictions, key=lambda item: float(item.get("churn_probability") or 0.0))
    riskiest_id = riskiest.get("customer_id", "—")
    riskiest_p = float(riskiest.get("churn_probability") or 0.0)

    lead = (
        "Клиенты выбраны автоматически: самые «просроченные» и самые активные по давности "
        f"последней покупки. Признаки взяты из feature store <b>{_esc(source)}</b> на дату "
        f"<b>{_esc(observation)}</b>, поэтому ответ совпадает с тем, что увидит витрина."
    )
    charts = (
        '<div class="grid-2">'
        + _figure(chart_predictions(predictions),
                  "Вероятность оттока по клиентам демо. Пунктир — порог решения: выше него "
                  "клиент попадает в кампанию удержания.")
        + _figure(chart_contributions(riskiest),
                  f"Почему клиент {riskiest_id} в зоне риска: вклад признаков, "
                  f"p = {riskiest_p:.3f}. Красное — повышает риск, зелёное — снижает.")
        + "</div>"
    )
    return (
        '<section id="predictions"><h2>3. Предсказания и объяснения</h2>'
        f'<p class="lead">{lead}</p>{_predictions_table(predictions)}{charts}</section>'
    )


def _section_latency(latency: dict[str, Any], batch: dict[str, Any]) -> str:
    if not latency and not batch:
        return ""
    lead_parts = []
    if _is_number(latency.get("n")):
        lead_parts.append(f"SLA измерен на {int(latency['n'])} последовательных запросах /predict")
    if _is_number(batch.get("n_requested")):
        lead_parts.append(
            f"батч — {_num(batch.get('n_requested'), 0)} клиентов одним вызовом /predict/batch"
        )
    lead = "; ".join(lead_parts) + "." if lead_parts else ""

    facts: list[tuple[str, str]] = []
    if _is_number(batch.get("n_requested")):
        facts.append(("Запрошено в батче", _num(batch.get("n_requested"), 0)))
    if _is_number(batch.get("n_scored")):
        facts.append(("Оценено", _num(batch.get("n_scored"), 0)))
    if _is_number(batch.get("n_missing")):
        facts.append(("Нет в кэше", _num(batch.get("n_missing"), 0)))
    if _is_number(batch.get("wall_ms")):
        facts.append(("Батч целиком", f"{_num(batch['wall_ms'], 1)} мс"))
    if _is_number(batch.get("wall_ms")) and _is_number(batch.get("n_scored")) and batch["n_scored"]:
        facts.append(("На клиента в батче",
                      f"{batch['wall_ms'] / batch['n_scored']:.2f} мс"))
    if _is_number(latency.get("p50_ms")):
        facts.append(("Медиана (p50)", f"{_num(latency['p50_ms'], 1)} мс"))
    if _is_number(latency.get("max_ms")):
        facts.append(("Худший ответ", f"{_num(latency['max_ms'], 1)} мс"))

    charts = _figure(
        chart_latency(latency),
        "Перцентили времени ответа /predict против цели p95 < 100 мс.",
    )
    return (
        '<section id="latency"><h2>4. Скорость отклика и батч</h2>'
        f'<p class="lead">{_esc(lead)}</p>{charts}{_facts(facts)}</section>'
    )


def _section_health(health: dict[str, Any]) -> str:
    if not health:
        return ""
    facts = [
        ("Статус", str(health.get("status") or "—")),
        ("Модель загружена", _num(health.get("model_loaded"))),
        ("Версия модели", str(health.get("model_version") or "—")),
        ("Порог решения", _num(health.get("decision_threshold"))),
        ("Feature store", str(health.get("feature_store") or "—")),
        ("Хранилище", str(health.get("database") or "—")),
        ("Запущен", str(health.get("started_at") or "—")),
        ("Время работы", _uptime(health.get("uptime_seconds"))),
    ]
    return (
        '<section id="health"><h2>5. Состояние сервиса</h2>'
        '<p class="lead">Ответ GET /health в момент сборки отчёта: сервис поднят, модель '
        "активной версии загружена, фичи читаются из того же хранилища, что и в проде.</p>"
        f"{_facts(facts)}</section>"
    )


def build_html(report: dict[str, Any], source: Path | None = None) -> str:
    """Собирает самодостаточную HTML-страницу из словаря demo_report.json."""
    health = report.get("health") if isinstance(report.get("health"), dict) else {}
    model = report.get("model") if isinstance(report.get("model"), dict) else {}
    metrics = model.get("metrics") if isinstance(model.get("metrics"), dict) else {}
    batch = report.get("batch") if isinstance(report.get("batch"), dict) else {}
    latency = report.get("latency") if isinstance(report.get("latency"), dict) else {}
    registry = report.get("registry")
    predictions = [item for item in report.get("predictions") or [] if isinstance(item, dict)]

    stamp = datetime.now().astimezone().strftime("%d.%m.%Y %H:%M")
    source_text = str(source) if source else "reports/demo_report.json"
    parts = [
        "<!DOCTYPE html>",
        '<html lang="ru"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>Retail Churn Radar — отчёт демонстрации</title>",
        f"<style>{CSS}</style>",
        '</head><body><div class="page">',
        _header(report, health, model),
        _kpis(model, metrics, batch, latency),
        _section_model(model, metrics),
        _section_algorithms(registry, metrics.get("base_rate")),
        _section_predictions(predictions),
        _section_latency(latency, batch),
        _section_health(health),
        "<footer>Отчёт собран из "
        f"<code>{_esc(source_text)}</code> {_esc(stamp)} · "
        "пересобрать: <code>python -m scripts.render_report</code></footer>",
        "</div></body></html>",
    ]
    return "\n".join(part for part in parts if part)


def render(report_path: Path, out_path: Path | None = None, *, open_browser: bool = False) -> Path:
    """JSON отчёта -> HTML. Возвращает путь к готовому файлу."""
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{report_path}: ожидался JSON-объект отчёта")
    out_path = out_path or report_path.with_suffix(".html")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(build_html(payload, source=report_path), encoding="utf-8")
    if open_browser:
        webbrowser.open(out_path.resolve().as_uri())
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="HTML-отчёт демонстрации: reports/demo_report.json -> красивый .html"
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT,
                        help="входной JSON (по умолчанию reports/demo_report.json)")
    parser.add_argument("--out", type=Path, default=None,
                        help="куда сохранить HTML (по умолчанию рядом с JSON)")
    parser.add_argument("--open", action="store_true", help="открыть отчёт в браузере")
    args = parser.parse_args(argv)

    report_path = args.report if args.report.is_absolute() else ROOT / args.report
    if not report_path.exists():
        print(f"[!] нет файла {report_path} — сначала выполните python -m scripts.demo",
              file=sys.stderr)
        return 2
    out_path = args.out
    if out_path is not None and not out_path.is_absolute():
        out_path = ROOT / out_path

    target = render(report_path, out_path, open_browser=args.open)
    print(f"OK  {target}  ({target.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

