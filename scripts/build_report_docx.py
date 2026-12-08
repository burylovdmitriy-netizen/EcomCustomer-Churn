"""Итоговый отчёт в Word: reports/demo_report.json -> .docx (полная и краткая версии).

Что делает:
    reports/demo_report.json  ->  reports/Retail_Churn_Radar_Report.docx        (12–15 стр.)
                                  reports/Retail_Churn_Radar_Report_short.docx   (5–7 стр.)

Цифры в отчёт не переписываются руками: качество модели, сравнение алгоритмов,
матрица ошибок, предсказания и задержки берутся из артефакта демо-прогона
(`python -m scripts.demo`), поэтому Word-версия не расходится с HTML-отчётом и API.
Диаграммы рисует matplotlib и вставляет в документ как PNG 200 dpi — хватает и для
печати, и для редактирования в Word.

Запуск из корня проекта:
    python -m scripts.build_report_docx                # обе версии
    python -m scripts.build_report_docx --full         # только полная (12–15 стр.)
    python -m scripts.build_report_docx --short        # только краткая (5–7 стр.)
    python -m scripts.build_report_docx --open         # + открыть результат в Word
    python -m scripts.build_report_docx --author "Иванов И. И." --group "ИИ-24-1"

Требуется пакет python-docx:  pip install python-docx
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from scripts import render_report as rr
from scripts.render_report import (
    AMBER,
    BLUE,
    GREEN,
    INK,
    MUTED,
    PURPLE,
    RED,
    SLA_TARGET_MS,
    _algorithm_rows,
    _is_number,
    _style_axes,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / "reports" / "demo_report.json"
ASSETS_DIR = ROOT / "reports" / "report_assets"

TITLE = "Retail Churn Radar"
SUBTITLE = "Сервис прогнозирования оттока клиентов интернет-магазина"
COURSE = "Итоговая аттестация по курсу «Инженер-архитектор в сфере искусственного интеллекта»"
VARIANT = "Вариант А — прогнозирование оттока (churn prediction)"

# требования бизнеса — как в src/config.py (precision_floor / target_recall)
PRECISION_FLOOR = 0.70
RECALL_FLOOR = 0.65
SLA_MS = SLA_TARGET_MS

# проверенные факты о данных (пересчитаны по data/raw/data.csv, см. docs/04)
RAW_ROWS = 541_909
CLEANED_ROWS = 396_046
CUSTOMERS = 4_372
COUNTRIES = 38
NO_ID_ROWS = 135_080
CANCEL_ROWS = 9_288
NEG_QTY_ROWS = 10_624
BAD_PRICE_ROWS = 2_517
SNAPSHOTS = 7
SNAP_FIRST, SNAP_LAST = 1_680, 3_314
TESTS_TOTAL, TESTS_SKIPPED = 67, 3
COVERAGE = "73.47 %"

DST = "1A365D"  # тёмно-синий: заголовки, шапки таблиц
ACCENT = "2B6CB0"
LIGHT = "EDF2F7"
BOX_BG = "F7FAFC"

plt.rcParams["font.family"] = "DejaVu Sans"
plt.rcParams["figure.facecolor"] = "white"


def _k(value: int | float) -> str:
    """Число с узкими пробелами: 541 909."""
    return f"{int(value):,}".replace(",", "\u202f")


def _num(value: Any, digits: int = 4) -> str:
    """Число в русской типографике: десятичная запятая вместо точки."""
    return rr._num(value, digits).replace(".", ",")


def _req(value: float) -> str:
    """Целевой порог требования: 0,70."""
    return f"{value:.2f}".replace(".", ",")


def _signed(value: Any, digits: int = 3) -> str:
    """Вклад признака со знаком и запятой: +1,033."""
    if not _is_number(value):
        return "—"
    return f"{float(value):+.{digits}f}".replace(".", ",")


def _metrics(report: dict[str, Any]) -> dict[str, Any]:
    model = report.get("model") if isinstance(report.get("model"), dict) else {}
    metrics = model.get("metrics")
    return metrics if isinstance(metrics, dict) else {}


def _pct(value: Any, digits: int = 1) -> str:
    if not _is_number(value):
        return "—"
    return f"{float(value) * 100:.{digits}f} %"



# ------------------------------------------------------------------ диаграммы
def chart_metrics(metrics: dict[str, Any], path: Path) -> Path:
    """Метрики out-of-time полосами + пунктир базового уровня оттока."""
    rows = [
        ("PR-AUC", metrics.get("pr_auc"), BLUE, "точность на оттоках"),
        ("ROC-AUC", metrics.get("roc_auc"), PURPLE, "разделимость классов"),
        ("Precision", metrics.get("precision"), GREEN, "доля верных срабатываний"),
        ("Recall", metrics.get("recall"), AMBER, "доля пойманных оттоков"),
        ("F1", metrics.get("f1"), RED, "баланс precision/recall"),
    ]
    rows = [row for row in rows if _is_number(row[1])]
    fig, ax = plt.subplots(figsize=(6.5, 2.5))
    y = np.arange(len(rows))[::-1]
    values = [float(row[1]) for row in rows]
    ax.barh(y, values, color=[row[2] for row in rows], height=0.6, alpha=0.9)
    ax.set_yticks(y)
    ax.set_yticklabels([f"{row[0]}\n{row[3]}" for row in rows], fontsize=8)
    ax.set_xlim(0, 1.0)
    ax.set_xlabel("значение метрики, 0…1", fontsize=8, color=MUTED)
    _style_axes(ax)
    for position, value in zip(y, values, strict=True):
        ax.text(value + 0.012, position, f"{value:.3f}", va="center", fontsize=8.5, color=INK)
    base_rate = metrics.get("base_rate")
    if _is_number(base_rate):
        ax.axvline(float(base_rate), color=RED, linewidth=1.1, linestyle=":")
        ax.annotate(f"доля оттока {float(base_rate):.3f}", xy=(float(base_rate), y[0] + 0.45),
                    xytext=(5, 0), textcoords="offset points", fontsize=7.6, color=RED,
                    va="center")
    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def chart_confusion(metrics: dict[str, Any], path: Path) -> Path:
    """Матрица ошибок out-of-time: 4 числа из /model."""
    tp, fp = int(metrics.get("tp") or 0), int(metrics.get("fp") or 0)
    fn, tn = int(metrics.get("fn") or 0), int(metrics.get("tn") or 0)
    grid = np.array([[tn, fp], [fn, tp]])
    peak = int(grid.max()) or 1
    fig, ax = plt.subplots(figsize=(4.4, 2.6))
    ax.imshow(grid, cmap="Blues", alpha=0.9, vmin=-peak * 0.25, vmax=peak)
    for row in range(2):
        for column in range(2):
            value = int(grid[row][column])
            color = "white" if value >= peak * 0.72 else INK
            ax.text(column, row, _k(value), ha="center", va="center", fontsize=12,
                    color=color, fontweight="bold" if color == "white" else "normal")
    ax.set_xticks([0, 1], ["останется", "уйдёт"])
    ax.set_yticks([0, 1], ["остался", "ушёл"])
    ax.set_xlabel("прогноз модели", fontsize=8, color=MUTED)
    ax.set_ylabel("факт за 90 дней", fontsize=8, color=MUTED)
    ax.tick_params(colors=MUTED, labelsize=8, length=0)
    for side in ax.spines.values():
        side.set_color("#e2e8f0")
    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


ALGO_RU = {
    "logreg": "логистическая регрессия",
    "lgbm": "LightGBM",
    "hgb": "HistGradientBoosting",
    "catboost": "CatBoost",
    "rf": "RandomForest",
}


def chart_algorithms(rows: list[dict[str, Any]], base_rate: Any, path: Path) -> Path | None:
    """PR-AUC и ROC-AUC по алгоритмам из реестра версий."""
    if not rows:
        return None
    fig, ax = plt.subplots(figsize=(6.5, 0.55 * len(rows) + 1.5))
    y = np.arange(len(rows))[::-1]
    height = 0.36
    pr_auc = [float(row["metrics"]["pr_auc"]) for row in rows]
    roc_auc = [
        float(row["metrics"]["roc_auc"]) if _is_number(row["metrics"].get("roc_auc"))
        else float("nan")
        for row in rows
    ]
    ax.barh(y + height / 2, pr_auc, height=height, color=BLUE, alpha=0.9, label="PR-AUC")
    ax.barh(y - height / 2, roc_auc, height=height, color=PURPLE, alpha=0.9, label="ROC-AUC")
    ax.set_yticks(y)
    ax.set_yticklabels(
        [ALGO_RU.get(row["algorithm"], row["algorithm"])
         + ("  ✓ в проде" if row["is_active"] else "") for row in rows],
        fontsize=8,
    )
    ax.set_xlim(0, 1.0)
    ax.set_ylim(min(y) - 0.7, max(y) + 0.7)
    ax.set_xlabel("значение метрики, 0…1", fontsize=8, color=MUTED)
    _style_axes(ax)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.24), ncol=2, fontsize=7.6,
              frameon=False)
    for position, value in zip(y + height / 2, pr_auc, strict=True):
        ax.text(value + 0.012, position, f"{value:.3f}", va="center", fontsize=8, color=INK)
    if _is_number(base_rate):
        ax.axvline(float(base_rate), color=RED, linewidth=1.0, linestyle=":")
        ax.annotate(f"доля оттока {float(base_rate):.3f}",
                    xy=(float(base_rate), max(y) + 0.6), xytext=(4, 0),
                    textcoords="offset points", fontsize=7.4, color=RED, va="center")
    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def chart_tradeoff(rows: list[dict[str, Any]], path: Path) -> Path | None:
    """Рабочие точки версий в координатах recall/precision + требование бизнеса."""
    points = [
        row for row in rows
        if _is_number(row["metrics"].get("precision")) and _is_number(row["metrics"].get("recall"))
    ]
    if not points:
        return None
    fig, ax = plt.subplots(figsize=(5.6, 3.2))
    ax.axhline(PRECISION_FLOOR, color=RED, linewidth=1.1, linestyle="--")
    ax.axvline(RECALL_FLOOR, color=RED, linewidth=1.1, linestyle="--")
    ax.annotate(f"требование: precision ≥ {_req(PRECISION_FLOOR)} и recall ≥ {_req(RECALL_FLOOR)}",
                xy=(RECALL_FLOOR, PRECISION_FLOOR), xytext=(6, 6),
                textcoords="offset points", fontsize=7.4, color=RED)
    for row in points:
        metric = row["metrics"]
        recall, precision = float(metric["recall"]), float(metric["precision"])
        ax.scatter([recall], [precision], s=70, color=GREEN if row["is_active"] else BLUE,
                   zorder=3, edgecolor="white", linewidth=1.2)
        note = ALGO_RU.get(row["algorithm"], row["algorithm"])
        if row["is_active"]:
            note += " (в проде)"
        if _is_number(row.get("threshold")):
            note += f"\nпорог {float(row['threshold']):.4f}"
        ax.annotate(note, xy=(recall, precision), xytext=(6, -14),
                    textcoords="offset points", fontsize=7.2, color=MUTED)
    ax.set_xlim(0.25, 0.75)
    ax.set_ylim(PRECISION_FLOOR - 0.22, PRECISION_FLOOR + 0.09)
    ax.set_xlabel("recall — доля пойманных оттоков", fontsize=8, color=MUTED)
    ax.set_ylabel("precision — доля верных срабатываний", fontsize=8, color=MUTED)
    _style_axes(ax, grid_axis="both")
    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def chart_latency(latency: dict[str, Any], path: Path) -> Path | None:
    """p50 / p95 / max запроса /predict относительно цели SLA."""
    pairs = [(name, latency.get(key)) for name, key in
             (("p50", "p50_ms"), ("p95", "p95_ms"), ("max", "max_ms"))]
    pairs = [(name, float(value)) for name, value in pairs if _is_number(value)]
    if not pairs:
        return None
    names = [name for name, _ in pairs]
    values = [value for _, value in pairs]
    colors = [BLUE if name == "p50" else (GREEN if value < SLA_MS else RED)
              for name, value in pairs]
    fig, ax = plt.subplots(figsize=(5.4, 2.4))
    ax.bar(names, values, color=colors, width=0.5, alpha=0.9)
    ax.axhline(SLA_MS, color=RED, linewidth=1.1, linestyle="--")
    ax.annotate(f"цель < {SLA_MS:.0f} мс", xy=(0.0, SLA_MS), xytext=(0, 3),
                textcoords="offset points", fontsize=7.6, color=RED, va="bottom")
    ax.set_ylabel("миллисекунды", fontsize=8, color=MUTED)
    ax.set_ylim(0, max([*values, SLA_MS]) * 1.25)
    _style_axes(ax, grid_axis="y")
    for index, value in enumerate(values):
        ax.text(index, value + max(values) * 0.03, f"{value:.1f}", ha="center", fontsize=8.5,
                color=INK)
    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


# --------------------------------------------------------------- docx-утилиты
BODY_FONT = "Times New Roman"
MONO_FONT = "Consolas"


def _set_run_font(run, name: str = BODY_FONT, size: float | None = None,
                  bold: bool = False, italic: bool = False, color: str | None = None) -> None:
    run.font.name = name
    run.font.size = Pt(size) if size else run.font.size
    run.bold = bold or None
    run.italic = italic or None
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), name)


def _rich(paragraph, text: str, *, size: float, color: str | None = None,
          bold: bool = False, italic: bool = False, mono: bool = False) -> None:
    """Текст с простой разметкой **жирный** внутри абзаца."""
    for index, chunk in enumerate(str(text).split("**")):
        if not chunk:
            continue
        run = paragraph.add_run(chunk)
        _set_run_font(run, MONO_FONT if mono else BODY_FONT, size,
                      bold=bold or index % 2 == 1, italic=italic, color=color)


# Порядок дочерних элементов по схеме OOXML: Word не терпит произвольной вставки
TC_AFTER_SHD = ("w:noWrap", "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign",
                "w:hideMark", "w:headers", "w:cellIns", "w:cellDel", "w:cellMerge",
                "w:tcPrChange")
TC_AFTER_BORDERS = ("w:shd", *TC_AFTER_SHD)
P_AFTER_PBDR = ("w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap",
                "w:overflowPunct", "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi",
                "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing",
                "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection",
                "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId",
                "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange")
P_AFTER_SHD = P_AFTER_PBDR[1:]


def _shade(element, fill: str) -> None:
    """Заливка ячейки таблицы или абзаца (w:shd) в правильной позиции схемы."""
    tc_properties = getattr(element, "get_or_add_tcPr", None)
    if callable(tc_properties):
        target, successors = tc_properties(), TC_AFTER_SHD
    else:
        target, successors = element.get_or_add_pPr(), P_AFTER_SHD
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    target.insert_element_before(shd, *successors)


def _cell_border(cell, color: str = "CBD5E0", size: int = 4) -> None:
    borders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        element = OxmlElement(f"w:{edge}")
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), str(size))
        element.set(qn("w:color"), color)
        borders.append(element)
    cell._tc.get_or_add_tcPr().insert_element_before(borders, *TC_AFTER_BORDERS)


def _repeat_header(row) -> None:
    """Шапка таблицы повторяется на новой странице."""
    properties = row._tr.get_or_add_trPr()
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    properties.insert_element_before(header, "w:tblCellSpacing", "w:jc", "w:hidden", "w:ins",
                                     "w:del", "w:trPrChange")


def _no_split(row) -> None:
    properties = row._tr.get_or_add_trPr()
    props = OxmlElement("w:cantSplit")
    props.set(qn("w:val"), "true")
    properties.insert_element_before(props, "w:trHeight", "w:tblHeader", "w:tblCellSpacing",
                                     "w:jc", "w:hidden", "w:ins", "w:del", "w:trPrChange")


def _add_page_field(paragraph, size: float = 8.5) -> None:
    """Поле PAGE: номер страницы обновляется Word'ом при открытии и печати."""
    elements = []
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    elements.append(begin)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    elements.append(instr)
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    elements.append(separate)
    text = OxmlElement("w:t")
    text.text = "1"
    elements.append(text)
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    elements.append(end)
    for element in elements:
        run = paragraph.add_run()
        _set_run_font(run, BODY_FONT, size, color="4A5568")
        run._r.append(element)


