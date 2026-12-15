"Генерация PNG-диаграмм проекта без интернета и без Graphviz."
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Polygon, Rectangle
from matplotlib.path import Path as MPath

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "reports" / "diagrams"

INK = "#1a202c"
MUTED = "#4a5568"

THEME = {
    "source": dict(fc="#edf2f7", ec="#4a5568"),
    "batch": dict(fc="#e8f0fb", ec="#2b6cb0"),
    "feature": dict(fc="#e9f6ec", ec="#2f855a"),
    "ml": dict(fc="#f2ecfb", ec="#6b46c1"),
    "stream": dict(fc="#fdf0e4", ec="#c05621"),
    "serve": dict(fc="#e4f6f6", ec="#2c7a7b"),
    "decision": dict(fc="#fff7e6", ec="#b7791f"),
    "fail": dict(fc="#fdeaea", ec="#c53030"),
    "fallback": dict(fc="#eaf2fb", ec="#2b6cb0"),
}

plt.rcParams["font.family"] = "DejaVu Sans"


def new_canvas(width_in: float, xmax: float, ymax: float):
    """Холст с одинаковым масштабом по осям и без рамки."""
    fig, ax = plt.subplots(figsize=(width_in, width_in * ymax / xmax))
    ax.set_xlim(0, xmax)
    ax.set_ylim(0, ymax)
    ax.set_aspect("equal")
    ax.axis("off")
    fig.patch.set_facecolor("white")
    return fig, ax


def add_text(ax, x, y, text, size=8.2, color=INK, weight="normal",
             ha="center", va="center", style="normal", z=6):
    return ax.text(x, y, text, ha=ha, va=va, fontsize=size, color=color,
                   fontweight=weight, fontstyle=style, linespacing=1.35, zorder=z)


def add_box(ax, cx, cy, text, w=98.0, h=38.0, theme="batch", size=8.2,
            weight="normal", linestyle="-", radius=5.0, lw=1.5, z=3):
    th = THEME[theme]
    ax.add_patch(
        FancyBboxPatch(
            (cx - w / 2, cy - h / 2), w, h,
            boxstyle=f"round,pad=0,rounding_size={radius}",
            linewidth=lw, edgecolor=th["ec"], facecolor=th["fc"],
            linestyle=linestyle, zorder=z,
        )
    )
    add_text(ax, cx, cy, text, size=size, weight=weight, z=z + 1)


def add_diamond(ax, cx, cy, text, w=100.0, h=46.0, size=8.0, theme="decision"):
    th = THEME[theme]
    pts = [(cx, cy + h / 2), (cx + w / 2, cy), (cx, cy - h / 2), (cx - w / 2, cy)]
    ax.add_patch(Polygon(pts, closed=True, linewidth=1.5,
                         edgecolor=th["ec"], facecolor=th["fc"], zorder=3))
    add_text(ax, cx, cy, text, size=size, z=4)


def add_arrow(ax, pts, color=INK, lw=1.6, linestyle="-", head=True, z=2):
    codes = [MPath.MOVETO] + [MPath.LINETO] * (len(pts) - 1)
    ax.add_patch(
        FancyArrowPatch(
            path=MPath([tuple(p) for p in pts], codes),
            arrowstyle="-|>" if head else "-",
            mutation_scale=12, lw=lw, color=color, linestyle=linestyle,
            joinstyle="miter", capstyle="butt", shrinkA=0, shrinkB=0, zorder=z,
        )
    )


def add_band(ax, cy, half_h, x0, x1, title, color="#f7fafc"):
    """Подложка-«дорожка» контура + подпись над ней (слева)."""
    ax.add_patch(Rectangle((x0, cy - half_h), x1 - x0, 2 * half_h,
                           facecolor=color, edgecolor="#e2e8f0",
                           linewidth=1.0, zorder=0))
    add_text(ax, x0 + 4, cy + half_h + 8, title, size=9.4, color=MUTED,
             weight="bold", ha="left", z=1)


SLOT_X = [68.0, 184.0, 300.0, 416.0, 532.0]
BOX_W, BOX_H = 98.0, 38.0
BAND_HALF = 31.0
FIRST_CY, PITCH = 496.0, 100.0
FAIL_DY, FAIL_W, FAIL_H = -45.0, 178.0, 22.0

