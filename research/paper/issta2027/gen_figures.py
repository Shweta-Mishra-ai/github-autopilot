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


# ── data figures ────────────────────────────────────────────────────────────
RES = os.path.join(ROOT, "results")
BLUE, ORANGE, VIOLET, AQUA = "#257de0", "#f47230", "#6a4ce2", "#00b894"
GRID = "#e3e3e3"
TEXT2 = "#666666"


def _load(name):
    p = os.path.join(RES, name)
    return json.load(open(p)) if os.path.exists(p) else None


def _axes_style(ax):
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#999999")
    ax.tick_params(colors=INK, labelsize=7)
    ax.xaxis.grid(True, color=GRID, lw=0.5)
    ax.set_axisbelow(True)


CTX = [("unquoted", "unquoted"), ("yaml_value", "YAML"), ("env_file", ".env"),
       ("in_parens", "f(v)"), ("url_query_amp", "?k=v&"), ("trailing_comma", "k=v, …"),
       ("trailing_hyphen", "ends in -")]


def heatmap():
    """Share of label-matched types each context defeats entirely, per scanner."""
    ms = _load("multitool_summary.json")
    cur = _load("multitool_current_bench.json")
    new = _load("multitool_newtools_bench.json")
    rows = []
    if cur:
        for name, lab in (("gitleaks@8.30.1", "Gitleaks 8.30.1"), ("betterleaks@1.10.1", "Betterleaks 1.10.1"),
                          ("kingfisher@2.20.0", "Kingfisher 2.20.0"), ("trufflehog@3.100.1", "TruffleHog 3.100.1")):
            rows.append((lab, cur["tools"][name]["defect_prevalence"]))
    if new:
        for name, lab in (("trivy@0.77.0", "Trivy 0.77.0"), ("secretlint@14.1.0", "secretlint 14.1.0")):
            if name in new["tools"]:
                rows.append((lab, new["tools"][name]["defect_prevalence"]))
    dp = ms["defect_prevalence"]
    for key, lab in (("noseyparker", "Nosey Parker 0.24.0"), ("detectsecrets", "detect-secrets 1.5.0"),
                     ("autopilot", "AP")):
        rows.append((lab, dp[key]))
    import numpy as np
    from matplotlib.colors import LinearSegmentedColormap
    cmap = LinearSegmentedColormap.from_list("seq", ["#f4f8fd", "#a9c9f0", BLUE, "#0b3f7a"])
    M = np.array([[r[c]["total_failure"] / r[c]["types"] if r.get(c) and r[c]["types"] else np.nan
                   for c, _ in CTX] for _, r in rows])
    fig, ax = plt.subplots(figsize=(5.6, 0.26 * len(rows) + 0.9))
    ax.imshow(M, cmap=cmap, vmin=0, vmax=1, aspect="auto")
    for i, (_, r) in enumerate(rows):
        for j, (c, _) in enumerate(CTX):
            v = r.get(c)
            if not v or not v["types"]:
                continue
            frac = v["total_failure"] / v["types"]
            ax.text(j, i, f"{v['total_failure']}/{v['types']}", ha="center", va="center", fontsize=6.2,
                    color="white" if frac > 0.45 else INK)
    ax.set_xticks(range(len(CTX)), [l for _, l in CTX], fontsize=7, family="DejaVu Sans Mono")
    ax.set_yticks(range(len(rows)), [l for l, _ in rows], fontsize=7)
    ax.xaxis.tick_top()
    ax.tick_params(length=0)
    for side in ax.spines.values():
        side.set_visible(False)
    ax.set_xticks(np.arange(-.5, len(CTX)), minor=True)
    ax.set_yticks(np.arange(-.5, len(rows)), minor=True)
    ax.grid(which="minor", color="white", lw=1.5)
    ax.tick_params(which="minor", length=0)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "heatmap.pdf"))
    fig.savefig(os.path.join(OUT, "heatmap.png"), dpi=200)
    plt.close(fig)