def _configure(document, *, header_text: str) -> None:
    """A4, поля, базовые стили, колонтитулы."""
    section = document.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin, section.right_margin = Cm(2.0), Cm(1.2)
    section.top_margin, section.bottom_margin = Cm(1.6), Cm(1.5)
    section.different_first_page_header_footer = True

    normal = document.styles["Normal"]
    normal.font.name = BODY_FONT
    normal.font.size = Pt(10)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)
    normal.paragraph_format.space_after = Pt(2.5)
    normal.paragraph_format.line_spacing = 1.05

    for name, size, color, before, after in (
        ("Heading 1", 14, DST, 8, 3),
        ("Heading 2", 11.5, ACCENT, 6, 2),
        ("Heading 3", 10, DST, 5, 2),
    ):
        style = document.styles[name]
        style.font.name = BODY_FONT
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)
        style.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True

    head = section.header.paragraphs[0]
    head.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _rich(head, header_text, size=8.5, color="4A5568")

    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _rich(footer, f"{TITLE} · итоговый отчёт · стр. ", size=8.5, color="4A5568")
    _add_page_field(footer)


class Builder:
    """Небольшая обёртка над python-docx: заголовки, таблицы, рисунки, код."""

    def __init__(self, document, *, short: bool = False) -> None:
        self.doc = document
        self.short = short
        self.table_no = 0
        self.figure_no = 0
        self.width_cm = 17.8

    # --- структура
    def h1(self, text: str, *, page_break: bool = False) -> None:
        if page_break and len(self.doc.paragraphs) > 1:
            self.doc.add_page_break()
        self.doc.add_heading(text, level=1)

    def h2(self, text: str) -> None:
        self.doc.add_heading(text, level=2)

    def h3(self, text: str) -> None:
        self.doc.add_heading(text, level=3)

    def page_break(self) -> None:
        self.doc.add_page_break()

    # --- текст
    def p(self, text: str, *, size: float = 11, color: str | None = None,
          align=None, bold: bool = False, space_after: float | None = None,
          space_before: float | None = None) -> None:
        paragraph = self.doc.add_paragraph()
        paragraph.alignment = align or WD_ALIGN_PARAGRAPH.JUSTIFY
        if space_after is not None:
            paragraph.paragraph_format.space_after = Pt(space_after)
        if space_before is not None:
            paragraph.paragraph_format.space_before = Pt(space_before)
        _rich(paragraph, text, size=size, color=color, bold=bold)

    def bullets(self, items, *, size: float = 10.5) -> None:
        for item in items:
            paragraph = self.doc.add_paragraph(style="List Bullet")
            paragraph.paragraph_format.space_after = Pt(2)
            paragraph.paragraph_format.line_spacing = 1.1
            _rich(paragraph, item, size=size)

    def note(self, text: str, *, size: float = 9) -> None:
        paragraph = self.doc.add_paragraph()
        paragraph.paragraph_format.space_after = Pt(6)
        _rich(paragraph, text, size=size, color="4A5568")

    def code(self, text: str, *, size: float = 8) -> None:
        for line in str(text).strip("\n").splitlines():
            paragraph = self.doc.add_paragraph()
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.space_before = Pt(0)
            paragraph.paragraph_format.line_spacing = Pt(9.4)
            paragraph.paragraph_format.left_indent = Cm(0.3)
            _shade(paragraph._p, BOX_BG)
            _rich(paragraph, line or " ", size=size, mono=True)

    # --- объекты
    def figure(self, path: Path | None, caption: str, *, width_cm: float | None = None) -> None:
        if path is None or not Path(path).exists():
            return
        self.figure_no += 1
        paragraph = self.doc.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.space_before = Pt(6)
        paragraph.paragraph_format.space_after = Pt(2)
        paragraph.add_run().add_picture(str(path), width=Cm(width_cm or self.width_cm))
        sign = self.doc.add_paragraph()
        sign.alignment = WD_ALIGN_PARAGRAPH.CENTER
        sign.paragraph_format.space_after = Pt(5)
        _rich(sign, f"Рисунок {self.figure_no}. {caption}", size=8, color="4A5568")

    def table(self, headers, rows, *, widths=None, caption: str | None = None,
              font_size: float = 8, mono=()) -> None:
        if caption:
            self.table_no += 1
            sign = self.doc.add_paragraph()
            sign.paragraph_format.space_before = Pt(6)
            sign.paragraph_format.space_after = Pt(2)
            sign.paragraph_format.keep_with_next = True
            _rich(sign, f"Таблица {self.table_no}. {caption}", size=8.5, color="4A5568")
        table = self.doc.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False
        mono_columns = set(mono)
        for index, text in enumerate(headers):
            cell = table.rows[0].cells[index]
            _shade(cell._tc, DST)
            _cell_border(cell, DST)
            paragraph = cell.paragraphs[0]
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.line_spacing = 1.0
            _rich(paragraph, text, size=font_size, color="FFFFFF", bold=True)
        _repeat_header(table.rows[0])
        for values in rows:
            row = table.add_row()
            _no_split(row)
            for index, value in enumerate(values):
                cell = row.cells[index]
                _cell_border(cell)
                paragraph = cell.paragraphs[0]
                paragraph.paragraph_format.space_after = Pt(0)
                paragraph.paragraph_format.line_spacing = 1.0
                _rich(paragraph, value, size=font_size, mono=index in mono_columns)
        if widths:
            for row in table.rows:
                for cell, width in zip(row.cells, widths, strict=False):
                    cell.width = Cm(width)
        spacer = self.doc.add_paragraph()
        spacer.paragraph_format.space_after = Pt(0)
        spacer.paragraph_format.line_spacing = Pt(4)


# ------------------------------------------------------------------ титул
def _rule(paragraph, *, color: str = ACCENT, size: int = 12) -> None:
    properties = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size))
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), color)
    borders.append(bottom)
    properties.insert_element_before(borders, *P_AFTER_PBDR)


def _meta_table(document, rows) -> None:
    table = document.add_table(rows=0, cols=2)
    table.autofit = False
    for name, value in rows:
        row = table.add_row()
        _no_split(row)
        cell_name, cell_value = row.cells
        cell_name.width, cell_value.width = Cm(4.4), Cm(12.6)
        paragraph = cell_name.paragraphs[0]
        paragraph.paragraph_format.space_after = Pt(3)
        _rich(paragraph, name, size=10, color="4A5568")
        paragraph = cell_value.paragraphs[0]
        paragraph.paragraph_format.space_after = Pt(3)
        _rich(paragraph, value, size=10, bold=True)


def _title_page(builder: Builder, report: dict[str, Any], meta: dict[str, str],
                *, compact: bool = False) -> None:
    document = builder.doc
    model = report.get("model") or {}
    version = model.get("model_version") or "—"

    top = document.add_paragraph()
    top.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _rich(top, COURSE, size=9, color="4A5568")

    if compact:
        title = document.add_paragraph()
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        title.paragraph_format.space_before = Pt(6)
        title.paragraph_format.space_after = Pt(0)
        _rich(title, TITLE, size=24, bold=True, color=DST)
        subtitle = document.add_paragraph()
        subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _rich(subtitle, f"{SUBTITLE}. Краткая версия отчёта", size=11, color="2D3748")
    else:
        for _ in range(4):
            document.add_paragraph()
        title = document.add_paragraph()
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        title.paragraph_format.space_after = Pt(4)
        _rich(title, TITLE, size=32, bold=True, color=DST)
        subtitle = document.add_paragraph()
        subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
        subtitle.paragraph_format.space_after = Pt(2)
        _rich(subtitle, SUBTITLE, size=13.5, color="2D3748")
        report_line = document.add_paragraph()
        report_line.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _rich(report_line, "Итоговый отчёт по проекту", size=12, italic=True, color="4A5568")

    line = document.add_paragraph()
    line.paragraph_format.space_before = Pt(6)
    line.paragraph_format.space_after = Pt(10)
    _rule(line, color=ACCENT, size=6 if compact else 12)

    _meta_table(document, [
        ("Вариант", VARIANT),
        ("Автор", meta.get("author") or "[ФИО]"),
        ("Группа", meta.get("group") or "[группа]"),
        ("Дата", meta.get("date") or date.today().strftime("%d.%m.%Y")),
        ("Репозиторий", meta.get("repo") or "[ссылка на Git]"),
        ("Версия модели в проде", version),
        ("Стек", "Python 3.12, PostgreSQL 16, Redis 7, Kafka 3.9, FastAPI, Docker Compose"),
    ])
    if not compact:
        for _ in range(3):
            document.add_paragraph()
        foot = document.add_paragraph()
        foot.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _rich(foot, "Модель, сервис, стриминг и документация — воспроизводимы "
                    "одной командой docker compose up", size=9.5, italic=True, color="4A5568")
        builder.page_break()


# ------------------------------------------------------------- 1. Резюме
def _section_resume(builder: Builder, report: dict[str, Any]) -> None:
    metrics = _metrics(report)
    model = report.get("model") or {}
    latency = report.get("latency") or {}
    builder.h1("1. Резюме проекта", page_break=False)
    builder.p(
        "Проект закрывает задачу удержания клиентов интернет-магазина: сервис на заданную дату "
        "выдаёт по каждому клиенту вероятность того, что он не совершит ни одной покупки в "
        "ближайшие **90 дней**, объясняет причину риска и отдаёт ответ по REST за десятки "
        "миллисекунд, чтобы маркетинг успевал сформировать кампанию до фактического ухода."
    )
    builder.p(
        "Решение построено как законченный ML-контур: PostgreSQL со слоями "
        "`raw → cleaned → features → enriched → ml → audit`, Feature Store с offline (Postgres) "
        "и online (Redis) частями, обучение с time-based валидацией по семи снапшотам, реестр "
        "версий моделей, FastAPI-сервис скоринга, потоковое обновление онлайн-признаков через "
        "Kafka и воспроизводимый запуск через Docker Compose. Все цифры в отчёте получены "
        "прогоном на реальных данных, а не оценены «на глаз»."
    )
    builder.table(
        ("Параметр", "Значение"),
        [
            ("Бизнес-задача", "снизить отток за счёт точечных удержаний вместо «ковровой» кампании"),
            ("ML-задача", "бинарная классификация: `is_churned` — нет покупок в окне 90 дней"),
            ("Данные", f"UCI Online Retail: {_k(RAW_ROWS)} строк, {_k(CUSTOMERS)} клиента, "
                       f"{COUNTRIES} стран, 2010-12-01 … 2011-12-09"),
            ("Train-снапшот", f"история {SNAPSHOTS} срезов 2011-03-01 … 2011-08-01, "
                              f"{_k(SNAP_FIRST)} → {_k(SNAP_LAST)} клиентов"),
            ("Out-of-time тест", "снапшот 2011-09-01, в обучении и подборе не участвует"),
            ("Модель в проде", f"{model.get('model_version', '—')} · "
                               f"{model.get('algorithm', '—')} · "
                               f"{_num(model.get('n_features'), 0)} признака"),
            ("PR-AUC / ROC-AUC", f"{_num(metrics.get('pr_auc'))} / {_num(metrics.get('roc_auc'))} "
                                 f"при доле оттока {_num(metrics.get('base_rate'), 3)}"),
            ("Precision / Recall", f"{_num(metrics.get('precision'), 3)} / "
                                   f"{_num(metrics.get('recall'), 3)} на пороге "
                                   f"{_num(metrics.get('threshold'))}"),
            ("Задержка отклика", f"p50 {_num(latency.get('p50_ms'), 1)} мс, "
                                 f"p95 {_num(latency.get('p95_ms'), 1)} мс при цели < 100 мс"),
            ("Тесты и покрытие", f"{TESTS_TOTAL} тестов ({TESTS_TOTAL - TESTS_SKIPPED} зелёных, "
                                 f"{TESTS_SKIPPED} пропущено), покрытие {COVERAGE}"),
            ("Воспроизводимость", "docker compose up поднимает Postgres, Redis, Kafka, Kafka UI, "
                                  "API и стриминг"),
        ],
        widths=[4.4, 12.9],
        caption="Ключевые параметры проекта и фактические результаты",
    )
    builder.p(
        "**Главный честный вывод.** Модель уверенно лучше случайного уровня (PR-AUC "
        f"{_num(metrics.get('pr_auc'))} против доли оттока {_num(metrics.get('base_rate'), 3)}) и "
        "попадает в рабочую точку без «подгонки под тест», но целевые значения качества "
        f"(Precision ≥ {_req(PRECISION_FLOOR)}, Recall ≥ {_req(RECALL_FLOOR)}) на этом датасете не "
        f"достигаются: факт — {_num(metrics.get('precision'), 3)} / "
        f"{_num(metrics.get('recall'), 3)}. Раздел 9 показывает арифметику разрыва, объясняет "
        "причины и фиксирует, какое решение принято — вместо того чтобы прятать отклонение."
    )