LOGIC_BANDS = [
    {
        "title": "1 · ПОДГОТОВКА ДАННЫХ  (batch, офлайн)",
        "cells": [
            ("source", "data\\raw\\data.csv\nUCI Online Retail\n541 909 строк"),
            ("batch", "scripts/download_data.ps1\n(kaggle CLI,\nfallback — UCI/Kaggle UI)"),
            ("batch", "src/data/load_raw.py\nCOPY → raw.invoices\nлог в audit.load_runs"),
            ("decision", "DQ-проверки\nпройдены?\n(src/data/validate.py)"),
            ("batch", "cleaned.fn_load_invoices\n+ fn_load_returns\n+ fn_refresh_customers"),
        ],
        "branch": dict(slot=3, theme="fail", label="нет",
                       text="нет → audit.load_runs: failed,\nразбор DQ-отчёта, стоп"),
    },
    {
        "title": "2 · ПРИЗНАКИ И МЕТКИ  (point-in-time, без утечки)",
        "cells": [
            ("feature", "features.fn_build_\ncustomer_snapshot(obs_date)\n26 признаков, все t < obs_date"),
            ("feature", "features.fn_build_labels\nокно w = 90 дней\nпокупка в (obs_date, obs_date+90]"),
            ("decision", "label-окно\nвнутри данных?"),
            ("feature", "enriched.fn_build_customer\n_enrichment(obs_date)\nкатегории, цены, gap"),
            ("feature", "features.ml_training_set\nснапшоты 2011-03 … 2011-09\n(все признаки < obs_date)"),
        ],
        "branch": dict(slot=2, theme="fail", label="нет",
                       text="нет → сдвинуть obs_date,\nиначе метка неполная"),
    },
    {
        "title": "3 · ОБУЧЕНИЕ, ОЦЕНКА, РЕЕСТР МОДЕЛЕЙ",
        "cells": [
            ("ml", "src/models/train.py\nLogReg → RF → LightGBM →\nCatBoost + Optuna (CV)"),
            ("ml", "src/models/evaluate.py\nout-of-time 2011-09-01:\nPR-AUC, P/R, калибровка, SHAP"),
            ("decision", "Precision ≥ 0.70 ·\nRecall ≥ 0.65 ·\nPR-AUC > baseline?"),
            ("ml", "models/*.joblib\n+ model_environment.txt\n+ reports/shap_summary.png"),
            ("ml", "src/models/registry.py\nml.model_versions:\nровно один is_active = true"),
        ],
        "branch": dict(slot=2, theme="fail", label="нет",
                       text="нет → правка фич / гиперпараметров,\nповторное обучение"),
    },
    {
        "title": "4 · ОБНОВЛЕНИЕ ОНЛАЙН-ФИЧ  (Kafka, поток)",
        "cells": [
            ("stream", "streaming/producer.py\nKafka retail.invoices.v1\nkey = customer_id, acks=all"),
            ("stream", "топик retail.invoices.v1\n3 партиции,\nидемпотентный продюсер"),
            ("stream", "streaming/consumer.py ×3\ngroup churn-feature-updater\nдедуп по event_id"),
            ("decision", "запись\nуспешна?"),
            ("stream", "HSET fs:cust:{id} + TTL 30 дн\nfeatures.customer_realtime\ncommit offset"),
        ],
        "branch": dict(slot=3, theme="fail", label="нет",
                       text="нет → retail.invoices.dlq,\ncommit offset, лог ошибки"),
    },
    {
        "title": "5 · ОНЛАЙН-СКОРИНГ  (FastAPI, p95 < 100 мс)",
        "cells": [
            ("serve", "src/api: старт (lifespan)\nмодель = версия is_active\nиз ml.model_versions"),
            ("serve", "POST /predict\nPydantic: customer_id\n(+ опциональные фичи)"),
            ("decision", "фичи\nв Redis есть?"),
            ("serve", "порог + SHAP top-5\n{churn_probability,\nsegment, reason_codes}"),
            ("serve", "ml.predictions (async)\n/metrics, /healthz\n+ ночной /predict_batch"),
        ],
        "branch": dict(slot=2, theme="fallback", label="промах", dashed=True,
                       text="промах → fn_get_online_payload\n(Postgres) + запись в кэш"),
    },
]



