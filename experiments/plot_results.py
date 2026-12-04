from __future__ import annotations

import argparse
import json
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

METHODS = ["threshold", "pearson", "graph_corr"]
LABELS = {
    "threshold": "Threshold (z-score)",
    "pearson": "Pearson",
    "graph_corr": "Graph+Corr (ours)",
}
COLORS = {"threshold": "#257de0", "pearson": "#f47230", "graph_corr": "#00b894"}
MARKERS = {"threshold": "o", "pearson": "s", "graph_corr": "D"}
TEXT = "#333333"
MUTED = "#777777"
GRID = "#e5e5e5"


def style(ax):
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(MUTED)
    ax.tick_params(colors=TEXT, labelsize=9)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_ylim(0, 1.05)


def fig_accuracy(rows, noise, path):
    rows = {r["method"]: r for r in rows if r["noise"] == noise}
    n = rows[METHODS[0]]["n"]
    fig, axes = plt.subplots(1, 2, figsize=(8, 3.6), sharey=True)
    x = range(len(METHODS))
    for ax, metric, title in ((axes[0], "hits1", "Hits@1 (95% CI)"), (axes[1], "hits3", "Hits@3")):
        vals = [rows[m][metric] for m in METHODS]
        ax.bar(x, vals, width=0.55, color=[COLORS[m] for m in METHODS],
               edgecolor="white", linewidth=2)
        if metric == "hits1":
            lo = [rows[m]["hits1"] - rows[m]["hits1_ci_low"] for m in METHODS]
            hi = [rows[m]["hits1_ci_high"] - rows[m]["hits1"] for m in METHODS]
            ax.errorbar(x, vals, yerr=[lo, hi], fmt="none", ecolor=TEXT, elinewidth=1, capsize=4)
        for i, v in zip(x, vals):
            ax.text(i, v + 0.06 if metric == "hits1" else v + 0.02, f"{v:.3f}",
                    ha="center", va="bottom", fontsize=9, color=TEXT)
        ax.set_xticks(list(x), [LABELS[m] for m in METHODS], fontsize=8.5)
        ax.set_title(title, fontsize=10, color=TEXT)
        style(ax)
    axes[0].set_ylabel("Share of incidents", color=TEXT, fontsize=9)
    fig.suptitle(f"Localization accuracy, noise = {noise}, n = {n} synthetic incidents",
                 fontsize=10, color=TEXT)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_noise(rows, path):
    levels = sorted({r["noise"] for r in rows})
    n = rows[0]["n"]
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    for m in METHODS:
        vals = [next(r["hits1"] for r in rows if r["noise"] == lv and r["method"] == m)
                for lv in levels]
        ax.plot(levels, vals, color=COLORS[m], linewidth=2, marker=MARKERS[m],
                markersize=7, markeredgecolor="white", markeredgewidth=1.5, label=LABELS[m])
        ax.annotate(f"{vals[-1]:.3f}", (levels[-1], vals[-1]), xytext=(6, 0),
                    textcoords="offset points", va="center", fontsize=9, color=TEXT)
    ax.set_xticks(levels, [str(lv) for lv in levels])
    ax.set_xlabel("Relative noise (std / value)", color=TEXT, fontsize=9)
    ax.set_ylabel("Hits@1", color=TEXT, fontsize=9)
    ax.set_title(f"Hits@1 vs metric noise ({n} incidents per level)", fontsize=10, color=TEXT)
    ax.set_xlim(levels[0] - 0.01, levels[-1] + 0.03)
    style(ax)
    ax.legend(frameon=False, fontsize=8.5, loc="center left")
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Рисунки по результатам run_eval.py")
    p.add_argument("--results", default=os.path.join("results", "results.json"))
    p.add_argument("--out", default="results")
    p.add_argument("--noise", type=float, default=0.05, help="уровень шума для рисунка 1")
    args = p.parse_args(argv)

    if not os.path.exists(args.results):
        print(f"Нет файла {args.results}. Сначала запустите: python experiments/run_eval.py")
        return 1
    with open(args.results, encoding="utf-8") as f:
        rows = json.load(f)["summary"]

    os.makedirs(args.out, exist_ok=True)
    fig_accuracy(rows, args.noise, os.path.join(args.out, "fig1_accuracy.png"))
    fig_noise(rows, os.path.join(args.out, "fig2_noise.png"))
    print(f"Сохранено: {args.out}/fig1_accuracy.png, {args.out}/fig2_noise.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