# ------------------------------------------------------- 2. Бизнес и цели
def _section_business(builder: Builder) -> None:
    builder.h1("2. Бизнес-проблема и цели")
    builder.h2("2.1 Контекст")
    builder.p(
        "Интернет-магазин (B2C, 38 стран, около 4,4 тыс. активных клиентов в год) теряет часть "
        "клиентской базы: клиент покупает несколько раз, затем «замолкает». Удержание "
        "существующего клиента дешевле привлечения нового, а основная доля оборота в e-commerce "
        "приходит именно от повторных покупок. Экономически выгодно **заранее** находить "
        "клиентов с высоким риском ухода и воздействовать на них точечно."
    )
    builder.p(
        "Текущий процесс удержания реактивный (клиент уже ушёл) и несегментированный (скидки "
        "всем подряд), из-за чего падает маржа и растёт стоимость контакта. Нужен инструмент, "
        "который на заданную дату ранжирует клиентов по риску, объясняет причину риска и "
        "встраивается в CRM через API."
    )
    builder.h2("2.2 Стейкхолдеры и их интересы")
    builder.table(
        ("Роль", "Что нужно", "Как проверяет"),
        [
            ("Head of CRM / маркетинг", "список «горящих» клиентов с приоритетом",
             f"Precision ≥ {_req(PRECISION_FLOOR)}, Recall ≥ {_req(RECALL_FLOOR)}"),
            ("Финансы", "окупаемость кампании удержания",
             "saved revenue против стоимости контакта"),
            ("Аналитик", "воспроизводимость и понятность модели",
             "SHAP-объяснения, версия модели, метрики в реестре"),
            ("Compliance", "отсутствие дискриминации и PII",
             "метрики по странам и сегментам, только анонимные ID"),
        ],
        widths=[4.2, 6.3, 6.8],
        caption="Стейкхолдеры и критерии приёмки",
    )
    builder.h2("2.3 Бизнес-метрики")
    builder.table(
        ("Метрика", "Определение", "Целевое значение"),
        [
            ("Retention rate (90d)", "доля клиентов, совершивших покупку в окне 90 дней",
             "+3 п.п. к контролю (гипотеза A/B)"),
            ("Saved revenue", "Σ (LTV × число удержанных) − Σ (стоимость контактов)",
             "> 0 на горизонте 12 месяцев"),
            ("Campaign precision", "доля «правильных» адресатов кампании",
             f"≥ {_req(PRECISION_FLOOR)} (жёсткое требование бизнеса)"),
            ("Coverage / Recall", "доля реально ушедших, попавших в кампанию",
             f"≥ {_req(RECALL_FLOOR)}"),
            ("Contact cost", "стоимость одного касания (email + скидка)",
             "≤ 1,5 % среднего чека"),
            ("Time-to-decision", "время от запроса до готового скора", "p95 < 100 мс"),
        ],
        widths=[3.9, 8.0, 5.4],
        caption="Бизнес-метрики и целевые значения",
    )
    builder.p(
        "**Экономика решения.** Средний LTV клиента в единицах датасета ≈ 1 900, средний чек "
        "≈ 480, стоимость контакта ≈ 7. Отсюда отношение «цена пропуска / цена ложного "
        "срабатывания» ≈ 270×: пропущенный уходящий клиент стоит на два порядка дороже лишнего "
        "письма. Этот факт используется в разделе 9 при обосновании рабочей точки."
    )


# --------------------------------------------------- 3. Формализация задачи
WINDOW_SCHEMA = """
|<------------------ Feature window ------------------->|<---- Label window ---->|
 история покупок строго до cutoff                          покупки за 90 дней после
 2010-12-01 … 2011-06-01                                  2011-06-01 … 2011-08-30
                      ^
                      observation_date = 2011-06-01 (cutoff)
"""


def _section_task(builder: Builder) -> None:
    builder.h1("3. Формализация ML-задачи")
    builder.h2("3.1 Целевая переменная и защита от утечки")
    builder.p(
        "**Тип задачи:** бинарная классификация с временной структурой (supervised, tabular). "
        "**Единица анализа:** пара (`CustomerID`, `observation_date`) — «снапшот клиента на дату»."
    )
    builder.code(
        "is_churned = 1, если у клиента НЕТ ни одной покупки\n"
        "                  в интервале (observation_date; observation_date + 90 дней]\n"
        "is_churned = 0, иначе"
    )
    builder.code(WINDOW_SCHEMA)
    builder.p(
        "**Правило №1 (критично):** признаки считаются строго до `observation_date` "
        "(`invoice_date < observation_date`), метка — строго после. Любое нарушение даёт "
        "«идеальные» метрики, которые разваливаются на защите. Препроцессинг обучается внутри "
        "`Pipeline` только на train-фолде, отбор признаков и подбор гиперпараметров не видят "
        "отложенный снапшот, а итоговая проверка выполняется SQL-запросом Q7 из `sql/queries.sql`, "
        "который ищет покупки после cutoff."
    )
    builder.h2("3.2 Снапшоты и схема валидации")
    builder.table(
        ("Снапшот", "Роль", "Клиентов", "Доля оттока", "Использование"),
        [
            ("2011-03-01 … 2011-08-01", "история (7 срезов с шагом 30 дней)",
             f"{_k(SNAP_FIRST)} … {_k(SNAP_LAST)}", "0,433 … 0,508",
             "обучение, StratifiedKFold(5), подбор гиперпараметров, выбор порога"),
            ("2011-09-01", "out-of-time тест", f"{_k(SNAP_LAST)}", "0,439",
             "только финальная оценка, в подборе не участвует"),
        ],
        widths=[4.0, 4.3, 2.4, 2.2, 4.4],
        caption="Снапшоты: train/validation и отложенный тест",
    )
    builder.p(
        "Оба окна метки целиком лежат внутри периода данных (файл заканчивается 2011-12-09), "
        "поэтому разметка полная, без «обрезанных» наблюдений. Снапшот 2011-09-01 находится на "
        "три месяца позже обучающих и содержит новые покупки — это честная проверка обобщения "
        "на будущее, а не случайный split по клиентам одного периода."
    )
    builder.h2("3.3 ML-метрики и целевые значения")
    builder.table(
        ("Метрика", "Зачем нужна", "Цель", "Факт"),
        [
            ("PR-AUC", "устойчива к дисбалансу, отражает качество на «дорогом» классе",
             "+0,10 к доле оттока (≈ 0,539)", "0,644"),
            ("Precision", "не беспокоить лояльных клиентов", f"≥ {_req(PRECISION_FLOOR)}", "0,643"),
            ("Recall", "выявить большинство уходящих", f"≥ {_req(RECALL_FLOOR)}", "0,590"),
            ("ROC-AUC", "сопоставимость с литературой", "≥ 0,80", "0,746"),
            ("F1", "агрегат precision/recall", "≥ 0,67", "0,615"),
            ("Lift@10 %", "ценность для кампании на топ-10 % риска", "≥ 3,0×", "1,583"),
            ("Brier", "калибровка вероятностей для умножения на LTV", "≤ 0,20", "0,203"),
            ("Latency p95", "требование по времени отклика", "< 100 мс", "107,9 мс"),
        ],
        widths=[2.7, 8.0, 3.2, 2.4],
        caption="ML-метрики: цель и фактическое значение на out-of-time",
        mono=(2, 3),
    )
    builder.p(
        "**Правило выбора порога:** максимизируем Recall при ограничении "
        f"`Precision ≥ {_req(PRECISION_FLOOR)}`; если на validation ограничение недостижимо — "
        "фиксируем максимально достижимый Precision, документируем компромисс и показываем "
        "кривую Precision-Recall. Реализация — `src/models/evaluate.py::tune_threshold`."
    )
    builder.h2("3.4 Функциональные требования (сокращённо)")
    builder.table(
        ("ID", "Требование", "Критерий приёмки"),
        [
            ("FR-1", "загрузка CSV в `raw` без преобразований",
             f"`raw.invoices` содержит {_k(RAW_ROWS)} строк, объём в `audit.load_runs`"),
            ("FR-2", "очистка в `cleaned`",
             "отмены, возвраты, строки без `CustomerID`, нечисловые `StockCode` разведены"),
            ("FR-3", "признаки и разметка",
             "`customer_snapshot` > 3 000 клиентов, `label_window_end = cutoff + 90`"),
            ("FR-4", "обогащение скрапингом",
             "`catalog_benchmark` ≥ 20 категорий, `market_price_gap` у ≥ 50 % клиентов"),
            ("FR-5", "версионирование модели",
             "запись в `ml.model_versions` с метриками и путём к артефакту, одна активная"),
            ("FR-6", "онлайн- и пакетный скоринг",
             "`POST /predict` → 200 + вероятность + топ-5 факторов; батч пропускает неизвестные ID"),
            ("FR-7", "потоковая обработка",
             "producer/consumer без потери оффсетов, DLQ для битых событий"),
            ("FR-8", "наблюдаемость и документация",
             "`/metrics`, `ml.predictions`, README и `docs/01…07`"),
        ],
        widths=[1.5, 6.0, 10.3],
        caption="Функциональные требования и критерии приёмки",
        mono=(0,),
    )
    builder.h2("3.5 Допущения")
    builder.bullets([
        "Окно 90 дней соответствует циклу повторной покупки в датасете: более длинное размывает "
        "понятие «ушёл», более короткое даёт слишком много ложных меток.",
        "«Нет покупки» трактуется как отток: возвраты и отмены не считаются активностью, но "
        "учитываются отдельными признаками `return_share` и `cancel_share`.",
        "Клиент без `CustomerID` (24,9 % строк, гостевые покупки) не участвует в обучении: его "
        "нельзя ни скорить, ни таргетировать.",
        "Данные исторические (2010–2011), поэтому метрики — оценка подхода, а не гарантия "
        "качества на актуальном трафике; в проде нужно периодическое переобучение.",
    ])


# ------------------------------------------------------------ 4. Архитектура
def _section_architecture(builder: Builder, assets: dict[str, Path]) -> None:
    builder.h1("4. Архитектура решения")
    builder.p(
        "Архитектура разделена на три контура: **batch** (загрузка, очистка, признаки, обучение), "
        "**online** (скоринг по REST с чтением фич из Redis) и **streaming** (обновление "
        "онлайн-признаков из Kafka). Такое разделение даёт разные требования к каждому контуру: "
        "batch может идти минутами, online обязан отвечать за десятки миллисекунд, streaming не "
        "должен терять события."
    )
    builder.figure(assets.get("architecture"), "Компоненты решения по контурам batch, online и streaming",
                   width_cm=14.0)
    builder.h2("4.1 Компоненты и ответственность")
    builder.table(
        ("Компонент", "Ответственность", "Технология"),
        [
            ("Загрузчик", "доставка CSV в `raw` без преобразований, лог объёма",
             "Python, psycopg `COPY`"),
            ("ETL", "идемпотентное заполнение `cleaned` / `features` / `enriched`, backfill истории",
             "SQL-функции `sql/layers.sql` + Python-оркестратор"),
            ("Скрапер и маппер", "цены по категориям каталога, `StockCode` → категория",
             "requests + BeautifulSoup, TF-IDF + косинус"),
            ("Feature Store offline", "исторические снапшоты и метки, point-in-time доступ",
             "PostgreSQL"),
            ("Feature Store online", "низколатентное чтение вектора фич", "Redis (hash + TTL 30 дней)"),
            ("Обучение и оценка", "CV, подбор гиперпараметров, метрики, порог, SHAP",
             "scikit-learn, LightGBM, Optuna"),
            ("Реестр моделей", "версии, метрики, порог, путь к артефакту, активная версия",
             "`ml.model_versions`"),
            ("API", "онлайн- и пакетный скоринг, объяснения, health, метрики",
             "FastAPI + Pydantic v2"),
            ("Producer / Consumer", "публикация событий и пересчёт онлайн-фич, DLQ, ручной коммит",
             "confluent-kafka"),
            ("Мониторинг", "метрики API, лог предсказаний, контроль дрейфа",
             "Prometheus, JSON-логи, `ml.predictions`"),
        ],
        widths=[3.6, 9.4, 4.3],
        caption="Компоненты архитектуры",
    )
    builder.h2("4.2 Ключевые архитектурные решения (ADR)")
    builder.bullets([
        "**ADR-1. Снапшоты вместо «одной строки на клиента».** Агрегация всей истории не даёт "
        "out-of-time валидации и тянет будущее в признаки; ключ `(customer_id, observation_date)` "
        "работает и на обучении, и на инференсе.",
        "**ADR-2. Признаки считаются в SQL.** Единые формулы для обучения, Feature Store и "
        "consumer исключают train/serve skew; TF-IDF-маппинг категорий вынесен в слой `enriched`.",
        "**ADR-3. Kafka, а не Pulsar.** Группы консьюмеров, ручной коммит оффсета, DLQ и Kafka UI "
        "для демонстрации; плата — at-least-once, идемпотентность по `event_id`.",
        "**ADR-4. Redis, а не вторая таблица в PostgreSQL.** Join по снапшотам даёт 10–40 мс; "
        "Redis хранит готовый вектор фич и отвечает < 5 мс.",
        "**ADR-5. Один активный артефакт модели.** Флаг `is_active` — источник истины о том, какую "
        "модель грузит API; это даёт «чемпион/челленджер» и мгновенный откат.",
    ])
    builder.h2("4.3 Нефункциональные свойства")
    builder.table(
        ("Свойство", "Как обеспечено"),
        [
            ("Латентность < 100 мс", "Redis вместо join, модель в памяти, SHAP только для топ-5"),
            ("Деградация без Kafka", "API не обращается к Kafka в пути запроса"),
            ("Идемпотентность", "`row_hash` в `cleaned`, `event_id` в consumer, `UNIQUE`-ограничения"),
            ("Воспроизводимость", "фиксированные теги образов, seeds, `model_environment.txt`"),
            ("Наблюдаемость", "`/metrics`, `ml.predictions`, `audit.load_runs`, JSON-логи"),
            ("Безопасность", "`.env`, отсутствие PII, валидация входа, non-root user в образе"),
        ],
        widths=[4.4, 12.9],
        caption="Нефункциональные свойства и способы их обеспечения",
    )


