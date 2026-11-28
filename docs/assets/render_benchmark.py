"""Render docs/assets/eval_benchmark.png from observed multilingual eval and live run metrics."""

from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt

OUT_PATH = Path(__file__).resolve().parent / "eval_benchmark.png"

NAVY = "#1e3a8a"
BLUE = "#0284c7"
TEAL = "#0f766e"
SLATE = "#94a3b8"
GRID = "#e2e8f0"
TEXT = "#1e293b"


def _style_ax(ax: plt.Axes) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#cbd5e1")
    ax.spines["bottom"].set_color("#cbd5e1")
    ax.tick_params(colors=TEXT, labelsize=9)
    ax.set_axisbelow(True)


def render() -> None:
    plt.rcParams["font.family"] = "sans-serif"
    fig, axes = plt.subplots(1, 3, figsize=(15.5, 4.8), dpi=200, layout="constrained")
    fig.get_layout_engine().set(w_pad=0.25, h_pad=0.25, wspace=0.06)
    fig.patch.set_facecolor("white")

    # Panel 1: Overall 120-sample NLI eval
    ax1 = axes[0]
    _style_ax(ax1)
    ax1.grid(axis="y", linestyle="--", linewidth=0.7, color=GRID)
    m_labels = ["Precision\n(Illegal)", "Recall\n(Illegal)", "Binary\nF1", "Macro\nF1"]
    m_vals = [91.4, 85.0, 88.1, 57.7]
    m_colors = [BLUE, NAVY, TEAL, SLATE]
    bars1 = ax1.bar(m_labels, m_vals, color=m_colors, width=0.52)
    ax1.set_ylim(0, 108)
    ax1.set_ylabel("Score (%)", color=TEXT, fontsize=10)
    ax1.set_title("Local NLI Eval (120 Samples, $0/run)", fontsize=11, pad=10, color=TEXT)
    for bar, val in zip(bars1, m_vals, strict=True):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            val + 2.0,
            f"{val:.1f}%",
            ha="center",
            va="bottom",
            fontsize=9,
            color=TEXT,
        )

    # Panel 2: Per-Language Binary F1
    ax2 = axes[1]
    _style_ax(ax2)
    ax2.grid(axis="y", linestyle="--", linewidth=0.7, color=GRID)
    langs = ["PT", "VI", "ES", "RU", "ID", "TR", "DE", "EN", "FR"]
    lang_f1 = [95.7, 94.1, 93.3, 88.9, 88.2, 87.5, 80.0, 80.0, 80.0]
    bars2 = ax2.bar(langs, lang_f1, color=BLUE, width=0.58)
    ax2.set_ylim(0, 108)
    ax2.set_ylabel("Binary F1 (%)", color=TEXT, fontsize=10)
    ax2.set_title("Per-Language Binary F1 (9 Languages)", fontsize=11, pad=10, color=TEXT)
    for bar, val in zip(bars2, lang_f1, strict=True):
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            val + 1.8,
            f"{val:.1f}",
            ha="center",
            va="bottom",
            fontsize=8.5,
            color=TEXT,
        )

    # Panel 3: Live 5-minute Tiled-CT Funnel (horizontal log-scale bars)
    ax3 = axes[2]
    _style_ax(ax3)
    ax3.grid(axis="x", linestyle="--", linewidth=0.7, color=GRID)
    stages = ["Illegal Hits", "Crawled", "DNS/TCP Live", "Admitted", "CT Scanned"]
    counts = [48, 61, 281, 3927, 21504]
    f_colors = [TEAL, BLUE, NAVY, "#475569", SLATE]
    bars3 = ax3.barh(stages, counts, color=f_colors, height=0.52)
    ax3.set_xscale("log")
    ax3.set_xlim(10, 90000)
    ax3.set_xlabel("Count (log scale)", color=TEXT, fontsize=10)
    ax3.set_title("Live 5m Tiled-CT Funnel (168ms NLI p50)", fontsize=11, pad=10, color=TEXT)
    for bar, val in zip(bars3, counts, strict=True):
        ax3.text(
            val * 1.18,
            bar.get_y() + bar.get_height() / 2,
            f"{val:,}",
            va="center",
            ha="left",
            fontsize=9,
            color=TEXT,
        )

    plt.show()
    plt.close(fig)


if __name__ == "__main__":
    render()
