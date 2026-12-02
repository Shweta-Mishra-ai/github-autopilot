"""
gen_figures.py — figures of the ISSTA 2027 manuscript, written to figures/.

overview.pdf  the two instruments (method figure; no data)
realvalues.pdf  real-value context misses and their causes, per scanner
               (read from results/wild_literals_analysis.json when present)

Run: python gen_figures.py
"""
from __future__ import annotations

import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("BMT_ROOT", os.path.dirname(os.path.dirname(HERE)))
OUT = os.path.join(HERE, "figures")

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 7.5, "pdf.fonttype": 42, "ps.fonttype": 42,
    "axes.linewidth": 0.6,
})
INK = "#1f2a33"
BOX = "#eef1f4"
EDGE = "#55606b"
ACCENT = {"ok": "#2f5d50", "other": "#4f7ea8", "fallback": "#c98a2c", "missed": "#b34a45"}


def box(ax, x, y, w, h, title, body=None, fc=BOX, ec=EDGE, tc=INK, mono=False):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.008,rounding_size=0.016",
                                fc=fc, ec=ec, lw=0.7))
    if body:
        # title at the top, body centred in the space below it
        ax.text(x + w / 2, y + h - 0.035, title, ha="center", va="top", color=tc,
                fontsize=7.4, fontweight="bold")
        ax.text(x + w / 2, y + (h - 0.06) / 2, body, ha="center", va="center", color=tc,
                fontsize=6.4, family="DejaVu Sans Mono" if mono else "DejaVu Sans", linespacing=1.3)
    else:
        ax.text(x + w / 2, y + h / 2, title, ha="center", va="center", color=tc, fontsize=7.4,
                fontweight="bold")


def arrow(ax, x0, y0, x1, y1):
    ax.add_patch(FancyArrowPatch((x0, y0), (x1, y1), arrowstyle="-|>", mutation_scale=7,
                                 lw=0.8, color=EDGE, shrinkA=1, shrinkB=1))


def overview():
    fig = plt.figure(figsize=(6.6, 3.05))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # lane labels
    ax.text(0.01, 0.965, "Boundary-mutation testing: generated credentials", fontsize=7.8,
            fontweight="bold", color=INK, va="top")
    ax.text(0.01, 0.47, "Paired metamorphic test: real credential values", fontsize=7.8,
            fontweight="bold", color=INK, va="top")

    # ── top lane
    y, h = 0.60, 0.27
    xs = [0.015, 0.205, 0.40, 0.615, 0.79]
    w = [0.175, 0.175, 0.195, 0.155, 0.20]
    box(ax, xs[0], y, w[0], h, "Rule  ρ", "expression r(ρ)\nfrom a scanner's table")
    box(ax, xs[1], y, w[1], h, "Generator", "c ∈ L(r(ρ))\npasses the rule's filters")
    box(ax, xs[2], y, w[2], h, "Battery of contexts",
        'cfg_value = "c"   f(c)\n?k=c&n=1   k=c, n=2\n...c ends in - or _', mono=True)
    box(ax, xs[3], y, w[3], h, "Scanner T", "rules fired\nT(b(c))")
    for i in range(4):
        arrow(ax, xs[i] + w[i], y + h / 2, xs[i + 1], y + h / 2)
    # oracle outcomes stacked
    ox, ow = xs[4], w[4]
    labels = [("RULE_OK", "ρ fired", "ok"), ("OTHER", "other rule", "other"),
              ("FALLBACK", "fallback only", "fallback"), ("MISSED", "nothing", "missed")]
    hh = h / 4 - 0.008
    for i, (t, b, k) in enumerate(labels):
        yy = y + h - (i + 1) * (hh + 0.008) + 0.004
        ax.add_patch(FancyBboxPatch((ox, yy), ow, hh, boxstyle="round,pad=0.004,rounding_size=0.01",
                                    fc=ACCENT[k], ec="none"))
        ax.text(ox + 0.01, yy + hh / 2, t, color="white", fontsize=6.6, fontweight="bold", va="center")
        ax.text(ox + ow - 0.01, yy + hh / 2, b, color="white", fontsize=6.2, va="center", ha="right")
    ax.text(0.985, y - 0.03, "metamorphic relation:  ρ fires on bᵢ(c)  ⇔  ρ fires on bⱼ(c)",
            ha="right", va="top", fontsize=6.4, color=INK)

    # ── bottom lane
    y2, h2 = 0.07, 0.33
    box(ax, 0.015, y2, 0.17, h2, "Literal v in code",
        "found by code search\nfor its prefix;\ncommit-pinned,\nblob-hash verified;\nvalue never stored")
    # condition stack
    cx, cw = 0.205, 0.375
    conds = [("control", 'cfg_value = "v"'), ("line", "x = f(v), y   (as written)"),
             ("follow", "x = f(v␣, y   (one char changed)"),
             ("lead", 'cfg_value = "v), y   (prefix changed)'),
             ("file", "the line, under its real file name")]
    ch = h2 / len(conds) - 0.006
    for i, (name, txt) in enumerate(conds):
        yy = y2 + h2 - (i + 1) * (ch + 0.006) + 0.003
        ax.add_patch(FancyBboxPatch((cx, yy), cw, ch, boxstyle="round,pad=0.004,rounding_size=0.01",
                                    fc=BOX, ec=EDGE, lw=0.6))
        ax.text(cx + 0.008, yy + ch / 2, name, fontsize=6.6, fontweight="bold", va="center", color=INK)
        ax.text(cx + 0.075, yy + ch / 2, txt, fontsize=6.4, va="center", color=INK,
                family="DejaVu Sans Mono")
    arrow(ax, 0.185, y2 + h2 / 2, cx, y2 + h2 / 2)
    box(ax, 0.615, y2 + 0.08, 0.155, h2 - 0.16, "Scanner T", "same rule-level\noracle")
    arrow(ax, cx + cw, y2 + h2 / 2, 0.615, y2 + h2 / 2)
    box(ax, 0.79, y2, 0.195, h2, "Paired verdict",
        "covered: found in control\ncontext miss: not in line\ncause of a miss:\nfollow restores → next char\nonly lead restores →\ntext before the value")
    arrow(ax, 0.77, y2 + h2 / 2, 0.79, y2 + h2 / 2)

    os.makedirs(OUT, exist_ok=True)
    fig.savefig(os.path.join(OUT, "overview.pdf"))
    fig.savefig(os.path.join(OUT, "overview.png"), dpi=200)
    plt.close(fig)


if __name__ == "__main__":
    overview()
    print("wrote", OUT)