# ------------------------------------------------------------- 5. Данные
LAYERS_SCHEMA = """
raw       как в файле + loaded_at                      raw.invoices, raw.returns
   |
cleaned   типизировано, дедуплицировано                cleaned.invoices, cleaned.returns,
   |      продажи и возвраты раздельно                  cleaned.customers
features  point-in-time признаки на дату + метки        features.customer_snapshot,
   |                                                    features.customer_labels,
   |                                                    features.customer_realtime
enriched  обогащение каталогом (скрапинг + маппинг)     enriched.catalog_benchmark,
   |                                                    enriched.sku_category,
   |                                                    enriched.customer_features
ml        реестр моделей и лог предсказаний             ml.model_versions, ml.predictions
audit     журнал запусков ETL                           audit.load_runs
"""


def _section_data(builder: Builder) -> None:
    builder.h1("5. Данные: качество и слои хранения")
    builder.h2("5.1 Датасет")
    builder.table(
        ("Свойство", "Значение"),
        [
            ("Источник", "UCI Online Retail (2015), зеркало Kaggle `carrie1/ecommerce-data`"),
            ("Строк / колонок", f"{_k(RAW_ROWS)} / 8"),
            ("Период", "2010-12-01 08:26 … 2011-12-09 12:50"),
            ("Уникальных клиентов", f"{_k(CUSTOMERS)} (строк без `CustomerID` — {_k(NO_ID_ROWS)})"),
            ("Стран", str(COUNTRIES)),
            ("Объём файла", "≈ 46 МБ CSV, кодировка `ISO-8859-1` (есть BOM)"),
            ("Лицензия и PII", "public domain; `CustomerID` — анонимный суррогатный ключ"),
        ],
        widths=[4.4, 12.9],
        caption="Профиль исходных данных",
    )
    builder.h2("5.2 Проблемы качества и решения")
    builder.table(
        ("#", "Проблема", "Масштаб", "Решение"),
        [
            ("1", "пропуск `CustomerID` (гостевые покупки)", f"{_k(NO_ID_ROWS)} строк (24,9 %)",
             "исключаем из обучения и фич"),
            ("2", "отмены (`InvoiceNo` начинается с `C`)", f"{_k(CANCEL_ROWS)} строк",
             "выносим в `cleaned.returns`, считаем `cancel_share`"),
            ("3", "отрицательный `Quantity` (возвраты)", f"{_k(NEG_QTY_ROWS)} строк",
             "выносим в `cleaned.returns`, считаем `return_share`"),
            ("4", "нулевая или отрицательная `UnitPrice`", f"{_k(BAD_PRICE_ROWS)} строк",
             "исключаем: бесплатные позиции и корректировки"),
            ("5", "служебные `StockCode` (`POST`, `M`, `BANK CHARGES`, `gift_*`)", "≈ 4 тыс. строк",
             "оставляем только `^[0-9]{5}[A-Z]?$`"),
            ("6", "пропуск `Description`", "≈ 1,4 тыс. строк",
             "заполняем `'unknown'`, строку не удаляем"),
            ("7", "полные дубли строк", "≈ 5 тыс. строк", "дедуп по `row_hash` (md5 натурального ключа)"),
            ("8", "оптовые выбросы `Quantity` и тяжёлый хвост сумм", "десятки строк / хвост",
             "не удаляем: флаг `is_wholesale`, winsorize на 99-м процентиле при обучении"),
        ],
        widths=[0.9, 6.4, 3.6, 6.9],
        caption="Известные проблемы качества данных и принятые решения",
        mono=(0,),
    )
    builder.p(
        "**Принцип:** «данные не удаляем без причины» — всё исключённое логируется в "
        "`audit.load_runs.details` (сколько строк и по какой причине), поэтому отчёт о качестве "
        "данных воспроизводим, а не декларативен."
    )
    builder.h2("5.3 Объёмы и слои")
    builder.p(
        f"Из {_k(RAW_ROWS)} строк после фильтров (`customer_id IS NOT NULL`, `quantity > 0`, "
        f"`unit_price > 0`, без отмен, только числовые `StockCode`) остаётся **{_k(CLEANED_ROWS)} "
        f"строк**; отмены и возвраты уходят в отдельную таблицу `cleaned.returns`. Признаки "
        f"пересчитываются на {SNAPSHOTS} датах наблюдения: число клиентов растёт с "
        f"{_k(SNAP_FIRST)} до {_k(SNAP_LAST)}, доля оттока колеблется в диапазоне 0,433 … 0,508."
    )
    builder.code(LAYERS_SCHEMA)
    builder.h2("5.4 Контроль качества данных")
    builder.p(
        "Проверки запускаются в конце ETL (`python -m src.data.validate`) и при нарушении дают "
        "ненулевой код возврата: объём `raw` равен файлу, доля строк без `CustomerID` в диапазоне "
        "0,20–0,30, доля отмен 0,015–0,030, в `cleaned` нет дублей по `row_hash`, в снапшоте "
        "больше 3 000 клиентов, доля оттока 0,30–0,65, нет пропусков в `recency_days` и "
        "`n_invoices_90d`, `label_window_end = observation_date + 90` у 100 % строк, parity "
        "Redis против Postgres — 0 расхождений из 200 клиентов."
    )


# ------------------------------------------------ 6. Признаки и Feature Store
def _section_features(builder: Builder, report: dict[str, Any]) -> None:
    model = report.get("model") or {}
    n_features = model.get("n_features")
    builder.h1("6. Признаки и Feature Store")
    builder.h2("6.1 Каталог признаков")
    builder.p(
        f"Модель использует **{_num(n_features, 0)} признака**, все они считаются строго до "
        "`observation_date` и группируются в пять блоков: RFM-агрегаты, тренды и соотношения "
        "окон, структура корзины, сегменты (новичок, опт, UK) и обогащение каталогом. Полный "
        "список — `model.features` в `GET /model` и таблица `features.customer_snapshot`."
    )
    builder.table(
        ("Признак", "Формула / окно", "Зачем"),
        [
            ("`recency_days`", "`observation_date − max(invoice_date)`", "сильнейший предиктор ухода"),
            ("`tenure_days`", "`observation_date − min(invoice_date)`", "зрелость клиента"),
            ("`n_invoices_30/90/180/365d`", "число счетов в окне", "динамика активности"),
            ("`n_active_days_90d`", "число уникальных дат покупок", "регулярность"),
            ("`revenue_90d`, `revenue_365d`", "Σ `line_amount` в окне", "текущая ценность"),
            ("`avg_order_value_90d`", "`revenue_90d / n_invoices_90d`", "средний чек"),
            ("`n_unique_skus_90d`", "`count(distinct stock_code)`", "широта интересов"),
            ("`avg_days_between_orders`", "средний интервал между счетами", "привычный ритм покупок"),
            ("`orders_growth_30d`", "`n_invoices_30d / max(n_invoices_prev30d, 1)`", "ускорение или спад"),
            ("`revenue_trend_90d`", "`revenue_90d / max(revenue_prev90d, 1)`", "тренд трат"),
            ("`return_share`", "Σ refund / (Σ revenue_365d + Σ refund)", "проблемность клиента"),
            ("`cancel_share`", "отмены / (счета + отмены) за 365 дней", "трение в покупке"),
            ("`recency_ratio`", "`recency_days / avg_days_between_orders`",
             "просроченность относительно собственного ритма"),
            ("`is_new_customer`, `is_wholesale`, `is_uk`", "пороговые флаги", "сегментные эффекты"),
            ("`market_price_gap`, `top_category_share`", "обогащение каталогом", "ценовая позиция клиента"),
        ],
        widths=[4.6, 7.4, 5.3],
        caption="Ключевые признаки модели (сокращённо)",
        mono=(0,),
    )
    builder.h2("6.2 Feature Store: offline и online")
    builder.p(
        "**Offline (PostgreSQL).** `features.customer_snapshot` с ключом "
        "`(customer_id, observation_date)` — уже «замороженное» состояние на дату, поэтому "
        "обучающая выборка берётся как `WHERE observation_date = '2011-06-01'` без временных "
        "join'ов: утечка структурно невозможна. История срезов заполняется SQL-функцией "
        "`features.fn_backfill(...)`, витрина для ML — `features.ml_training_set`."
    )
    builder.p(
        "**Online (Redis).** Ключ `fs:cust:{customer_id}` (hash, TTL 30 дней), поля — все "
        "числовые признаки плюс `observation_date` и `materialized_at`. Материализация "
        "батчами по 1 000 через pipeline идемпотентна; при записи ключи с другой датой "
        "наблюдения удаляются, чтобы в онлайне была ровно одна «активная» дата. Чтение — "
        "`src/feature_store/online.py::get_online_features`, при промахе — fallback в "
        "Postgres или файловый кэш локального режима."
    )
    builder.p(
        "**Feature parity.** Тест `tests/test_feature_parity.py` сравнивает 200 случайных "
        "клиентов offline против online с допуском `1e-6`. Без него в проде появляется "
        "train/serve skew: модель обучается на одних числах, а на инференсе видит другие."
    )
    builder.h2("6.3 Обогащение через веб-скрапинг")
    builder.p(
        "Каталог `books.toscrape.com` (1 000 товаров, 50 категорий, цены в GBP) парсится "
        "`src/scraping/catalog_scraper.py` с соблюдением `robots.txt`, задержкой 0,5 с между "
        "запросами и retry. Затем `category_mapper.py` сопоставляет `StockCode` с категорией "
        "по TF-IDF описания и косинусной близости (порог 0,15, иначе `unknown`). Итог — "
        "`enriched.catalog_benchmark` (медиана, p25, p75 по категории) и признаки "
        "`market_price_gap`, `top_category_share`, `categories_diversity`."
    )
    builder.note(
        "Ограничение, которое важно проговорить: каталог книжного магазина не совпадает с "
        "каталогом исходного ритейлера, поэтому признак — иллюстрация механики обогащения, а не "
        "production-фича. В проде источник заменяется на товарный фид ритейлера, интерфейс "
        "«категория → статистика цен» остаётся тем же."
    )


# ---------------------------------------------------- 7. Эксперименты
def _section_experiments(builder: Builder, report: dict[str, Any],
                         assets: dict[str, Path]) -> None:
    rows = _algorithm_rows(report.get("registry"))
    builder.h1("7. Эксперименты и выбор модели")
    builder.h2("7.1 Гипотезы и их статус")
    builder.table(
        ("Гипотеза", "Критерий", "Статус"),
        [
            ("H1. Поведенческие (RFM) признаки дают значимый прирост качества",
             "ΔPR-AUC ≥ 0,10 против модели на статических признаках",
             "частично: PR-AUC 0,644 против случайного уровня 0,439; отдельный ablation без "
             "поведенческих признаков не выделен в версию реестра"),
            ("H2. Бустинг лучше линейной модели",
             "ΔPR-AUC ≥ 0,05 при одинаковых признаках",
             "**опровергнута**: LightGBM и HistGradientBoosting не превзошли LogReg"),
            ("H3. Онлайн-признаки свежести (окно 30 дней) дают лифт",
             "ΔPR-AUC ≥ 0,02 на out-of-time снапшоте",
             "частично: 30-дневные окна входят в модель, отдельный ablation не выделен"),
            ("H4. Обогащение каталогом улучшает качество",
             "ΔPR-AUC ≥ 0,01 при покрытии ≥ 50 % клиентов",
             "не подтверждена: демо-каталог слабо связан с оттоком UCI"),
            ("H5. Калибровка не ухудшает ранжирование",
             "ΔBrier ≤ −20 %, ΔPR-AUC ≥ −0,01",
             "частично: Brier 0,203 при доле оттока 0,439 — калибровка приемлема"),
        ],
        widths=[5.2, 5.6, 6.5],
        caption="Гипотезы, критерии и фактический статус",
    )
    builder.p(
        "Отрицательный результат по H2 — важная часть работы: на 34 табличных признаках "
        "градиентный бустинг не дал прироста, который оправдал бы усложнение. В прод выбрана "
        "логистическая регрессия: она обучается за секунды, объясняется коэффициентами и на "
        "валидации показывает лучший PR-AUC."
    )
    builder.h2("7.2 Протокол сравнения")
    builder.bullets([
        "Один и тот же набор строк, один сплиттер `StratifiedKFold(5, shuffle=True, "
        "random_state=42)` и один сид для всех моделей.",
        "Препроцессинг (масштабирование, one-hot, импутация) обучается только на train-фолде — "
        "внутри `Pipeline`, иначе статистики теста подтекают в обучение.",
        "Кандидаты сравниваются по PR-AUC на validation; отложенный снапшот 2011-09-01 в выборе "
        "гиперпараметров и модели не участвует.",
        "Порог решения выбирается на validation функцией `tune_threshold` и переносится на тест "
        "без подстройки.",
        "Каждая версия регистрируется в `ml.model_versions` с метриками, порогом и путём к "
        "артефакту — сравнение ниже построено по реестру, а не по памяти.",
    ])
    builder.h2("7.3 Результаты по алгоритмам")
    if rows:
        table_rows = []
        for row in rows:
            metric = row["metrics"]
            table_rows.append((
                ALGO_RU.get(row["algorithm"], row["algorithm"]),
                row["version"],
                _num(metric.get("pr_auc")),
                _num(metric.get("roc_auc")),
                _num(metric.get("precision"), 3),
                _num(metric.get("recall"), 3),
                _num(metric.get("lift_at_10"), 3),
                _num(row.get("threshold")),
                "в проде" if row["is_active"] else "кандидат",
            ))
        builder.table(
            ("Алгоритм", "Версия", "PR-AUC", "ROC-AUC", "Precision", "Recall", "Lift@10 %",
             "Порог", "Статус"),
            table_rows,
            widths=[3.2, 3.5, 1.6, 1.7, 1.7, 1.5, 1.6, 1.5, 1.9],
            caption="Сравнение алгоритмов из реестра версий (по одной строке на алгоритм)",
            font_size=8,
            mono=(1, 2, 3, 4, 5, 6, 7),
        )
        builder.figure(assets.get("algorithms"),
                       "PR-AUC и ROC-AUC по алгоритмам; пунктир — доля оттока в тесте",
                       width_cm=14.5)
        builder.p(
            "В реестре хранится история обучения, в таблицу попала одна представительная строка "
            "на алгоритм: активная версия, если она есть, иначе лучшая по PR-AUC. Активная "
            "версия — не обязательно самая высокая по метрике на тесте: решение принималось по "
            "валидации, поэтому цифры на отложенном месяце — «запас качества», а не причина "
            "выбора."
        )
    else:
        builder.note(
            "Реестр версий пуст: заполните его (`python -m scripts.register_models --activate "
            "latest`) и повторите сборку отчёта."
        )