REAL = [("gitleaks@8.21.2", "Gitleaks 8.21.2"), ("gitleaks@8.30.1", "Gitleaks 8.30.1"),
        ("betterleaks@1.10.1", "Betterleaks 1.10.1"), ("kingfisher@2.11.1", "Kingfisher 2.11.1"),
        ("kingfisher@2.20.0", "Kingfisher 2.20.0"), ("trivy@0.77.0", "Trivy 0.77.0"),
        ("secretlint@14.1.0", "secretlint 14.1.0"), ("detectsecrets@1.5.0", "detect-secrets 1.5.0"),
        ("noseyparker@0.24.0", "Nosey Parker 0.24.0"), ("autopilot@38b2013", "AP"),
        ("trufflehog@3.82.13", "TruffleHog 3.82.13"), ("trufflehog@3.100.1", "TruffleHog 3.100.1")]


def real_rates():
    """Context-miss rate on real values, all occurrences and outside test paths."""
    w = _load("wild_literals_analysis.json")
    rows = [(lab, w["tools"][n]) for n, lab in REAL if n in w["tools"]]
    fig, ax = plt.subplots(figsize=(5.6, 0.27 * len(rows) + 0.7))
    for i, (lab, t) in enumerate(rows):
        y = len(rows) - 1 - i
        r, (lo, hi) = t["context_miss_rate"], t["context_miss_rate_cluster95"]
        ax.plot([lo * 100, hi * 100], [y, y], color=BLUE, lw=1.6, solid_capstyle="round")
        ax.plot(r * 100, y, "o", ms=6, color=BLUE, mec="white", mew=1.2, zorder=3)
        o = t["outside_test_or_doc_paths"]
        if o["n"]:
            ax.plot(100 * o["context_misses"] / o["n"], y, "D", ms=5, mfc="white", mec=ORANGE, mew=1.4, zorder=3)
        ax.text(max(hi * 100, r * 100) + 0.4, y, f"{t['context_misses']:,} of {t['covered_in_control']:,}",
                va="center", fontsize=6.4, color=TEXT2)
    ax.set_yticks(range(len(rows)), [l for l, _ in reversed(rows)], fontsize=7)
    ax.set_xlabel("context misses: % of the real values the scanner reports in the canonical line", fontsize=7)
    ax.set_xlim(0, max(t["context_miss_rate_cluster95"][1] for _, t in rows) * 100 + 7)
    _axes_style(ax)
    from matplotlib.lines import Line2D
    ax.legend(handles=[Line2D([], [], marker="o", color=BLUE, lw=1.6, label="all occurrences (95% CI, repositories resampled)"),
                       Line2D([], [], marker="D", ls="", mfc="white", mec=ORANGE, label="outside test and documentation paths")],
              fontsize=6.4, frameon=False, loc="lower right")
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "realrates.pdf"))
    fig.savefig(os.path.join(OUT, "realrates.png"), dpi=200)
    plt.close(fig)


def repairs():
    """Real-value misses before and after each repair (all misses lost: 0)."""
    w = _load("wild_literals_analysis.json")
    groups = [("Gitleaks 8.30.1", [("original", "gitleaks@8.30.1"), ("R1P", "gitleaks@8.30.1+R"),
                                   ("R2P", "gitleaks@8.30.1+R2P")]),
              ("Betterleaks 1.10.1", [("original", "betterleaks@1.10.1"), ("R1P", "betterleaks@1.10.1+R"),
                                      ("R2P", "betterleaks@1.10.1+R2P")]),
              ("Gitleaks 8.21.2", [("original", "gitleaks@8.21.2"), ("R1P", "gitleaks@8.21.2+R1P")])]
    colors = {"original": "#9aa5b1", "R1P": BLUE, "R2P": VIOLET}
    fig, ax = plt.subplots(figsize=(5.6, 1.9))
    y = 0
    ticks = []
    for g, bars in groups:
        for lab, key in bars:
            if key not in w["tools"]:
                continue
            m = w["tools"][key]["context_misses"]
            ax.barh(y, m, height=0.72, color=colors[lab], edgecolor="white", lw=1)
            ax.text(m + 12, y, f"{lab}: {m:,}", va="center", fontsize=6.4, color=INK)
            y -= 1
        ticks.append((y + len(bars) / 2 + 0.5, g))
        y -= 0.6
    ax.set_yticks([t for t, _ in ticks], [g for _, g in ticks], fontsize=7)
    ax.tick_params(axis="y", length=0)
    ax.set_xlabel("real values missed where they were written", fontsize=7)
    _axes_style(ax)
    ax.set_xlim(0, ax.get_xlim()[1] * 1.12)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "repairs.pdf"))
    fig.savefig(os.path.join(OUT, "repairs.png"), dpi=200)
    plt.close(fig)