def render_logic_flow(dpi: int = 200, out: Path | None = None) -> Path:
    out = out or OUT_DIR / "logic_flow.png"
    fig, ax = new_canvas(20.0, 600, 580)

    add_text(ax, 20, 564, "Retail Churn Radar — блок-схема логики работы",
             size=15.5, weight="bold", ha="left")
    add_text(ax, 20, 551,
             "Путь от сырого CSV до ответа API: подготовка данных → признаки и метки → "
             "модель в реестре → онлайн-фичи → скоринг",
             size=8.8, color=MUTED, ha="left")

    for idx, band in enumerate(LOGIC_BANDS):
        cy = FIRST_CY - idx * PITCH
        add_band(ax, cy, BAND_HALF, 14, 586, band["title"])

        for slot, (kind, text) in enumerate(band["cells"]):
            cx = SLOT_X[slot]
            if kind == "decision":
                add_diamond(ax, cx, cy, text)
            else:
                add_box(ax, cx, cy, text, theme=kind)
            if slot:
                add_arrow(ax, [(SLOT_X[slot - 1] + BOX_W / 2, cy),
                               (cx - BOX_W / 2, cy)])

        br = band["branch"]
        bx = SLOT_X[br["slot"]]
        br_color = THEME[br["theme"]]["ec"]
        br_ls = "--" if br.get("dashed") else "-"
        add_arrow(ax, [(bx, cy - 23), (bx, cy + FAIL_DY + FAIL_H / 2 + 1)],
                  color=br_color, lw=1.4, linestyle=br_ls)
        add_text(ax, bx + 7, cy - 29, br["label"], size=7.6, color=br_color,
                 ha="left", weight="bold")
        add_box(ax, bx, cy + FAIL_DY, br["text"], w=FAIL_W, h=FAIL_H,
                theme=br["theme"], size=7.5, radius=4, linestyle=br_ls, lw=1.2)

        if idx < len(LOGIC_BANDS) - 1:
            nxt = cy - PITCH
            add_arrow(ax, [
                (SLOT_X[-1] + BOX_W / 2, cy),
                (592, cy),
                (592, nxt + 25),
                (SLOT_X[0], nxt + 25),
                (SLOT_X[0], nxt + BOX_H / 2),
            ])

    add_text(ax, 20, 26,
             "Ромбы — точки контроля и ветвления. Красный блок — ветка «нет» "
             "(остановка или возврат на предыдущий шаг); синий пунктир — деградация "
             "без отказа сервиса.",
             size=8.4, color=MUTED, ha="left")
    add_text(ax, 20, 13,
             "Гейты: Precision ≥ 0.70 · Recall ≥ 0.65 · PR-AUC > baseline · p95 < 100 мс.   "
             "Train-снапшоты: 2011-03 … 2011-06; out-of-time: 2011-09-01.",
             size=8.4, color=MUTED, ha="left")

    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=dpi, facecolor="white", bbox_inches="tight", pad_inches=0.3)
    plt.close(fig)
    return out