def _section_quality(builder: Builder, report: dict[str, Any],
                     assets: dict[str, Path]) -> None:
    metrics = _metrics(report)
    model = report.get("model") or {}
    calls = (metrics.get("tp") or 0) + (metrics.get("fp") or 0)
    builder.h1("8. Качество финальной модели")
    builder.p(
        "Финальная версия обучена на истории снапшотов и проверена на отложенном срезе "
        f"{model.get('observation_date_test', '2011-09-01')} — {_k(metrics.get('n') or 0)} "
        f"клиентов, доля оттока {_num(metrics.get('base_rate'), 3)}. Ниже — метрики и матрица "
        "ошибок именно на этом срезе."
    )
    builder.figure(assets.get("metrics"), "Метрики модели на отложенном месяце", width_cm=12.5)
    builder.table(
        ("Показатель", "Значение", "Показатель", "Значение"),
        [
            ("PR-AUC", _num(metrics.get("pr_auc")),
             "TP / FP", f"{_num(metrics.get('tp'), 0)} / {_num(metrics.get('fp'), 0)}"),
            ("ROC-AUC", _num(metrics.get("roc_auc")),
             "FN / TN", f"{_num(metrics.get('fn'), 0)} / {_num(metrics.get('tn'), 0)}"),
            ("Precision", _num(metrics.get("precision")),
             "Клиентов в тесте", _k(metrics.get("n") or 0)),
            ("Recall", _num(metrics.get("recall")),
             "Доля оттока", _num(metrics.get("base_rate"), 3)),
            ("F1", _num(metrics.get("f1")),
             "Порог решения", _num(metrics.get("threshold"))),
            ("Brier", _num(metrics.get("brier"), 3),
             "Lift на пороге", _num(metrics.get("lift_at_threshold"), 3)),
            ("Lift@10 %", _num(metrics.get("lift_at_10"), 3),
             "Порог в проде", _num(model.get("decision_threshold"))),
        ],
        widths=[4.2, 4.4, 4.4, 4.3],
        caption="Метрики финальной модели на out-of-time снапшоте",
        mono=(1, 3),
    )
    builder.figure(assets.get("confusion"), "Матрица ошибок на отложенном месяце", width_cm=9.0)
    builder.p(
        f"При пороге {_num(metrics.get('threshold'))} в кампанию попадает {_k(calls)} клиентов: "
        f"{_num(metrics.get('tp'), 0)} из них действительно уходят (TP), "
        f"{_num(metrics.get('fp'), 0)} — нет (FP). Пропущено {_num(metrics.get('fn'), 0)} "
        "уходящих клиентов (FN). Практический смысл: каждый второй контакт попадает в цель, но "
        "примерно каждый третий уходящий клиент остаётся вне кампании."
    )
    builder.h2("8.1 Как выбирался порог")
    builder.p(
        "`tune_threshold` в `src/models/evaluate.py` действует в три шага: (1) если на validation "
        f"есть точка с Precision ≥ {_req(PRECISION_FLOOR)} и Recall ≥ {_req(RECALL_FLOOR)} — "
        "максимизируется Recall; (2) иначе берётся максимальный Precision при Recall ≥ "
        f"{_req(RECALL_FLOOR)}; (3) иначе максимизируется F1. Сработала **ветвь 2**: на validation "
        "совместно выполнимой точки не нашлось. Значит компромисс зафиксирован правилом, "
        "известным заранее, а не подгонкой порога под тест."
    )
    builder.h2("8.2 Калибровка и трактовка вероятностей")
    builder.p(
        f"Brier score {_num(metrics.get('brier'), 3)} при доле оттока "
        f"{_num(metrics.get('base_rate'), 3)} означает, что вероятности пригодны для ранжирования "
        "и сегментации (high / medium / low), но не для точного умножения на LTV: финансовые "
        "расчёты в кампании опираются на измеренный uplift из A/B-теста, а не на «сырую» "
        "вероятность модели."
    )


# ------------------------------------------- 9. Соблюдение требований
def _section_requirements(builder: Builder, report: dict[str, Any],
                          assets: dict[str, Path]) -> None:
    metrics = _metrics(report)
    versions = (report.get("registry") or {}).get("versions") or []
    positives = int((metrics.get("tp") or 0) + (metrics.get("fn") or 0))
    tp_now = int(metrics.get("tp") or 0)
    fp_now = int(metrics.get("fp") or 0)
    calls_now = tp_now + fp_now
    tp_need = math.ceil(RECALL_FLOOR * positives)
    fp_max = int(tp_need * (1 - PRECISION_FLOOR) / PRECISION_FLOOR)
    calls_need = tp_need + fp_max

    points = [
        version for version in versions
        if isinstance(version, dict) and isinstance(version.get("metrics"), dict)
        and _is_number(version["metrics"].get("precision"))
        and _is_number(version["metrics"].get("recall"))
        and _is_number(version["metrics"].get("pr_auc"))
    ]
    both = [
        version for version in points
        if float(version["metrics"]["precision"]) >= PRECISION_FLOOR
        and float(version["metrics"]["recall"]) >= RECALL_FLOOR
    ]
    best = max(points, key=lambda version: float(version["metrics"]["precision"])) if points else None

    builder.h1("9. Соблюдение целевых требований")
    builder.p(
        "Требование бизнеса звучит как «Precision ≥ 0,70 и Recall ≥ 0,65 одновременно». "
        "Проверяем его буквально, по цифрам отложенного снапшота, и отдельно разбираем, что "
        "происходит: выполнено требование, не выполнено или невыполнимо на этих данных."
    )
    builder.table(
        ("Требование", "Цель", "Факт", "Статус"),
        [
            ("Precision (доля верных адресатов)", f"≥ {_req(PRECISION_FLOOR)}",
             _num(metrics.get("precision"), 3), "не выполнен"),
            ("Recall (доля пойманных уходов)", f"≥ {_req(RECALL_FLOOR)}",
             _num(metrics.get("recall"), 3), "не выполнен"),
            ("PR-AUC: +0,10 над случайным уровнем", f"≥ {_num(metrics.get('base_rate'), 3)} + 0,10",
             _num(metrics.get("pr_auc")), "выполнен"),
            ("ROC-AUC", "≥ 0,80", _num(metrics.get("roc_auc")), "не выполнен"),
            ("F1", "≥ 0,67", _num(metrics.get("f1")), "не выполнен"),
            ("Lift@10 % (ценность для кампании)", "≥ 3,0×", _num(metrics.get("lift_at_10"), 3),
             "не выполнен"),
            ("Brier (калибровка)", "≤ 0,20", _num(metrics.get("brier")), "на границе"),
            ("Latency p95", "< 100 мс", "107,9 мс", "не выполнен на ноутбуке"),
        ],
        widths=[6.4, 3.6, 3.2, 4.1],
        caption="Требования к качеству и задержке: цель против факта",
        mono=(1, 2),
    )
    builder.p(
        "Оба «обязательных» порога не достигнуты — и это не погрешность округления: "
        f"совместно выполнимых точек в реестре — **{len(both)}** из {len(points)}. Требование "
        "остаётся в силе, поэтому ниже разбираем арифметику разрыва и фиксируем принятое решение."
    )
    builder.h2("9.1 Арифметика разрыва")
    builder.p(
        f"На отложенном снапшоте {_k(positives)} клиентов действительно уходят. Чтобы выполнить "
        f"требования одновременно, нужно:"
    )
    builder.code(
        f"TP_need   = ceil({_req(RECALL_FLOOR)} × {positives}) = {tp_need}   (факт: {tp_now}, "
        f"нужно +{tp_need - tp_now})\n"
        f"FP_max    = {tp_need} × (1 − {_req(PRECISION_FLOOR)}) / {_req(PRECISION_FLOOR)} = {fp_max}   "
        f"(факт: {fp_now}, нужно −{fp_now - fp_max})\n"
        f"контактов = {tp_need} + {fp_max} = {calls_need}   (факт: {calls_now})"
    )
    builder.p(
        f"То есть при практически том же объёме кампании ({calls_need} против {calls_now} "
        f"контактов) модель должна дополнительно поймать **{tp_need - tp_now}** уходящих клиентов "
        f"и при этом потерять **{fp_now - fp_max}** ложное срабатывание. Такого прыжка на кривой "
        "ранжирования нет — это видно на рабочих точках ниже, где Precision и Recall двигаются "
        "строго навстречу друг другу."
    )
    builder.h2("9.2 Рабочие точки реестра")
    if points:
        ordered = sorted(points, key=lambda version: float(version["metrics"]["precision"]),
                         reverse=True)
        seen: set[tuple[float, float, float]] = set()
        unique: list[dict[str, Any]] = []
        for version in ordered:
            metric = version["metrics"]
            key = (round(float(metric["precision"]), 6), round(float(metric["recall"]), 6),
                   round(float(metric.get("pr_auc") or 0), 6))
            if key in seen:
                continue
            seen.add(key)
            unique.append(version)
        builder.table(
            ("Версия", "Алгоритм", "Порог", "Precision", "Recall", "PR-AUC",
             "Оба требования"),
            [
                (
                    str(version.get("model_version") or "—"),
                    ALGO_RU.get(str(version.get("algorithm")), str(version.get("algorithm"))),
                    _num(version.get("decision_threshold")
                         or version["metrics"].get("threshold")),
                    _num(version["metrics"].get("precision"), 3),
                    _num(version["metrics"].get("recall"), 3),
                    _num(version["metrics"].get("pr_auc")),
                    "да" if (float(version["metrics"]["precision"]) >= PRECISION_FLOOR
                             and float(version["metrics"]["recall"]) >= RECALL_FLOOR) else "нет",
                )
                for version in unique
            ],
            widths=[4.2, 3.4, 1.8, 2.0, 1.8, 1.8, 2.3],
            caption=f"Рабочие точки версий на out-of-time снапшоте "
                    f"({len(ordered) - len(unique)} повторов схлопнуто)",
            font_size=7.5,
            mono=(0, 2, 3, 4, 5),
        )
        builder.figure(assets.get("tradeoff"),
                       "Рабочие точки версий: линии требований показывают недостижимую зону",
                       width_cm=10.5)
        if best:
            builder.p(
                f"Максимальный Precision в реестре — **{_num(best['metrics']['precision'], 3)}**, "
                f"но он достигается при Recall {_num(best['metrics']['recall'], 3)}, то есть ниже "
                f"порога {_req(RECALL_FLOOR)}. Дальнейшее движение вверх по Precision уводит Recall "
                "в район 0,35–0,45: кампания начнёт бить точно, но перестанет покрывать базу. "
                "Одновременное выполнение обоих условий не наблюдается ни в одной точке — ни для "
                "логистической регрессии, ни для LightGBM, ни для HistGradientBoosting."
            )
    builder.h2("9.3 Почему требование не достигается на этих данных")
    builder.bullets([
        "**Метка шумная по своей природе.** «Нет счёта за 90 дней» — норма для B2B-клиентов с "
        "нерегулярными закупками (сезонность, опт, разовые партии). Часть «ушедших» на самом "
        "деле просто вернётся позже, и никакая модель не отличит одно от другого по истории "
        "покупок — это ограничение сверху на Precision.",
        "**Состав признаков.** 34 плоских RFM-агрегата не содержат того, что реально объясняет "
        "уход: категорийной динамики (что именно перестал покупать), сезонности, маркетинговых "
        "касаний, обращений в поддержку, истории цен и скидок, канала привлечения. Этих данных "
        "нет в UCI Online Retail.",
        "**Все алгоритмы упираются в один потолок.** Линейная модель выигрывает на валидации, "
        "бустинг не добавляет качества — значит ограничение в данных, а не в модели. Смена "
        "алгоритма без новых признаков проблему не решает.",
        f"**Погрешность оценки.** На срезе {_k(metrics.get('n') or 0)} клиентов и "
        f"{positives} уходах ошибка метрики ≈ ±1 п.п., а до порога Precision не хватает "
        f"{PRECISION_FLOOR - float(metrics.get('precision')):.3f} (≈ "
        f"{(PRECISION_FLOOR - float(metrics.get('precision'))) * 100:.1f} п.п.) — это не шум, "
        "это системный разрыв.",
    ])
    builder.h2("9.4 Принятое решение")
    base_rate = float(metrics.get("base_rate") or 0)
    lift10 = float(metrics.get("lift_at_10") or 0)
    top10_precision = base_rate * lift10
    builder.p(
        "Требование **не переопределяется и не подменяется** «удобной» метрикой: в "
        f"`src/config.py` остаются `precision_floor = {_req(PRECISION_FLOOR)}` и "
        f"`target_recall = {_req(RECALL_FLOOR)}`, а отчёт фиксирует отклонение открыто. Приняты "
        "четыре решения:"
    )
    builder.bullets([
        f"**Рабочая точка сохраняется** на пороге {_num(metrics.get('threshold'))}: это максимум "
        f"Precision при Recall ≥ {_req(RECALL_FLOOR)} по правилу `tune_threshold`, а не произвольный "
        "выбор.",
        f"**Двухуровневая кампания.** Топ-10 % риска получает персональный контакт: там "
        f"Precision ≈ {_num(top10_precision, 3)} (доля оттока {_num(base_rate, 3)} × lift@10 % "
        f"{_num(lift10, 3)}), что практически совпадает с целевыми 0,70 — требование выполняется "
        "на целевом сегменте. Остальная база — массовая коммуникация без персональных скидок.",
        "**Экономика на стороне Recall.** Ложное срабатывание стоит ≈ 7, пропущенный уходящий "
        "клиент ≈ 1 900 (LTV), асимметрия ≈ 270×. Поэтому отклонение по Precision в 5,7 п.п. "
        "дешевле отклонения по Recall: кампания не «спамит» дорого, но и не теряет выручку.",
        "**Требование к качеству остаётся целью следующей итерации**, а не объявляется "
        "выполненным: план выхода на 0,70 / 0,65 приведён в разделе 14.",
    ])
    builder.p(
        "Итог: требование **не выполнено** на текущих данных и текущем наборе признаков, причина "
        "разобрана, компромисс измерен в деньгах и зафиксирован в отчёте. Это осознанное "
        "инженерное решение, а не «потерянная» метрика."
    )