def follow_chars():
    """Context misses of Gitleaks 8.30.1 by the character after the value."""
    w = _load("wild_literals_analysis.json")
    order = ["&", "\\", ")", "%", ".", ",", "<"]
    tools = [("gitleaks@8.30.1", "Gitleaks 8.30.1", BLUE), ("betterleaks@1.10.1", "Betterleaks 1.10.1", ORANGE),
             ("kingfisher@2.20.0", "Kingfisher 2.20.0", VIOLET)]
    import numpy as np
    fig, ax = plt.subplots(figsize=(5.6, 2.0))
    x = np.arange(len(order) + 1)
    wdt = 0.27
    for k, (key, lab, col) in enumerate(tools):
        bf = w["tools"][key]["by_follow"]
        vals = [bf.get(c, {}).get("context_misses", 0) for c in order]
        vals.append(w["tools"][key]["context_misses"] - sum(vals))
        ax.bar(x + (k - 1) * wdt, vals, width=wdt - 0.03, color=col, label=lab, edgecolor="white", lw=0.8)
    ax.set_xticks(x, order + ["other"], family="DejaVu Sans Mono", fontsize=7.5)
    ax.set_ylabel("context misses", fontsize=7)
    ax.yaxis.grid(True, color=GRID, lw=0.5)
    ax.xaxis.grid(False)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(labelsize=7)
    ax.set_axisbelow(True)
    ax.legend(fontsize=6.6, frameon=False)
    ax.set_xlabel("character after the value in the line where it was written", fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "followchars.pdf"))
    fig.savefig(os.path.join(OUT, "followchars.png"), dpi=200)
    plt.close(fig)


def tests_vs_real():
    """The character after a credential: in Gitleaks' own test examples, and
    in real code (all real-value occurrences)."""
    fx = _load("fixture_contexts.json")["gitleaks@8.30.1"]["by_following_character"]
    w = _load("wild_literals_analysis.json")["follow_classes"]
    def bucket(d):
        out = {"quote": 0, "line end": 0, "whitespace": 0, "\\": 0, "&": 0, ")": 0, "%": 0,
               ".": 0, ",": 0, "other": 0}
        for k, v in d.items():
            key = {"quote": "quote", "EOL": "line end", "newline": "line end", "whitespace": "whitespace",
                   "\\": "\\", "&": "&", ")": ")", "%": "%", ".": ".", ",": ","}.get(k, "other")
            out[key] += v
        tot = sum(out.values())
        return {k: 100 * v / tot for k, v in out.items()}
    a, b = bucket(fx), bucket(w)
    cats = list(a)
    import numpy as np
    y = np.arange(len(cats))
    fig, ax = plt.subplots(figsize=(5.6, 2.5))
    ax.barh(y - 0.19, [a[c] for c in cats], height=0.36, color="#9aa5b1", label="Gitleaks' own test examples")
    ax.barh(y + 0.19, [b[c] for c in cats], height=0.36, color=BLUE, label="real values in public code")
    for i, c in enumerate(cats):
        for off, v in ((-0.19, a[c]), (0.19, b[c])):
            ax.text(v + 0.8, i + off, f"{v:.1f}%", va="center", fontsize=5.8, color=TEXT2)
    ax.set_yticks(y, cats, family="DejaVu Sans Mono", fontsize=7)
    ax.invert_yaxis()
    ax.set_xlabel("% of credentials followed by this character", fontsize=7)
    ax.set_xlim(0, max(max(a.values()), max(b.values())) + 9)
    _axes_style(ax)
    ax.legend(fontsize=6.6, frameon=False, loc="lower right")
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "testsvsreal.pdf"))
    fig.savefig(os.path.join(OUT, "testsvsreal.png"), dpi=200)
    plt.close(fig)


if __name__ == "__main__":
    tests_vs_real()
    overview()
    heatmap()
    real_rates()
    repairs()
    follow_chars()
    print("wrote", OUT)