ARCH_LANES = [
    dict(x0=8, x1=152, cx=80, w=128, title="ИСТОЧНИКИ И ЗАГРУЗКА", boxes=[
        (320, "source", "UCI Online Retail\ndata.csv · 541 909 строк"),
        (262, "source", "books.toscrape.com\n(демо-обогащение)"),
        (196, "batch", "src/data/\nload_raw.py · validate.py"),
        (130, "batch", "src/scraping/\ncatalog_scraper.py\ncategory_mapper.py"),
    ]),
    dict(x0=160, x1=316, cx=238, w=140, title="ХРАНИЛИЩЕ · POSTGRESQL 16", boxes=[
        (320, "feature", "raw.invoices · raw.returns"),
        (262, "feature", "cleaned.invoices\nдедуп по row_hash"),
        (196, "feature", "features.customer_snapshot\nfeatures.labels"),
        (130, "feature", "enriched.sku_category\nenriched.catalog_benchmark"),
    ]),
    dict(x0=324, x1=476, cx=400, w=136, title="ОБУЧЕНИЕ · REDIS · CONSUMER", boxes=[
        (320, "ml", "src/models/\ntrain.py · evaluate.py\nLogReg → LGBM → CatBoost"),
        (262, "ml", "src/models/registry.py\nml.model_versions\nis_active = champion"),
        (196, "serve", "Redis 7 (online store)\nfs:cust:{id} · TTL 30 дн\nmaterialize.py"),
        (130, "stream", "src/streaming/consumer.py ×3\nHSET + customer_realtime"),
    ]),
    dict(x0=490, x1=598, cx=544, w=100, title="ПОТРЕБИТЕЛИ И МЕТРИКИ", boxes=[
        (320, "serve", "FastAPI\nPOST /predict\np95 < 100 мс"),
        (262, "source", "CRM · дашборд\n/predict_batch"),
        (196, "source", "kafka-ui :8080\n/metrics"),
        (130, "stream", "src/streaming/\nproducer.py\nretail.invoices.v1"),
    ]),
]


def render_architecture(dpi: int = 200, out: Path | None = None) -> Path:
    out = out or OUT_DIR / "architecture.png"
    fig, ax = new_canvas(18.0, 600, 400)

    add_text(ax, 18, 390, "Retail Churn Radar — архитектура сервиса",
             size=15.5, weight="bold", ha="left")
    add_text(ax, 18, 377,
             "Batch-контур обучает модель, потоковый контур поддерживает онлайн-фичи, "
             "онлайн-контур отдаёт предсказание; API не обращается к Kafka в пути запроса.",
             size=8.6, color=MUTED, ha="left")

    for lane in ARCH_LANES:
        ax.add_patch(Rectangle((lane["x0"], 96), lane["x1"] - lane["x0"], 270,
                               facecolor="#f7fafc", edgecolor="#e2e8f0",
                               linewidth=1.0, zorder=0))
        add_text(ax, lane["x0"] + 6, 356, lane["title"], size=8.8, color=MUTED,
                 weight="bold", ha="left", z=1)

    for lane in ARCH_LANES:
        for cy, theme, text in lane["boxes"]:
            add_box(ax, lane["cx"], cy, text, w=lane["w"], h=44,
                    theme=theme, size=7.8)

    for pts in [
        [(144, 262), (148, 262), (148, 163), (120, 163), (120, 152)],
        [(144, 320), (166, 320)],
        [(144, 130), (166, 130)],
        [(144, 196), (156, 196), (156, 262), (166, 262)],
        [(238, 298), (238, 284)],
        [(238, 240), (238, 218)],
        [(238, 152), (238, 174)],
        [(308, 196), (318, 196), (318, 320), (330, 320)],
        [(400, 298), (400, 284)],
        [(400, 152), (400, 174)],
        [(494, 130), (470, 130)],
        [(468, 262), (486, 262), (486, 306), (494, 306)],
        [(468, 196), (480, 196), (480, 328), (494, 328)],
    ]:
        add_arrow(ax, pts)

    add_text(ax, 20, 84, "ЦВЕТ БЛОКА — СЛОЙ СИСТЕМЫ:", size=7.6, color=MUTED,
             weight="bold", ha="left")
    legend = [
        (20, 62, "source", "источник данных"),
        (230, 62, "batch", "загрузка / batch"),
        (420, 62, "feature", "слой данных в PostgreSQL"),
        (20, 38, "ml", "обучение и реестр моделей"),
        (230, 38, "serve", "online-store и API"),
        (420, 38, "stream", "поток Kafka"),
    ]
    for lx, ly, theme, label in legend:
        th = THEME[theme]
        ax.add_patch(FancyBboxPatch((lx, ly - 8), 26, 16,
                                    boxstyle="round,pad=0,rounding_size=3",
                                    linewidth=1.1, edgecolor=th["ec"],
                                    facecolor=th["fc"], zorder=3))
        add_text(ax, lx + 34, ly, label, size=8.0, color=MUTED, ha="left")

    add_text(ax, 20, 12,
             "Онлайн-чтение фич — Redis (< 5 мс). При промахе кэша API берёт "
             "fn_get_online_payload из PostgreSQL и возвращает запись в кэш.",
             size=8.2, color=MUTED, ha="left")

    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=dpi, facecolor="white", bbox_inches="tight", pad_inches=0.3)
    plt.close(fig)
    return out