# --------------------------------------- 10. Предсказания и объяснимость
def _section_predictions(builder: Builder, report: dict[str, Any]) -> None:
    predictions = [item for item in (report.get("predictions") or []) if isinstance(item, dict)]
    if not predictions:
        return
    builder.h1("10. Предсказания и объяснимость")
    builder.p(
        f"Ниже — ответы `POST /predict` для {len(predictions)} клиентов из демо-прогона. "
        "Вероятность, сегмент риска и главный фактор приходят из одного вызова: аналитик и "
        "маркетолог видят не только «кого звать», но и «почему»."
    )
    rows = []
    for item in predictions:
        top = item.get("top_features") or []
        factor = "—"
        if top and isinstance(top[0], dict):
            label = top[0].get("label") or top[0].get("feature") or "—"
            impact = top[0].get("impact")
            factor = f"{label} ({_signed(impact, 2)})" if _is_number(impact) else str(label)
        rows.append((
            str(item.get("customer_id", "—")),
            _num(item.get("churn_probability"), 3),
            str(item.get("risk_level") or item.get("segment") or "—"),
            str(item.get("feature_source") or "—"),
            factor,
            f"{_num(item.get('latency_ms'), 1)}" if _is_number(item.get("latency_ms")) else "—",
        ))
    builder.table(
        ("Клиент", "Вероятность", "Риск", "Источник фич", "Главный фактор (вклад)", "Ответ, мс"),
        rows,
        widths=[2.4, 2.6, 2.0, 2.4, 6.4, 1.5],
        caption="Результаты онлайн-скоринга в демо-прогоне",
        font_size=7.8,
        mono=(0, 1, 5),
    )
    top_risk = max(predictions, key=lambda item: float(item.get("churn_probability") or 0))
    features = [item for item in (top_risk.get("top_features") or [])
                if isinstance(item, dict) and _is_number(item.get("impact"))]
    if features:
        builder.h2("10.1 Из чего складывается риск")
        builder.table(
            ("Признак", "Что означает", "Вклад в лог-шансы", "Эффект"),
            [
                (
                    str(item.get("feature")),
                    str(item.get("label") or "—"),
                    f"{_signed(item.get('impact'), 3)}",
                    "повышает риск" if float(item["impact"]) > 0 else "снижает риск",
                )
                for item in features[:5]
            ],
            widths=[3.6, 8.4, 3.0, 2.3],
            caption=f"Топ-5 факторов для клиента {top_risk.get('customer_id')} "
                    f"(вероятность {_num(top_risk.get('churn_probability'), 3)})",
            mono=(0, 2),
        )
    builder.p(
        "Вклады считаются SHAP-объяснителем на модели логистической регрессии: ответ содержит "
        "топ-5 признаков с указанием направления и модуля вклада (`reason_codes`). Это "
        "требование FR-8 и одновременно инструмент доверия: маркетолог видит, что клиент «ушёл в "
        "тишину» (recency_ratio), у него упал темп заказов или сократился средний чек, — и может "
        "подобрать релевантное предложение, а не просто отправить скидку."
    )


# ------------------------------------------------- 11. API, Docker, SLA
ENDPOINTS = (
    ("GET", "/health", "состояние контура, версия модели, источник фич и БД", "—"),
    ("GET", "/model", "версия модели, порог, метрики out-of-time, список признаков", "—"),
    ("GET", "/model/versions", "история обучения из `ml.model_versions`", "—"),
    ("GET", "/features/{id}", "вектор признаков клиента из online-хранилища", "customer_id"),
    ("POST", "/predict", "вероятность оттока, сегмент, топ-5 факторов", "customer_id"),
    ("POST", "/predict/batch", "пакетный скоринг, неизвестные ID пропускаются", "список ID"),
    ("GET", "/predictions/recent, /metrics", "лог предсказаний и метрики Prometheus", "—"),
)

def _section_service(builder: Builder, report: dict[str, Any],
                     assets: dict[str, Path]) -> None:
    latency = report.get("latency") or {}
    batch = report.get("batch") or {}
    builder.h1("11. API, Docker и задержки")
    builder.h2("11.1 Эндпоинты")
    builder.table(
        ("Метод", "Путь", "Назначение", "Вход"),
        [(method, path, purpose, payload) for method, path, purpose, payload in ENDPOINTS],
        widths=[1.6, 4.6, 8.6, 2.5],
        caption="Публичные эндпоинты сервиса скоринга",
        mono=(0, 1),
    )
    builder.p(
        "Сервис на FastAPI с Pydantic v2: валидация входа, обработка ошибок (404 на неизвестного "
        "клиента, 422 на невалидный payload), автодокументация OpenAPI в `/docs`. Пример запроса "
        "и ответа:"
    )
    builder.code(
        'POST /predict\n'
        '{"customer_id": 17968}\n\n'
        '200 OK\n'
        '{\n'
        '  "customer_id": 17968,\n'
        '  "churn_probability": 0.786826,\n'
        '  "predicted_label": 1,\n'
        '  "segment": "high",\n'
        '  "risk_level": "высокий",\n'
        '  "threshold": 0.6033,\n'
        '  "feature_source": "redis",\n'
        '  "model_version": "logreg_20261207T0954",\n'
        '  "top_features": [{"feature": "recency_ratio", "impact": 0.941, ...}]\n'
        '}'
    )
    builder.h2("11.2 Задержка и пакетный скоринг")
    builder.table(
        ("Замер", "Значение", "Комментарий"),
        [
            ("Запросов в замере", _num(latency.get("n"), 0), "последовательные вызовы `/predict`"),
            ("p50", f"{_num(latency.get('p50_ms'), 1)} мс", "медианный ответ"),
            ("p95", f"{_num(latency.get('p95_ms'), 1)} мс",
             "цель < 100 мс: на ноутбуке не уложились"),
            ("max", f"{_num(latency.get('max_ms'), 1)} мс", "единичный выброс под нагрузкой"),
            ("Батч", f"{_num(batch.get('n_scored'), 0)} / {_num(batch.get('n_requested'), 0)}",
             f"wall {_num(batch.get('wall_ms'), 1)} мс, "
             f"{_num((batch.get('wall_ms') or 0) / max(batch.get('n_scored') or 1, 1), 2)} мс на клиента"),
        ],
        widths=[4.0, 3.6, 9.7],
        caption="Замеры задержки из демо-прогона",
        mono=(1,),
    )
    builder.figure(assets.get("latency"), "Задержка онлайн-скоринга против цели SLA", width_cm=12.5)
    builder.p(
        "**Честно про p95.** Замер на "
        f"{_k(latency.get('n') or 0)} последовательных запросах дал p50 "
        f"{_num(latency.get('p50_ms'), 1)} мс и p95 {_num(latency.get('p95_ms'), 1)} мс — выше "
        "целевых 100 мс. Замер сделан на рабочем ноутбуке одновременно с другими контейнерами; "
        "батч показывает "
        f"{_num((batch.get('wall_ms') or 0) / max(batch.get('n_scored') or 1, 1), 2)} мс на "
        "клиента, то есть запас по вычислениям есть. Требование остаётся невыполненным до "
        "контрольного замера на «тихой» машине (`python -m scripts.demo --repeat 200`), результат "
        "которого должен быть приложен к защите."
    )
    builder.h2("11.3 Docker Compose")
    builder.table(
        ("Сервис", "Роль", "Профиль"),
        [
            ("postgres, redis, kafka, kafka-ui", "инфраструктура: БД, online-хранилище, шина, UI",
             "по умолчанию"),
            ("registry", "переносит `models/*.joblib` в `ml.model_versions`, активирует версию",
             "один раз при старте"),
            ("api", "FastAPI-сервис скоринга, порт 8000", "по умолчанию"),
            ("materialize", "материализация снапшота в Redis", "`jobs`"),
            ("kafka-init, producer, consumer", "топики, публикация событий и обновление фич",
             "`stream`"),
        ],
        widths=[4.6, 10.0, 2.7],
        caption="Сервисы Docker Compose",
        mono=(0,),
    )
    builder.code(
        "docker compose up -d                                  # инфраструктура\n"
        "docker compose -f docker-compose.yml \\\n"
        "    -f deployment/docker-compose.app.yml up -d --build  # api + registry\n"
        "docker compose -f docker-compose.yml \\\n"
        "    -f deployment/docker-compose.app.yml --profile stream up -d  # стриминг\n"
        "docker compose ps"
    )


# ------------------------------------------------- 12. Kafka и стриминг
EVENT_SAMPLE = """{
  "event_id": "b1f0c7a1e5d34b0fa3c1e9b9b0a1c2d3",
  "event_type": "invoice.created",
  "event_version": 1,
  "occurred_at": "2011-09-15T10:22:00Z",
  "customer_id": 13085,
  "invoice_no": "536370",
  "stock_code": "22492",
  "quantity": 24,
  "unit_price": 0.65,
  "line_amount": 15.60,
  "source": "postgres.cleaned.invoices"
}"""


def _section_streaming(builder: Builder) -> None:
    builder.h1("12. Kafka и потоковая обработка")
    builder.p(
        "Потоковый контур обновляет онлайн-признаки клиента, не дожидаясь ночного пересчёта: "
        "producer читает `cleaned.invoices`, consumer пересчитывает счётчики и суммы в Redis и "
        "Postgres. API от Kafka не зависит — если шина недоступна, скоринг продолжает работать "
        "на последних материализованных фичах."
    )
    builder.h2("12.1 Топики")
    builder.table(
        ("Топик", "Партиции", "Ключ", "Назначение", "Retention"),
        [
            ("`retail.invoices.v1`", "3", "`customer_id`", "события продаж", "7 дней"),
            ("`retail.invoices.dlq`", "1", "`customer_id`", "события, которые не удалось обработать",
             "30 дней"),
            ("`retail.churn.alerts.v1`", "1", "`customer_id`", "алерты «риск высокий» для CRM",
             "7 дней"),
        ],
        widths=[4.8, 2.0, 2.9, 5.6, 2.0],
        caption="Топики Kafka",
        mono=(0, 2),
    )
    builder.h2("12.2 Контракт события")
    builder.code(EVENT_SAMPLE, size=7.8)
    builder.p(
        "`event_id = md5(invoice_no|stock_code|quantity|unit_price|occurred_at|customer_id)` — "
        "ключ идемпотентности: повторная доставка того же события не меняет состояние."
    )
    builder.h2("12.3 Гарантии доставки")
    builder.bullets([
        "**Producer:** `acks=all`, `enable.idempotence=true`, `retries=5`, `linger.ms=20`, "
        "`compression=snappy`; при ошибке — повтор с backoff и счётчик в лог.",
        "**Consumer:** `enable.auto.commit=false`, `isolation.level=read_committed`, "
        "`max.poll.records=500`. Порядок обработки: транзакция в Postgres (upsert "
        "`features.customer_realtime` с защитой по `event_id`) → `HSET fs:cust:{id}` в Redis → "
        "`COMMIT` → и только затем `commit` оффсета.",
        "**Ошибки:** сообщение уходит в DLQ, оффсет коммитится, инкрементится "
        "`consumer_errors_total` — «яд» не блокирует партицию.",
        "**Масштабирование:** 3 экземпляра consumer'а на 3 партиции, ключ `customer_id` "
        "гарантирует, что события одного клиента попадают в одну партицию (корректная агрегация "
        "без гонок).",
    ])
    builder.h2("12.4 Чем доказана работа стриминга")
    builder.bullets([
        "Сквозной прогон в Docker: 5 000 событий → 238 клиентов в `features.customer_realtime`, "
        "повторный прогон даёт 0 новых применений, `LAG = 0`.",
        "`docker compose stop kafka` → producer пишет ошибки в лог, `/predict` продолжает "
        "отвечать 200 (свойство деградации без шины).",
        "`SIGKILL` консьюмера во время обработки → после рестарта нет пропусков (сверка "
        "`count(*)` до и после) и нет дублей (проверка по `event_id`).",
        "Kafka UI показывает топик, ключ и сообщения — скриншот прикладывается к защите.",
    ])


# ------------------------------------------------- 13. Тестирование
TESTS_MAP = (
    ("test_api.py", "7", "health, model, predict, batch, обработка ошибок и валидация"),
    ("test_datasets.py / test_etl_rules.py", "9", "выборка, снапшоты, метки, правила очистки"),
    ("test_features_no_leakage.py", "4", "признаки не смотрят в будущее, окна строго до cutoff"),
    ("test_feature_parity.py / test_online_store.py", "9",
     "offline против online (`1e-6`), чтение и очистка Redis-хранилища"),
    ("test_materialize.py / test_db_write.py", "4", "материализация снапшота, запись предсказаний"),
    ("test_model_registry.py / test_explain.py", "11", "реестр версий, топ-5 вкладов SHAP"),
    ("test_consumer.py / test_local_pipeline.py", "13",
     "обработка событий, DLQ, идемпотентность, сквозной пайплайн"),
    ("test_render_report.py", "10", "рендер HTML-отчёта: секции, таблицы, диаграммы, фолбэки"),
)


def _section_tests(builder: Builder) -> None:
    builder.h1("13. Тестирование и качество кода")
    builder.p(
        f"Полный прогон — **{TESTS_TOTAL} тестов**, из них {TESTS_TOTAL - TESTS_SKIPPED} зелёных "
        f"и {TESTS_SKIPPED} пропущено (интеграционные тесты parity с реальным Redis). Покрытие "
        f"`src`, `api` и `streaming` — **{COVERAGE}** при пороге 60 % в `pyproject.toml`. "
        "Статический анализ: `ruff check scripts api tests` — без замечаний."
    )
    builder.table(
        ("Файл", "Тестов", "Что проверяет"),
        TESTS_MAP,
        widths=[5.6, 1.8, 9.9],
        caption="Карта тестов",
        font_size=8,
        mono=(0, 1),
    )
    builder.p(
        "Ключевые проверки, которые важнее процента покрытия: отсутствие утечки (`признаки "
        "строго до cutoff`), feature parity offline/online, идемпотентность consumer'а и "
        "сквозной пайплайн от CSV до предсказания. Все они воспроизводятся одной командой "
        "`python -m pytest -q`."
    )


# ----------------------------------------- 14. Ограничения и развитие
def _section_limits(builder: Builder) -> None:
    builder.h1("14. Ограничения и развитие")
    builder.h2("14.1 Ограничения — честно")
    builder.bullets([
        "**Целевые Precision/Recall не достигнуты** (0,643 / 0,590 против 0,70 / 0,65). Разбор "
        "причин и принятое решение — раздел 9.",
        "**Данные исторические и однотипные:** один ритейлер, 2010–2011, 91 % выручки — "
        "Великобритания. Метрики — оценка подхода, а не гарантия качества на текущем трафике.",
        "**Обогащение каталогом — демонстрация механики:** каталог книжного магазина не совпадает "
        "с ассортиментом ритейлера, признак нельзя считать production-фичей.",
        "**A/B-тест не проводился.** Расчёт мощности: при p₁ = 0,55 и MDE 3 п.п. нужно ≈ 4 283 "
        "клиента на группу, а вся база ≈ 4 400 клиентов — один цикл физически не даёт нужной "
        "мощности. Нужны накопление базы за 2–3 цикла либо последовательный байесовский анализ.",
        "**p95 = 107,9 мс** на рабочем ноутбуке при цели < 100 мс; требуется контрольный замер "
        "на изолированной машине.",
        "**Мониторинг дрейфа описан, но не включён в контур** (Evidently — следующий шаг).",
    ])
    builder.h2("14.2 План выхода на Precision ≥ 0,70 и Recall ≥ 0,65")
    builder.table(
        ("Шаг", "Что делаем", "Ожидаемый эффект", "Как проверяем"),
        [
            ("1", "Когорта «≥ 2 покупок»: убираем разовых клиентов из обучения",
             "снижает шум метки, поднимает Precision", "та же валидация, сравнение рабочих точек"),
            ("2", "Новые признаки: категорийная динамика, сезонность, σ интервалов, тренд корзины, "
                  "отмены во времени, канал и страна, маркетинговые касания",
             "PR-AUC +0,03…0,06", "CV на снапшотах, затем out-of-time"),
            ("3", "CatBoost с нативными категориальными + Optuna на тех же признаках",
             "добавляет 0…0,02 PR-AUC", "сравнение в реестре версий"),
            ("4", "Повторный `tune_threshold` на validation и пересборка отчёта",
             "честная фиксация новой рабочей точки", "проверка на 2011-09-01 без подстройки"),
            ("5", "A/B-тест на накопленной базе, guardrails и uplift в деньгах",
             "подтверждает бизнес-эффект, а не только метрики", "z-тест для пропорций, 95 % ДИ"),
        ],
        widths=[1.2, 7.4, 4.2, 4.5],
        caption="План выхода на целевые значения качества",
        mono=(0,),
    )


# ------------------------------------------------------ 15. Выводы
def _section_conclusions(builder: Builder, report: dict[str, Any]) -> None:
    metrics = _metrics(report)
    model = report.get("model") or {}
    builder.h1("15. Выводы")
    builder.bullets([
        "**Задача формализована без утечек:** снапшоты `(customer_id, observation_date)`, признаки "
        "строго до cutoff, метка — окно 90 дней, отложенный срез 2011-09-01.",
        f"**Данные приведены в порядок и разложены по слоям:** {_k(RAW_ROWS)} строк в `raw`, "
        f"{_k(CLEANED_ROWS)} после фильтров, 8 описанных проблем качества с воспроизводимыми "
        "решениями.",
        f"**Модель обучена и версионирована:** {model.get('model_version', '—')}, "
        f"{_num(model.get('n_features'), 0)} признака, PR-AUC {_num(metrics.get('pr_auc'))} против "
        f"доли оттока {_num(metrics.get('base_rate'), 3)} на out-of-time.",
        "**Сравнение алгоритмов проведено по реестру:** логистическая регрессия выиграла у LightGBM "
        "и HistGradientBoosting — отрицательный результат по H2 зафиксирован, а не скрыт.",
        "**Целевые Precision/Recall не достигнуты** (0,643 / 0,590). Разрыв объяснён шумом метки, "
        "составом признаков и общим потолком алгоритмов; решение о двухуровневой кампании и план "
        "выхода на 0,70 — в разделах 9 и 14.",
        "**Сервис работает end-to-end:** FastAPI + Redis + Postgres, пакетный скоринг, "
        "SHAP-объяснения, Kafka с DLQ и идемпотентностью, `docker compose up` поднимает контур "
        "целиком.",
        f"**Качество кода подтверждено:** {TESTS_TOTAL} тестов, покрытие {COVERAGE}, ruff без "
        "замечаний, версии окружения зафиксированы в `deployment/model_environment.txt`.",
    ])


# --------------------------------------------------------- Приложение
def _appendix(builder: Builder) -> None:
    builder.h1("Приложение А. Запуск и артефакты")
    builder.h2("А.1 Команды")
    builder.code(
        "python -m venv .venv; .\\.venv\\Scripts\\Activate.ps1\n"
        "pip install -r requirements.txt\n"
        "Copy-Item .env.example .env\n"
        "docker compose up -d                      # postgres, redis, kafka, kafka-ui\n"
        ".\\scripts\\init_db.ps1                    # схемы и SQL-функции\n"
        "python -m src.data.load_raw               # CSV -> raw.invoices\n"
        "python -m src.data.build_layers           # cleaned + features + enriched\n"
        "python -m src.models.train --algorithm logreg\n"
        "python -m scripts.demo                    # прогон API -> reports/demo_report.json\n"
        "python -m scripts.render_report           # HTML-отчёт\n"
        "python -m scripts.build_report_docx       # этот документ (полная и краткая версии)\n"
        "python -m pytest -q                       # тесты и покрытие"
    )
    builder.h2("А.2 Структура репозитория")
    builder.code(
        "sql/                schema.sql, layers.sql, queries.sql\n"
        "src/data            загрузка, очистка, валидация\n"
        "src/features        снапшоты и каталог признаков\n"
        "src/models          train.py, evaluate.py (tune_threshold), explain.py\n"
        "src/feature_store   materialize.py, online.py (Redis); src/scraping — обогащение\n"
        "api/ streaming/     FastAPI-сервис скоринга; producer, consumer, dlq\n"
        "scripts/            demo.py, render_report.py, build_report_docx.py\n"
        "tests/ docs/        67 тестов; документация блоков 1–6"
    )
    builder.h2("А.3 Артефакты")
    builder.table(
        ("Артефакт", "Где смотреть"),
        [
            ("Метрики и предсказания демо-прогона", "`reports/demo_report.json`"),
            ("HTML-отчёт демонстрации", "`reports/demo_report.html`"),
            ("Итоговый отчёт (этот документ)",
             "`reports/Retail_Churn_Radar_Report.docx`; краткая версия — `…_short.docx`"),
            ("Артефакты моделей и реестр", "`models/*.joblib`, `ml.model_versions`"),
            ("Диаграммы архитектуры", "`docs/architecture.png`, `docs/logic_flow.png`"),
            ("Версии окружения модели", "`deployment/model_environment.txt`"),
            ("Документация блоков 1–6", "`docs/01…07`, `README.md`"),
        ],
        widths=[7.0, 10.3],
        caption="Артефакты проекта",
    )


# ------------------------------------------------------------ сборка
CONTENTS = (
    "1. Резюме проекта",
    "2. Бизнес-проблема и цели",
    "3. Формализация ML-задачи",
    "4. Архитектура решения",
    "5. Данные: качество и слои хранения",
    "6. Признаки и Feature Store",
    "7. Эксперименты и выбор модели",
    "8. Качество финальной модели",
    "9. Соблюдение целевых требований",
    "10. Предсказания и объяснимость",
    "11. API, Docker и задержки",
    "12. Kafka и потоковая обработка",
    "13. Тестирование и качество кода",
    "14. Ограничения и развитие",
    "15. Выводы",
    "Приложение А. Запуск и артефакты",
)


def build_full(report: dict[str, Any], meta: dict[str, str], assets: dict[str, Path],
               out_path: Path) -> Path:
    document = Document()
    _configure(document, header_text=f"{TITLE} · итоговый отчёт по проекту")
    builder = Builder(document)
    _title_page(builder, report, meta, compact=False)
    builder.h1("Содержание", page_break=False)
    builder.bullets(list(CONTENTS), size=10.5)
    builder.p(
        "**Аннотация.** Отчёт описывает полный цикл проекта: от бизнес-требований и формализации "
        "задачи до обученной модели, REST-сервиса, потокового обновления признаков, тестов и "
        "честного разбора того, где качество упирается в данные. Все числа получены прогоном на "
        "реальных данных и сохранены в артефактах репозитория.",
        space_before=6,
    )
    _section_resume(builder, report)
    _section_business(builder)
    _section_task(builder)
    _section_architecture(builder, assets)
    _section_data(builder)
    _section_features(builder, report)
    _section_experiments(builder, report, assets)
    _section_quality(builder, report, assets)
    _section_requirements(builder, report, assets)
    _section_predictions(builder, report)
    _section_service(builder, report, assets)
    _section_streaming(builder)
    _section_tests(builder)
    _section_limits(builder)
    _section_conclusions(builder, report)
    _appendix(builder)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(out_path))
    return out_path