def render_architecture_simple(dpi: int = 200, out: Path | None = None) -> Path:
    """Упрощённая схема для слайда: офлайн-обучение сверху, онлайн-скоринг снизу."""
    out = out or OUT_DIR / "architecture_simple.png"
    fig, ax = new_canvas(16.0, 800, 450)

    add_text(ax, 20, 428, "Retail Churn Radar — как устроен сервис",
             size=16.0, weight="bold", ha="left")

    add_text(ax, 20, 396, "ОФЛАЙН · ОБУЧЕНИЕ", size=9.6, color=MUTED,
             weight="bold", ha="left")
    add_text(ax, 20, 206, "ОНЛАЙН · СКОРИНГ", size=9.6, color=MUTED,
             weight="bold", ha="left")

    top_y, bot_y, box_h = 345.0, 160.0, 62.0
    boxes = [
        (100, top_y, 140, "source", "Данные\nOnline Retail\n541 909 строк"),
        (310, top_y, 170, "feature", "PostgreSQL\nraw → cleaned →\nfeatures + labels"),
        (545, top_y, 180, "ml", "Обучение модели\nLogReg · PR-AUC 0.644\nреестр: is_active = true"),
        (100, bot_y, 140, "stream", "Kafka\nпоток заказов\nretail.invoices.v1"),
        (310, bot_y, 170, "serve", "Redis\nонлайн-фичи\n< 5 мс"),
        (545, bot_y, 160, "serve", "FastAPI\nPOST /predict\n+ SHAP top-5"),
        (730, bot_y, 110, "decision", "CRM\nкампании\nудержания"),
    ]
    for cx, cy, w, theme, text in boxes:
        add_box(ax, cx, cy, text, w=w, h=box_h, theme=theme, size=10.0,
                radius=7, lw=1.8)

    add_arrow(ax, [(170, top_y), (225, top_y)], lw=2.0)
    add_arrow(ax, [(395, top_y), (455, top_y)], lw=2.0)
    add_text(ax, 425, top_y + 46, "снапшоты + метки", size=8.6, color=MUTED)

    add_arrow(ax, [(170, bot_y), (235, bot_y)], lw=2.0)
    add_arrow(ax, [(385, bot_y), (460, bot_y)], lw=2.0)
    add_arrow(ax, [(625, bot_y), (675, bot_y)], lw=2.0)

    add_arrow(ax, [(310, top_y - box_h / 2), (310, bot_y + box_h / 2)], lw=2.0)
    add_arrow(ax, [(545, top_y - box_h / 2), (545, bot_y + box_h / 2)], lw=2.0)
    add_text(ax, 318, 253, "фичи", size=9.0, color=MUTED, ha="left")
    add_text(ax, 553, 253, "model.joblib", size=9.0, color=MUTED, ha="left")

    add_text(ax, 20, 92,
             "В обучение данные идут из PostgreSQL: снапшоты признаков + метки покупки "
             "в следующие 90 дней.",
             size=9.2, color=MUTED, ha="left")
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=dpi, facecolor="white", bbox_inches="tight", pad_inches=0.3)
    plt.close(fig)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Рендер PNG-диаграмм проекта")
    parser.add_argument("target", nargs="?", default="all",
                        choices=["all", "logic", "arch", "arch-simple"],
                        help="какую диаграмму рисовать (по умолчанию все)")
    parser.add_argument("--dpi", type=int, default=200, help="разрешение PNG")
    args = parser.parse_args(argv)

    made: list[Path] = []
    if args.target in ("all", "logic"):
        made.append(render_logic_flow(dpi=args.dpi))
    if args.target in ("all", "arch"):
        made.append(render_architecture(dpi=args.dpi))
    if args.target in ("all", "arch-simple"):
        made.append(render_architecture_simple(dpi=args.dpi))

    for path in made:
        print(f"OK  {path.relative_to(ROOT)}  ({path.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