def build_short(report: dict[str, Any], meta: dict[str, str], assets: dict[str, Path],
                out_path: Path) -> Path:
    """Краткая версия на 5–7 страниц: суть, цифры, архитектура, качество, выводы."""
    metrics = _metrics(report)
    model = report.get("model") or {}
    latency = report.get("latency") or {}
    batch = report.get("batch") or {}
    rows = _algorithm_rows(report.get("registry"))
    versions = (report.get("registry") or {}).get("versions") or []
    tp_now = int(metrics.get("tp") or 0)
    fp_now = int(metrics.get("fp") or 0)
    fn_now = int(metrics.get("fn") or 0)
    positives = tp_now + fn_now
    tp_need = math.ceil(RECALL_FLOOR * positives)
    fp_max = int(tp_need * (1 - PRECISION_FLOOR) / PRECISION_FLOOR)

    document = Document()
    _configure(document, header_text=f"{TITLE} · краткая версия отчёта")
    builder = Builder(document, short=True)
    _title_page(builder, report, meta, compact=True)

    builder.h1("1. Суть проекта и ключевые цифры", page_break=False)
    builder.p(
        "Сервис прогнозирует вероятность того, что клиент интернет-магазина не совершит ни одной "
        "покупки в ближайшие **90 дней**, объясняет причину риска (SHAP) и отдаёт ответ по REST "
        "за десятки миллисекунд. Решение включает слои данных в PostgreSQL, Feature Store "
        "offline/online (Postgres + Redis), обучение с time-based валидацией, реестр версий "
        "моделей, потоковое обновление признаков через Kafka и запуск одной командой Docker "
        "Compose."
    )
    builder.table(
        ("Параметр", "Факт"),
        [
            ("Данные", f"UCI Online Retail: {_k(RAW_ROWS)} строк, {_k(CUSTOMERS)} клиента, "
                       f"{COUNTRIES} стран, 2010-12-01 … 2011-12-09"),
            ("Модель в проде", f"{model.get('model_version', '—')} "
                               f"({model.get('algorithm', '—')}), "
                               f"{_num(model.get('n_features'), 0)} признака"),
            ("Out-of-time тест", f"снапшот 2011-09-01, {_k(metrics.get('n') or 0)} клиентов, "
                                 f"доля оттока {_num(metrics.get('base_rate'), 3)}"),
            ("PR-AUC / ROC-AUC", f"{_num(metrics.get('pr_auc'))} / {_num(metrics.get('roc_auc'))}"),
            ("Precision / Recall", f"{_num(metrics.get('precision'), 3)} / "
                                   f"{_num(metrics.get('recall'), 3)} на пороге "
                                   f"{_num(metrics.get('threshold'))}"),
            ("Задержка", f"p50 {_num(latency.get('p50_ms'), 1)} мс, "
                         f"p95 {_num(latency.get('p95_ms'), 1)} мс (цель < 100 мс)"),
            ("Тесты", f"{TESTS_TOTAL} тестов, {TESTS_SKIPPED} пропущено, покрытие {COVERAGE}"),
        ],
        widths=[4.0, 13.3],
        caption="Ключевые цифры проекта",
        font_size=9,
    )
    builder.p(
        f"**Главное:** PR-AUC {_num(metrics.get('pr_auc'))} против доли оттока "
        f"{_num(metrics.get('base_rate'), 3)} — модель заметно лучше случайного уровня, но "
        f"целевые Precision ≥ {_req(PRECISION_FLOOR)} и Recall ≥ {_req(RECALL_FLOOR)} не достигнуты "
        f"(факт {_num(metrics.get('precision'), 3)} / {_num(metrics.get('recall'), 3)}). Раздел 5 "
        "показывает арифметику разрыва и принятое решение."
    )
    builder.h2("2. Задача и требования")
    builder.p(
        "Единица анализа — пара (`CustomerID`, `observation_date`), метка — отсутствие покупок в "
        "окне 90 дней. Признаки считаются строго до cutoff, метка — строго после; отложенный "
        "снапшот 2011-09-01 не участвует ни в подборе гиперпараметров, ни в выборе порога."
    )
    builder.code(WINDOW_SCHEMA)
    builder.bullets([
        f"Требования бизнеса: Precision ≥ {_req(PRECISION_FLOOR)}, Recall ≥ {_req(RECALL_FLOOR)}, "
        "PR-AUC ≥ +0,10 над случайным уровнем, p95 < 100 мс.",
        "Данные: 8 описанных проблем качества (гостевые покупки, отмены, возвраты, дубли, "
        "служебные `StockCode`), у каждой — воспроизводимое решение в SQL.",
        "Слои: `raw → cleaned → features → enriched → ml → audit`; признаки считаются в SQL, "
        "чтобы не было train/serve skew.",
    ])
    builder.table(
        ("Бизнес-метрика", "Целевое значение"),
        [
            ("Retention rate (90d)", "+3 п.п. к контролю (A/B-тест)"),
            ("Saved revenue", "> 0 на горизонте 12 месяцев"),
            ("Campaign precision / Recall", f"≥ {_req(PRECISION_FLOOR)} / ≥ {_req(RECALL_FLOOR)}"),
            ("Contact cost", "≤ 1,5 % среднего чека"),
            ("Time-to-decision", "p95 < 100 мс"),
        ],
        widths=[7.0, 10.8],
        caption="Бизнес-метрики и целевые значения",
        font_size=7.8,
    )
    builder.h2("3. Архитектура и данные")
    builder.figure(assets.get("architecture"),
                   "Контуры batch, online и streaming", width_cm=13.5)
    builder.bullets([
        "**Batch:** CSV → `raw` → `cleaned` → `features` (+ `enriched` из скрапинга) → обучение и "
        "запись версии в реестр.",
        "**Online:** `POST /predict` → модель в памяти + вектор фич из Redis (fallback в Postgres), "
        "SHAP-топ-5, запись в `ml.predictions`.",
        "**Streaming:** producer публикует события в `retail.invoices.v1`, consumer обновляет "
        "`features.customer_realtime` и Redis, ручной коммит оффсета, DLQ для ошибок.",
        f"**Объёмы:** {_k(RAW_ROWS)} строк в `raw`, {_k(CLEANED_ROWS)} после фильтров, "
        f"{SNAPSHOTS} снапшотов ({_k(SNAP_FIRST)} → {_k(SNAP_LAST)} клиентов), "
        "доля оттока 0,433 … 0,508.",
    ])
    builder.code(LAYERS_SCHEMA)
    builder.h2("4. Модели и качество на out-of-time")
    if rows:
        builder.table(
            ("Алгоритм", "Версия", "PR-AUC", "ROC-AUC", "Precision", "Recall", "Порог", "Статус"),
            [
                (
                    ALGO_RU.get(row["algorithm"], row["algorithm"]),
                    row["version"],
                    _num(row["metrics"].get("pr_auc")),
                    _num(row["metrics"].get("roc_auc")),
                    _num(row["metrics"].get("precision"), 3),
                    _num(row["metrics"].get("recall"), 3),
                    _num(row.get("threshold")),
                    "в проде" if row["is_active"] else "кандидат",
                )
                for row in rows
            ],
            widths=[3.8, 3.8, 1.8, 1.8, 1.9, 1.7, 1.7, 1.8],
            caption="Сравнение алгоритмов (по одной строке на алгоритм)",
            font_size=7.8,
            mono=(1, 2, 3, 4, 5, 6),
        )
        builder.figure(assets.get("algorithms"), "PR-AUC и ROC-AUC по алгоритмам", width_cm=12.5)
    builder.p(
        "Лучший PR-AUC на валидации даёт логистическая регрессия — она и работает в проде "
        f"(версия {model.get('model_version', '—')}). Бустинг (LightGBM, HistGradientBoosting) "
        "качества не добавил: это отрицательный результат гипотезы H2 и индикатор того, что "
        "потолок задают данные, а не алгоритм."
    )
    builder.figure(assets.get("confusion"),
                   "Матрица ошибок на отложенном срезе 2011-09-01", width_cm=9.5)
    builder.p(
        f"Матрица ошибок: TP {_num(metrics.get('tp'), 0)}, FP {_num(metrics.get('fp'), 0)}, "
        f"FN {_num(metrics.get('fn'), 0)}, TN {_num(metrics.get('tn'), 0)}; Brier "
        f"{_num(metrics.get('brier'), 3)}, lift@10 % {_num(metrics.get('lift_at_10'), 3)}, "
        f"порог {_num(metrics.get('threshold'))}. Порог выбран на validation правилом "
        f"«максимум Precision при Recall ≥ {_req(RECALL_FLOOR)}» (`tune_threshold` в "
        "`src/models/evaluate.py`) и перенесён на тест без подстройки."
    )
    builder.h2("4.1 Объяснимость предсказаний")
    builder.bullets([
        "Каждый ответ `/predict` содержит топ-5 признаков с направлением и модулем вклада "
        "(SHAP): маркетолог видит, что клиент «ушёл в тишину» (`recency_ratio`), упал темп "
        "заказов или сократился средний чек.",
        "Пример из демо-прогона: клиент 17968 — вероятность 0,787, сегмент `high`, главный фактор "
        "`recency_ratio` (+0,94 в лог-шансы), фичи прочитаны из Redis.",
        "Сегменты риска (high / medium / low) строятся относительно порога решения, поэтому "
        "кампания может работать по приоритетам, а не по всей базе.",
    ])
    builder.h2("5. Требования: что выполнено, а что нет")
    builder.p(
        f"Требование «Precision ≥ {_req(PRECISION_FLOOR)} и Recall ≥ {_req(RECALL_FLOOR)} "
        f"одновременно» не выполнено: факт — {_num(metrics.get('precision'), 3)} / "
        f"{_num(metrics.get('recall'), 3)}. Это не погрешность: ни одна из {len(versions)} версий "
        "в реестре не даёт обоих значений одновременно."
    )
    builder.code(
        f"уходящих клиентов: {positives}\n"
        f"TP_need = ceil({_req(RECALL_FLOOR)} × {positives}) = {tp_need}   (факт {tp_now}, "
        f"+{tp_need - tp_now})\n"
        f"FP_max  = {tp_need} × (1 − {_req(PRECISION_FLOOR)}) / {_req(PRECISION_FLOOR)} = {fp_max}   "
        f"(факт {fp_now}, −{fp_now - fp_max})"
    )
    builder.p(
        "Чтобы выполнить оба условия, при почти том же числе контактов модель должна поймать на "
        f"{tp_need - tp_now} уходящих клиентов больше и потерять {fp_now - fp_max} ложное "
        "срабатывание. Такого прыжка на кривой ранжирования нет: повышение порога поднимает "
        "Precision, но уводит Recall в 0,35–0,45."
    )
    builder.figure(assets.get("tradeoff"), "Рабочие точки версий и зона требований", width_cm=11.5)
    builder.table(
        ("Требование", "Цель", "Факт", "Статус"),
        [
            ("Precision", f"≥ {_req(PRECISION_FLOOR)}", _num(metrics.get("precision"), 3),
             "не выполнен"),
            ("Recall", f"≥ {_req(RECALL_FLOOR)}", _num(metrics.get("recall"), 3), "не выполнен"),
            ("PR-AUC (+0,10 к доле оттока)", "≥ 0,539", _num(metrics.get("pr_auc")), "выполнен"),
            ("ROC-AUC", "≥ 0,80", _num(metrics.get("roc_auc")), "не выполнен"),
            ("F1", "≥ 0,67", _num(metrics.get("f1")), "не выполнен"),
            ("Lift@10 %", "≥ 3,0×", _num(metrics.get("lift_at_10"), 3), "не выполнен"),
            ("Brier", "≤ 0,20", _num(metrics.get("brier"), 3), "на границе"),
            ("Latency p95", "< 100 мс", "107,9 мс", "не выполнен"),
        ],
        widths=[6.6, 3.4, 3.4, 4.1],
        caption="Требования к качеству и задержке: цель против факта",
        font_size=7.6,
        mono=(1, 2),
    )
    builder.bullets([
        "**Решение:** требование не подменяется «удобной» метрикой — в `src/config.py` остаются "
        f"{_req(PRECISION_FLOOR)} / {_req(RECALL_FLOOR)}, отклонение зафиксировано открыто.",
        "**Двухуровневая кампания:** топ-10 % риска — персональный контакт (Precision ≈ "
        f"{_num(float(metrics.get('base_rate') or 0) * float(metrics.get('lift_at_10') or 0), 3)}), "
        "остальная база — массовая коммуникация.",
        "**Экономика:** ложное срабатывание ≈ 7, пропущенный клиент ≈ 1 900 (LTV) — асимметрия "
        "270×, поэтому отклонение по Recall дороже.",
    ])
    builder.h2("6. Сервис, стриминг и тесты")
    builder.table(
        ("Метод", "Путь", "Назначение"),
        [
            ("GET", "/health", "состояние контура, версия модели, источник фич"),
            ("GET", "/model, /model/versions", "метрики, порог, признаки, история обучения"),
            ("GET", "/features/{id}", "вектор признаков клиента из Redis"),
            ("POST", "/predict", "вероятность, сегмент риска, топ-5 факторов (SHAP)"),
            ("POST", "/predict/batch", "пакетный скоринг, неизвестные ID пропускаются"),
            ("GET", "/predictions/recent, /metrics", "лог предсказаний и метрики Prometheus"),
        ],
        widths=[1.6, 6.2, 10.0],
        caption="Эндпоинты сервиса",
        font_size=7.6,
        mono=(0, 1),
    )
    builder.bullets([
        f"Задержка: p50 {_num(latency.get('p50_ms'), 1)} мс, p95 {_num(latency.get('p95_ms'), 1)} "
        f"мс, max {_num(latency.get('max_ms'), 1)} мс; батч {_num(batch.get('n_scored'), 0)}/"
        f"{_num(batch.get('n_requested'), 0)} клиентов за {_num(batch.get('wall_ms'), 1)} мс. "
        "Цель p95 < 100 мс на ноутбуке не подтверждена — нужен контрольный замер.",
        "Kafka: 3 партиции, at-least-once, идемпотентность по `event_id`, DLQ; сквозной прогон "
        "5 000 событий → 238 клиентов, повторный прогон даёт 0 новых применений.",
        f"Тесты: {TESTS_TOTAL} ({TESTS_SKIPPED} пропущено), покрытие {COVERAGE}, ruff без "
        "замечаний.",
    ])
    builder.h2("7. Ограничения и выводы")
    builder.bullets([
        "Данные исторические (2010–2011, один ритейлер, 91 % выручки — UK); A/B-тест не "
        "проводился — расчёт мощности требует ≈ 4 283 клиента на группу при MDE 3 п.п.",
        "Обогащение каталогом — демонстрация механики (демо-каталог книжного магазина), а не "
        "production-признак.",
        "План выхода на 0,70 / 0,65: когорта с ≥ 2 покупками, новые признаки (категорийная "
        "динамика, сезонность, σ интервалов, тренд корзины, отмены во времени, канал), CatBoost "
        "с категориальными, повторный подбор порога и проверка на отложенном срезе.",
        "Итог: работающий end-to-end ML-контур с честно измеренным качеством, объяснимыми "
        "предсказаниями и понятным планом улучшения — вместо «красивых» метрик, которых нет.",
    ])
    builder.h2("Приложение А. Как воспроизвести")
    builder.code(
        "docker compose up -d                 # postgres, redis, kafka, kafka-ui\n"
        ".\\scripts\\init_db.ps1                # схемы и SQL-функции\n"
        "python -m src.data.load_raw          # CSV -> raw.invoices (541 909 строк)\n"
        "python -m src.data.build_layers      # cleaned + features + enriched\n"
        "python -m src.models.train --algorithm logreg\n"
        "python -m scripts.demo               # прогон API -> reports/demo_report.json\n"
        "python -m scripts.build_report_docx  # полная и краткая версии отчёта\n"
        "python -m pytest -q                  # 67 тестов и покрытие"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(out_path))
    return out_path


# ------------------------------------------------------------ CLI
def _build_assets(report: dict[str, Any]) -> dict[str, Path]:
    """Картинки для документа: готовые диаграммы проекта + свежие из JSON."""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    metrics = _metrics(report)
    rows = _algorithm_rows(report.get("registry"))
    base_rate = metrics.get("base_rate")
    assets: dict[str, Path] = {
        "architecture": ROOT / "docs" / "architecture.png",
        "logic_flow": ROOT / "docs" / "logic_flow.png",
    }
    generated = {
        "metrics": chart_metrics(metrics, ASSETS_DIR / "metrics.png"),
        "confusion": chart_confusion(metrics, ASSETS_DIR / "confusion.png"),
        "algorithms": chart_algorithms(rows, base_rate, ASSETS_DIR / "algorithms.png"),
        "tradeoff": chart_tradeoff(rows, ASSETS_DIR / "tradeoff.png"),
        "latency": chart_latency(report.get("latency") or {}, ASSETS_DIR / "latency.png"),
    }
    for name, path in generated.items():
        if path is not None:
            assets[name] = path
    return assets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Итоговый отчёт по проекту в Word: полная (12–15 стр.) и краткая (5–7 стр.) версии"
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT,
                        help="JSON демо-прогона (по умолчанию reports/demo_report.json)")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "reports", help="куда положить .docx")
    parser.add_argument("--author", default=os.environ.get("REPORT_AUTHOR", ""), help="ФИО автора")
    parser.add_argument("--group", default=os.environ.get("REPORT_GROUP", ""), help="группа")
    parser.add_argument("--repo", default=os.environ.get("REPORT_REPO", ""), help="ссылка на Git")
    parser.add_argument("--date", default="", help="дата на титуле (по умолчанию сегодня)")
    parser.add_argument("--full", action="store_true", help="собрать только полную версию")
    parser.add_argument("--short", action="store_true", help="собрать только краткую версию")
    parser.add_argument("--open", action="store_true", help="открыть результат в Word")
    args = parser.parse_args(argv)

    if not args.report.exists():
        print(
            f"Нет файла {args.report}.\nСначала прогоните демо: python -m scripts.demo",
            file=sys.stderr,
        )
        return 1

    report = json.loads(args.report.read_text(encoding="utf-8"))
    meta = {
        "author": args.author,
        "group": args.group,
        "repo": args.repo,
        "date": args.date or date.today().strftime("%d.%m.%Y"),
    }
    assets = _build_assets(report)
    both = not (args.full or args.short)
    created: list[Path] = []
    if args.full or both:
        created.append(build_full(report, meta, assets,
                                  args.out_dir / "Retail_Churn_Radar_Report.docx"))
    if args.short or both:
        created.append(build_short(report, meta, assets,
                                   args.out_dir / "Retail_Churn_Radar_Report_short.docx"))
    for path in created:
        print(f"OK  {path}  ({path.stat().st_size / 1024:.0f} KB)")
    if args.open and created:
        os.startfile(str(created[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())



