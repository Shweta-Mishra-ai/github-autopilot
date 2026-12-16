"""
make_numbers.py — every number the ISSTA 2027 manuscript states, computed from
the raw results and written to numbers.tex as \\nm{key} definitions.

The manuscript never types a result: it writes \\nm{key}, and this script is
the only place a value comes from. A key the text uses that this script does
not define prints as a red PENDING marker, and verify.py fails on it.

Derivations follow benchmarks/verify_tse.py, which checks the same numbers
against the TSE draft; where both exist they must agree.

Run: python make_numbers.py            (writes numbers.tex)
     python make_numbers.py --check    (exit 1 if numbers.tex is stale)
"""
from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("BMT_ROOT", os.path.dirname(os.path.dirname(HERE)))
RES = os.path.join(ROOT, "results")
OUT = os.path.join(HERE, "numbers.tex")

TOOLS = ("autopilot", "gitleaks", "trufflehog", "noseyparker", "kingfisher", "detectsecrets")
SHORT = {"autopilot": "AP", "gitleaks": "GL", "trufflehog": "TH", "noseyparker": "NP",
         "kingfisher": "KF", "detectsecrets": "DS"}
CONTEXTS = ("unquoted", "yaml_value", "env_file", "url_query", "trailing_comma", "in_parens",
            "trailing_hyphen", "trailing_under", "url_query_amp")


def load(name):
    p = os.path.join(RES, name)
    if not os.path.exists(p):
        return None
    with open(p) as fh:
        return json.load(fh)


def th(n):
    """Thousands with a LaTeX-safe separator: 1{,}238."""
    return f"{n:,}".replace(",", "{,}")


def pct(x, digits=1):
    return f"{x * 100:.{digits}f}\\%"


def ci2(pair):
    return f"[{pair[0]:.2f}, {pair[1]:.2f}]"


def ci_pct(pair, digits=1):
    return f"[{pair[0] * 100:.{digits}f}, {pair[1] * 100:.{digits}f}]\\%"


# ── the battery (studied versions) ──────────────────────────────────────────
def battery(n):
    ms, mb = load("multitool_summary.json"), load("multitool_bench.json")
    gen = ms["types_generated"]
    n["types"] = th(sum(gen.values()))
    for g, k in gen.items():
        n[f"gen.{g}"] = th(k)
    n["files"] = th(mb["n_files"])
    n["providers"] = th(ms["n_providers"])
    n["typesPerProviderMax"] = str(ms["types_per_provider_max"])
    n["excluded"] = str(len(mb["types_excluded"]))
    n["samplesPerCell"] = str(mb["n_samples_per_cell"])
    sk = mb["rules_not_generators"]
    n["th.multiPattern"] = str(sk["TH"]["needs_multiple_patterns"])
    n["th.helperPattern"] = str(sk["TH"]["pattern_built_by_helper"])
    n["th.noPattern"] = str(sk["TH"]["no_pattern"])
    n["kf.dependent"] = str(sk["KF"]["needs_multiple_patterns"])
    n["kf.hidden"] = str(sk["KF"]["hidden_component_rule"])
    n["kf.path"] = str(sk["KF"]["path_restricted"])
    sc = mb["self_coverage"]
    for t in ("kingfisher", "trufflehog"):
        n[f"self.{SHORT[t]}"] = str(sc[t]["label_matched"])
        n[f"self.{SHORT[t]}.of"] = str(sc[t]["of"])
    assert all(sc[t]["label_matched"] == sc[t]["of"] for t in ("autopilot", "gitleaks", "noseyparker"))
    assert mb["trufflehog_unstable_detections"] == 0
    lm = ms["label_matched_total"]
    dp = ms["defect_prevalence"]
    for t in TOOLS:
        s = SHORT[t]
        n[f"lm.{s}"] = th(lm[t])
        for c in CONTEXTS:
            v = dp[t][c]
            n[f"prev.{s}.{c}"] = th(v["total_failure"])
            n[f"prev.{s}.{c}.of"] = th(v["types"])
            if v.get("ci95_cluster_bootstrap"):
                n[f"prev.{s}.{c}.ci"] = ci2(v["ci95_cluster_bootstrap"])
    others = ("unquoted", "yaml_value", "env_file", "url_query", "trailing_comma", "in_parens",
              "url_query_amp")
    n["th.maxTerminatorFail"] = str(max(dp["trufflehog"][x]["total_failure"] for x in others))
    n["np.maxTerminatorFail"] = str(max(dp["noseyparker"][x]["total_failure"] for x in others))
    assert all(not v or v["total_failure"] == 0 for v in dp["detectsecrets"].values())
    hm = ms["hyphen_marginal_label_matched"]["trufflehog"]
    n["th.hyphenMarginal100"] = str(hm["types_marginal_at_least_1_in_100"])
    n["th.hyphenMarginalMax"] = f"{hm['max_marginal']:.3f}"
    cov = ms["coverage_label_matched"]
    n["kfCoversGL"] = str(cov["kingfisher"]["GL"])
    n["glCoversKF"] = str(cov["gitleaks"]["KF"])
    n["lineageOtherMax"] = str(max(cov[a][g] for a in ("kingfisher", "gitleaks")
                                   for g in ("AP", "TH", "NP")))
    mis = ms["mislabelled_types"]
    n["mislabel.AP"] = str(mis["autopilot"])
    n["mislabel.AP.pagerduty"] = str(ms["mislabelled_by_rule"]["autopilot"]["PagerDuty Integration Key"])
    others_mis = [mis[t] for t in TOOLS if t != "autopilot"]
    n["mislabel.others.min"], n["mislabel.others.max"] = str(min(others_mis)), str(max(others_mis))


def fulltable(n):
    ft = load("gitleaks_fulltable_bench.json")
    pr = ft["per_rule"]
    fr = {r: v["fragile_contexts"] for r, v in pr.items() if v.get("fragile_contexts")}
    paren = [r for r, v in fr.items() if "in_parens" in v]
    comma = [r for r in paren if "trailing_comma" in fr[r]]
    n["ft.rules"] = str(ft["n_rules"])
    n["ft.analysed"] = str(sum(s["n_analysed"] for s in ft["summary"].values()))
    n["ft.fragile"] = str(len(fr))
    n["ft.paren"] = str(len(paren))
    n["ft.parenComma"] = str(len(comma))
    n["ft.samples"] = str(ft["n_samples_per_cell"])
    analysed = {r: v for r, v in pr.items() if "fragile_contexts" in v}
    assert len(analysed) == int(n["ft.analysed"])
    grp = [r for r, v in analysed.items() if v["has_terminator_group"]]
    nogrp = [r for r, v in analysed.items() if not v["has_terminator_group"]]
    n["ft.withGroup"] = str(len(grp))
    n["ft.withGroupFragile"] = str(sum(1 for r in grp if pr[r]["fragile_contexts"]))
    n["ft.noGroup"] = str(len(nogrp))
    n["ft.noGroupFragile"] = str(sum(1 for r in nogrp if pr[r]["fragile_contexts"]))
    n["ft.noGroupPass"] = str(sum(1 for r in nogrp if not pr[r]["fragile_contexts"]))
    # the text names the exceptions: both Hugging Face rules
    assert sorted(r for r in nogrp if pr[r]["fragile_contexts"]) == [
        "huggingface-access-token", "huggingface-organization-api-token"]
    assert [r for r in paren if not pr[r]["has_terminator_group"]] == ["huggingface-access-token"]


def realcode(n):
    rw = load("realworld_multilang_bench.json")
    n["rc.files"] = th(rw["n_files"])
    n["rc.lines"] = th(rw["n_lines"])
    n["rc.linesM"] = f"{rw['n_lines'] / 1e6:.2f}"
    n["rc.repos"] = str(len(rw["projects"]))
    words = {9: "nine", 10: "ten"}
    n["rc.languagesWord"] = words[rw["n_languages"]]


def repairs(n):
    gv = load("gitleaks_repair_validation.json")
    tot = gv["totals"]
    n["rep.gl.before"] = th(tot["original"])
    for v in ("R1", "R2"):
        n[f"rep.gl.{v}.added"] = str(gv["added"][v]["n"])
        n[f"rep.gl.{v}.removed"] = str(gv["removed"][v]["n"])
        assert set(gv["added"][v]["by_rule"]) == {"generic-api-key"}
    assert gv["added"]["R1P"]["n"] == gv["removed"]["R1P"]["n"] == 0
    for v in ("R1", "R1P", "R2"):
        r = load(f"repair/gitleaks_fulltable_{v}.json")
        assert sum(s["n_analysed"] for s in r["summary"].values()) == 183
        n[f"rep.gl.{v}.fragile"] = str(sum(s["n_boundary_fragile"] for s in r["summary"].values()))
    for name, key in (("gitleaks830_repair_validation.json", "gl830"),
                      ("betterleaks_repair_validation.json", "bl")):
        d = load(name)
        assert d["totals"]["original"] == d["totals"]["R1P"]
        assert d["added"]["R1P"]["n"] == d["removed"]["R1P"]["n"] == 0
        n[f"rep.{key}.findings"] = th(d["totals"]["original"])
    n["rep.gl830.rules"] = str(load("repair/gitleaks-8.30.R1P.json")["n_changed"])
    n["rep.bl.rules"] = str(load("repair/betterleaks-1.9.R1P.json")["n_changed"])
    n["rep.th382.patterns"] = str(load("repair/repair_trufflehog_3.82.13.json")["n_patterns_repaired"])
    n["rep.th399.patterns"] = str(load("repair/repair_trufflehog_3.99.3.json")["n_patterns_repaired"])
    tv = load("trufflehog_repair_validation.json")
    tb = tv["battery"]
    assert tb["identical_detections"]["source_vs_release"] == tb["identical_detections"]["of"]
    hb = tb["source"]["total_failure_by_context"]["trailing_hyphen"]
    ha = tb["repaired"]["total_failure_by_context"]["trailing_hyphen"]
    n["rep.th.hyphenBefore"], n["rep.th.hyphenAfter"] = str(hb["total_failure"]), str(ha["total_failure"])
    n["rep.th.hyphenTypes"] = str(ha["types"])
    ch = tb["repair_changes_fragility"]
    assert not ch["types_newly_fragile"] and not ch["types_lost_coverage"] and not ch["types_gained_coverage"]
    r1 = tv["realworld"]
    assert r1["added"]["n"] == r1["removed"]["n"] == 0
    n["rep.th382.findings"] = th(r1["totals_stable"]["release"])
    r2 = load("trufflehog399_repair_validation.json")["realworld"]
    assert r2["added"]["n"] == r2["removed"]["n"] == 0
    n["rep.th399.findings"] = th(r2["totals_stable"]["source"])


def repairs_current(n):
    """Real-code checks of both repairs on the current Gitleaks-lineage tables,
    and of the TruffleHog 3.100.1 repair."""
    for name, key in (("gitleaks8301_r1p_r2p_validation.json", "gl830"),
                      ("betterleaks1101_r1p_r2p_validation.json", "bl1101")):
        d = load(name)
        if not d:
            continue
        rw = load("realworld_multilang_bench.json")
        assert (d["n_files"], d["n_lines"]) == (rw["n_files"], rw["n_lines"])
        for v in ("R1P", "R2P"):
            assert d["added"][v]["n"] == d["removed"][v]["n"] == 0, (name, v)
            assert d["totals"][v] == d["totals"]["original"]
        n[f"rc.{key}.findings"] = th(d["totals"]["original"])
    r1, r2 = load("repair/betterleaks-1.10.1.R1P.json"), load("repair/betterleaks-1.10.1.R2P.json")
    if r1 and r2:
        assert set(r1["rules"]) == set(r2["rules"])     # both repairs edit the same rules
        n["rep.bl1101.rules"] = str(r1["n_changed"])
    g2 = load("repair/gitleaks-8.30.1.R2P.json")
    if g2:
        assert set(g2["rules"]) == set(load("repair/gitleaks-8.30.R1P.json")["rules"])
    th3 = load("repair/repair_trufflehog_3.100.1.json")
    if th3:
        n["rep.th3100.patterns"] = str(th3["n_patterns_repaired"])
        n["rep.th3100.files"] = str(th3["n_files_changed"])
    t = load("trufflehog3100_repair_validation.json")
    if t:
        r = t["realworld"]
        assert r["release_vs_source"] == {"release_only": 0, "source_only": 0}
        assert r["added"]["n"] == 0 and r["totals_stable"]["release"] == r["totals_stable"]["source"]
        n["rc.th3100.release"] = th(r["totals_stable"]["release"])
        n["rc.th3100.repaired"] = th(r["totals_stable"]["repaired"])
        n["rc.th3100.removed"] = th(r["removed"]["n"])
        assert set(r["removed"]["by_detector"]) == {"URI"}
        f = load("trufflehog3100_uri_flicker.json")
        runs = [x for v in f["uri_findings_per_run"].values() for x in v]
        assert len(set(f["uri_findings_per_run"]["trufflehog 3.100.1 (release)"])) > 1  # the release flickers
        n["rc.th3100.flickerLo"], n["rc.th3100.flickerHi"] = str(min(runs)), str(max(runs))
        n["rc.th3100.flickerRuns"] = str(len(f["uri_findings_per_run"]["trufflehog 3.100.1 (release)"]))


def fixtures_and_baseline(n):
    """The scanners' own tests (bench_fixtures.py), the EGRET baseline, the
    new scanners on the battery and Trivy's quote-enclosed rules."""
    fx = load("fixture_contexts.json")
    if fx:
        g = fx["gitleaks@8.30.1"]
        n["fx.gl.examples"], n["fx.gl.rules"] = th(g["n_examples"]), th(g["n_rules"])
        n["fx.gl.quoteEnd"] = pct(g["share_quote_or_line_end"])
        n["fx.gl.atIssue"] = th(g["before_paren_comma_amp"])
        n["fx.gl.rulesAtIssue"] = th(len(g["rules_with_an_example_before_paren_comma_amp"]))
        n["fx.gl.rulesWithout"] = th(g["n_rules"] - len(g["rules_with_an_example_before_paren_comma_amp"]))
        n["fx.gl.templatesActive"] = th(g["sample_templates"]["active"])
        n["fx.gl.templatesTodo"] = th(len(g["sample_templates"]["todo"]))
        assert {"url - query parameter", "csv - unquoted", "misc - comma suffix"} <= set(g["sample_templates"]["todo"])
        npx = fx["noseyparker@0.24.0"]
        n["fx.np.examples"], n["fx.np.rules"] = th(npx["n_examples"]), th(npx["n_rules_with_examples"])
        n["fx.np.paren"] = th(npx["by_following_character"].get(")", 0))
        n["fx.np.comma"] = th(npx["by_following_character"].get(",", 0))
        n["fx.np.quoteEnd"] = pct(npx["share_quote_or_line_end"])
        k = fx["kingfisher@2.20.0"]
        n["fx.kf.rulesWith"], n["fx.kf.rules"] = th(k["n_rules_with_examples"]), th(k["n_rules"])
        t = fx["trufflehog@3.100.1"]
        n["fx.th.patterns"] = th(t["n_patterns_admitting_a_non_word_final_character"])
        n["fx.th.none"] = th(t["patterns_with_none"])
    eg = load("egret_baseline.json")
    if eg:
        n["eg.rules"], n["eg.analysed"] = th(eg["rules_ending_in_group"]), th(eg["rules_analysed"])
        n["eg.strings"], n["eg.agree"] = th(eg["strings_generated"]), th(eg["labels_agreeing_with_python_re"])
        n["eg.exposing"] = th(eg["rules_with_an_input_exposing_paren_comma_or_amp"])
    nt = load("multitool_newtools_bench.json")
    if nt:
        for name, key in (("trivy@0.77.0", "TVc"), ("secretlint@14.1.0", "SLc")):
            t = nt["tools"][name]
            n[f"{key}.lm"] = th(t["label_matched_total"])
            for c in CONTEXTS:
                v = t["defect_prevalence"].get(c)
                if v:
                    n[f"{key}.{c}"], n[f"{key}.{c}.of"] = th(v["total_failure"]), th(v["types"])
    tq = load("trivy_quote_enclosure.json")
    if tq:
        n["tq.rules"] = th(tq["rules"])
        n["tq.enclosedDefeated"] = th(tq["enclosed_and_defeated_unquoted"])
        n["tq.notEnclosedDefeated"] = th(len(tq["not_enclosed_and_defeated"]))
        n["tq.enclosedPassing"] = th(len(tq["enclosed_not_defeated"]))
        n["tq.notEnclosedPassing"] = th(tq["not_enclosed_not_defeated"])


# ── the battery through the current releases ────────────────────────────────
CURRENT = {"gitleaks@8.30.1": "GLc", "gitleaks@8.30.1+R1P": "GLcR",
           "betterleaks@1.10.1": "BLc", "betterleaks@1.10.1+R1P": "BLcR",
           "trufflehog@3.100.1": "THc", "trufflehog@3.100.1-src": "THcSrc",
           "trufflehog@3.100.1+R": "THcR", "kingfisher@2.20.0": "KFc",
           "gitleaks@8.30.1+R2P": "GLcR2", "betterleaks@1.10.1+R2P": "BLcR2"}


def current(n):
    cb, mb = load("multitool_current_bench.json"), load("multitool_bench.json")
    if not cb:
        return
    assert cb["n_files"] == mb["n_files"], "the regenerated battery is not the published one"
    # The alphabet repair was run later, on the same regenerated corpus.
    r2 = load("multitool_current_r2p_bench.json")
    if r2:
        assert r2["corpus_sha256"] == cb["corpus_sha256"], "R2P ran on a different corpus"
        cb["tools"].update(r2["tools"])
        # What widening adds: types newly label-matched (values another table
        # declares wider than the rule, now reported truncated at the first
        # character outside the rule's alphabet). Named in the text.
        for base, rep, expect in (("gitleaks@8.30.1", "gitleaks@8.30.1+R2P",
                                   ["KF:betterleaks.etsy-open-api-key", "TH:square"]),
                                  ("betterleaks@1.10.1", "betterleaks@1.10.1+R2P", ["TH:square"])):
            x, y = cb["tools"][base]["per_type"], cb["tools"][rep]["per_type"]
            gained = sorted(t for t in x if y[t]["label_matched"] and not x[t]["label_matched"])
            lost = [t for t in x if x[t]["label_matched"] and not y[t]["label_matched"]]
            assert gained == expect and not lost, (rep, gained, lost)
            n[f"{CURRENT[rep]}.gained"] = str(len(gained))
    n["cur.files"] = th(cb["n_files"])
    t = cb["tools"]
    # The source build stands in for the release only because they agree type for type.
    assert t["trufflehog@3.100.1"]["per_type"] == t["trufflehog@3.100.1-src"]["per_type"]

    def failing(name, ctx):
        return sorted(tid for tid, rec in t[name]["per_type"].items()
                      if rec["label_matched"] and rec["retention"].get(ctx) == 0)
    # What each repair leaves, named in the text: a Gitleaks rule with a
    # terminator of its own, and two TruffleHog types whose classes 3.100.1
    # narrowed to letters and digits (their hyphen-ending samples no longer
    # belong to the rule, so a miss there is correct).
    assert failing("gitleaks@8.30.1+R1P", "url_query_amp") == ["GL:azure-ad-client-secret"]
    assert not failing("gitleaks@8.30.1+R1P", "in_parens") and not failing("gitleaks@8.30.1+R1P", "trailing_comma")
    assert failing("trufflehog@3.100.1+R", "trailing_hyphen") == ["TH:apimetrics", "TH:atlassian/v1"]
    assert set(failing("trufflehog@3.100.1+R", "trailing_hyphen")) <= set(failing("trufflehog@3.100.1", "trailing_hyphen"))
    for b in ("betterleaks@1.10.1+R1P",):
        assert not any(failing(b, c) for c in ("in_parens", "url_query_amp", "trailing_comma"))
    n["THcR.hyphenFixed"] = str(len(set(failing("trufflehog@3.100.1", "trailing_hyphen"))
                                    - set(failing("trufflehog@3.100.1+R", "trailing_hyphen"))))
    for name, key in CURRENT.items():
        if name not in t:
            continue
        t_ = t[name]
        n[f"{key}.lm"] = th(t_["label_matched_total"])
        for c in CONTEXTS:
            v = t_["defect_prevalence"].get(c)
            if v:
                n[f"{key}.{c}"] = th(v["total_failure"])
                n[f"{key}.{c}.of"] = th(v["types"])
                if v.get("ci95_cluster_bootstrap"):
                    n[f"{key}.{c}.ci"] = ci2(v["ci95_cluster_bootstrap"])


# ── real credential values ──────────────────────────────────────────────────
WILD_TOOLS = {"autopilot@38b2013": "AP", "gitleaks@8.21.2": "GL", "trufflehog@3.82.13": "TH",
              "noseyparker@0.24.0": "NP", "kingfisher@2.11.1": "KF", "detectsecrets@1.5.0": "DS",
              "gitleaks@8.30.1": "GLc", "betterleaks@1.10.1": "BLc", "trufflehog@3.100.1": "THc",
              "kingfisher@2.20.0": "KFc", "gitleaks@8.21.2+R1P": "GLR", "gitleaks@8.30.1+R": "GLcR",
              "betterleaks@1.10.1+R": "BLcR", "trufflehog@3.100.1+R": "THcR",
              "trufflehog@3.100.1-src": "THcSrc", "autopilot@current": "APc",
              "gitleaks@8.30.1+R2P": "GLcR2", "betterleaks@1.10.1+R2P": "BLcR2",
              "trivy@0.77.0": "TVc", "secretlint@14.1.0": "SLc"}


SAFE = {"&": "amp", "\\": "backslash", ")": "paren", ",": "comma", "%": "percent", ".": "dot",
        "quote": "quote", "EOL": "eol", "whitespace": "ws", ";": "semi", "]": "bracket",
        "}": "brace", "/": "slash", "+": "plus", ":": "colon", "@": "at", "-": "hyphen",
        "_": "under", "<": "lt", ">": "gt", "|": "pipe", "=": "eq", "$": "dollar", "[": "lbracket"}


def wild(n):
    w = load("wild_literals_analysis.json")
    if not w:
        return
    n["w.occ"] = th(w["n_occurrences"])
    ba = w.get("n_by_anchor", {})
    n["w.occ.prefix"], n["w.occ.keyword"] = th(ba.get("prefix", 0)), th(ba.get("keyword", 0))
    n["w.files"] = th(w["n_files"])
    n["w.repos"] = th(w["n_repositories"])
    n["w.providers"] = th(w["n_providers"])
    n["w.directive"] = th(w["excluded_suppression_directive"])
    n["w.testShare"] = pct(w["share_test_or_doc_path"])
    n["w.hyphen"] = th(w["last_char_hyphen"])
    fc = w["follow_classes"]
    tot = sum(fc.values())
    for cls, k in fc.items():
        if cls in ("quote", "EOL", "whitespace", ")", ",", "&", "\\", "%", "."):
            safe = {"&": "amp", "\\": "backslash", ")": "paren", ",": "comma", "%": "percent",
                    ".": "dot"}.get(cls, cls)
            n[f"w.follow.{safe}"] = th(k)
            n[f"w.follow.{safe}.pct"] = pct(k / tot)
    n["w.outside821"] = pct(w["share_follow_outside_gitleaks_8_21_2_terminator"])
    n["w.distinctValues"] = th(w["n_distinct_values"])
    fh = w["final_hyphen_where_admitted"]
    n["w.hyphenAdm.n"], n["w.hyphenAdm.k"] = th(fh["occurrences"]), th(fh["ending_in_hyphen"])
    n["w.hyphenAdm.share"] = pct(fh["share"])
    n["w.hyphenAdm.ci"] = ci_pct(fh["wilson95"])
    n["w.hyphenAdm.dv"], n["w.hyphenAdm.dvk"] = th(fh["distinct_values"]), th(fh["distinct_values_ending_in_hyphen"])
    n["w.hyphenAdm.dvshare"] = pct(fh["distinct_values_ending_in_hyphen"] / fh["distinct_values"])
    # providers the text names
    for tool, s_ in (("gitleaks@8.21.2", "GL"), ("gitleaks@8.30.1", "GLc"), ("betterleaks@1.10.1", "BLc"),
                     ("kingfisher@2.20.0", "KFc")):
        mp = w["tools"][tool]["context_misses_by_provider"]
        for prov in ("gcp", "aws", "grafana"):
            v = mp.get(prov, {"misses": 0, "covered": 0, "outside_test_paths": 0, "by_follow": {}})
            n[f"w.{s_}.p.{prov}.miss"], n[f"w.{s_}.p.{prov}.cov"] = th(v["misses"]), th(v["covered"])
            n[f"w.{s_}.p.{prov}.nontest"] = th(v["outside_test_paths"])
            for cls, k in v["by_follow"].items():
                if SAFE.get(cls):
                    n[f"w.{s_}.p.{prov}.fc.{SAFE[cls]}"] = th(k)
    for name, s in WILD_TOOLS.items():
        t = w["tools"].get(name)
        if not t:
            continue
        n[f"w.{s}.cov"] = th(t["covered_in_control"])
        n[f"w.{s}.miss"] = th(t["context_misses"])
        if t["context_miss_rate"] is not None:
            n[f"w.{s}.rate"] = pct(t["context_miss_rate"])
            n[f"w.{s}.rate.ci"] = ci_pct(t["context_miss_rate_cluster95"])
        cause = t["cause_of_context_misses"]
        for k in ("following_character", "text_before_value", "neither_side_alone",
                  "value_ends_line", "value_ends_line_lead_restores"):
            n[f"w.{s}.cause.{k}"] = th(cause.get(k, 0))
        miss = t["context_misses"]
        if miss:
            n[f"w.{s}.cause.following_character.pct"] = pct(cause.get("following_character", 0) / miss)
        se = t["intervention_side_effects"]
        n[f"w.{s}.sideFollow"] = th(se["follow_edit_loses_a_line_detection"])
        n[f"w.{s}.sideLead"] = th(se["lead_swap_loses_a_line_detection"])
        o = t["outside_test_or_doc_paths"]
        n[f"w.{s}.nontest.cov"], n[f"w.{s}.nontest.miss"] = th(o["n"]), th(o["context_misses"])
        if o["n"]:
            n[f"w.{s}.nontest.rate"] = pct(o["context_misses"] / o["n"])
        dv = t["distinct_values"]
        n[f"w.{s}.dv.cov"], n[f"w.{s}.dv.miss"] = th(dv["covered"]), th(dv["with_context_miss"])
        n[f"w.{s}.dv.missNontest"] = th(dv["with_context_miss_outside_test_paths"])
        rs = t.get("follow_edit_restored_share")
        if rs:
            n[f"w.{s}.restored.n"], n[f"w.{s}.restored.k"] = th(rs["n"]), th(rs["restored"])
            n[f"w.{s}.restored.share"] = pct(rs["share"])
            if rs["cluster95"]:
                n[f"w.{s}.restored.ci"] = ci_pct(rs["cluster95"])
        hy = t["hyphen_terminated"]
        n[f"w.{s}.hyphen.n"], n[f"w.{s}.hyphen.miss"] = th(hy["n"]), th(hy["misses"])
        # misses and one-character-edit restorations, by the character after the value
        for cls, v in t["by_follow"].items():
            k = SAFE.get(cls)
            if k:
                n[f"w.{s}.fc.{k}.n"], n[f"w.{s}.fc.{k}.miss"] = th(v["n"]), th(v["context_misses"])
        for cls, v in t["follow_edit_by_class"].items():
            k = SAFE.get(cls)
            if k:
                n[f"w.{s}.fc.{k}.restored"] = th(v["restored_by_edit"])
        listed = {"&", "\\", ")", "%", ".", ",", "<"}
        n[f"w.{s}.fc.other.miss"] = th(sum(v["context_misses"] for c, v in t["by_follow"].items()
                                          if c not in listed))
        ba = t.get("by_anchor")
        if ba:
            for k in ("prefix", "keyword"):
                v = ba[k]
                n[f"w.{s}.{k}.cov"], n[f"w.{s}.{k}.miss"] = th(v["covered"]), th(v["context_misses"])
                n[f"w.{s}.{k}.restored"] = th(v["restored_by_edit"])
                n[f"w.{s}.{k}.withFollow"] = th(v["with_following_character"])
                if v["covered"]:
                    n[f"w.{s}.{k}.rate"] = pct(v["context_misses"] / v["covered"])
        rb = t.get("robustness")
        if rb:
            if rb["rate_without_top_two_providers"] is not None:
                n[f"w.{s}.rob.noTop2"] = pct(rb["rate_without_top_two_providers"])
            if rb["provider_cluster95"]:
                n[f"w.{s}.rob.provCI"] = ci_pct(rb["provider_cluster95"])
            rw_ = rb["rate_without_provider"]
            if rw_:
                vals = [v for v in rw_.values() if v is not None]
                n[f"w.{s}.rob.lopoMin"], n[f"w.{s}.rob.lopoMax"] = pct(min(vals)), pct(max(vals))
            for lang, v in rb["by_language"].items():
                key = re.sub(r"[^A-Za-z]", "", lang) or "other"
                n[f"w.{s}.lang.{key}.cov"], n[f"w.{s}.lang.{key}.miss"] = th(v["covered"]), th(v["context_misses"])
        fe = t["file_name_effect"]
        n[f"w.{s}.fileLost"], n[f"w.{s}.fileGained"] = th(fe["lost_by_file_name"]), th(fe["gained_by_file_name"])
    # The published per-occurrence records must re-derive the analysis.
    rp = os.path.join(RES, "wild_occurrences.jsonl.gz")
    if os.path.exists(rp):
        import gzip
        recs = [json.loads(x) for x in gzip.open(rp, "rt")]
        recs = [r for r in recs if not r["suppression_directive"]]
        assert len(recs) == w["n_occurrences"]
        for name, t in w["tools"].items():
            out = [r["outcomes"][name] for r in recs]
            cov = sum(o[0] == "1" for o in out)
            miss = sum(o[:2] == "10" for o in out)
            assert (cov, miss) == (t["covered_in_control"], t["context_misses"]), name
    cs = load("wild_corpus_stats.json")
    if cs:
        n["w.prefixes"], n["w.requests"] = th(cs["n_prefixes_searched"]), th(cs["n_search_requests"])
        n["w.manifest"], n["w.manifestRepos"] = th(cs["n_files_in_manifest"]), th(cs["n_repositories_in_manifest"])
        st = cs["fetch_status"]
        assert set(st) <= {"ok", "cached", "http_404"}, st   # no hash mismatch, no failure
        n["w.verified"] = th(st.get("ok", 0) + st.get("cached", 0))
        n["w.gone"] = th(st.get("http_404", 0))
        n["w.filesWithLiteral"] = th(cs["extract"]["n_files_with_occurrence"])
        sk = cs["extract"]["skipped"]
        n["w.skip.longLine"], n["w.skip.twoLiterals"] = th(sk["long_line"]), th(sk["two_literals_one_provider"])
        n["w.skip.alnum"] = th(sk["followed_by_alnum"])
        if "keyword:identifier_does_not_name_provider" in sk:   # counted from the 2026-12-03 extraction on
            n["w.kwNotProvider"] = th(sk["keyword:identifier_does_not_name_provider"])
    for rep, rec in w.get("repair_vs_base", {}).items():
        key = WILD_TOOLS[rep]
        assert rec["control"]["lost"] == 0 and rec["line"]["lost"] == 0, (rep, "a widening repair lost a detection")
        n[f"w.rvb.{key}.line.gained"] = th(rec["line"]["gained"])
        n[f"w.rvb.{key}.control.gained"] = th(rec["control"]["gained"])
    rvb = w.get("repair_vs_base", {})
    for rep, base_key in (("gitleaks@8.30.1+R", "GLc"), ("gitleaks@8.30.1+R2P", "GLc"),
                          ("betterleaks@1.10.1+R", "BLc"), ("betterleaks@1.10.1+R2P", "BLc")):
        if rep in rvb:
            n[f"w.{WILD_TOOLS[rep]}.recoveredShare"] = pct(
                rvb[rep]["line"]["gained"] / w["tools"][[k for k, v in WILD_TOOLS.items() if v == base_key][0]]["context_misses"], 0)
    for key in ("GLc", "BLc", "KFc"):   # the intro: "restores all but k"
        n[f"w.{key}.notRestored"] = th(int(n[f"w.{key}.restored.n"].replace("{,}", ""))
                                       - int(n[f"w.{key}.restored.k"].replace("{,}", "")))
    for name, key in (("gitleaks@8.30.1+R", "GLcR"), ("gitleaks@8.30.1+R2P", "GLcR2"),
                      ("betterleaks@1.10.1+R2P", "BLcR2"), ("noseyparker@0.24.0", "NP")):
        cause = w["tools"][name]["cause_of_context_misses"]
        # the text: every miss left is due either to the following character or to the text before the value
        assert set(cause) <= {"following_character", "text_before_value", "value_ends_line_lead_restores"}, (name, cause)
        n[f"w.{key}.missBefore"] = th(cause.get("text_before_value", 0) + cause.get("value_ends_line_lead_restores", 0))
    assert n["w.GLcR.missBefore"] == n["w.GLcR2.missBefore"], "text: R2P leaves 'the same' text-before misses as R1P"
    th_rep = w["repair_vs_base"].get("trufflehog@3.100.1+R")
    if th_rep:   # the text says: every value the TruffleHog repair adds ends in a hyphen
        assert set(th_rep["control"]["gained_by"]) == {"hyphen"}, th_rep
    # the text: the one-character edit never costs a detection except to the
    # scanners that require quotes (Trivy, AP) and detect-secrets, where every
    # loss is a quoted value whose closing quote it replaces (checked from the
    # published records); the canonical prefix costs one only for detect-secrets
    quote_dependent = {"trivy@0.77.0", "autopilot@38b2013", "autopilot@current", "detectsecrets@1.5.0"}
    recs = recs if os.path.exists(rp) else None   # the published records, read above
    if recs is not None:   # the text: Trivy's real misses are mostly values not enclosed in quotes
        tv = [r for r in recs if r["outcomes"]["trivy@0.77.0"][:2] == "10"]
        unq = sum(not (r["precede"] == "quote" and r["follow"] == "quote") for r in tv)
        assert len(tv) == w["tools"]["trivy@0.77.0"]["context_misses"]
        n["w.TVc.missUnquoted"], n["w.TVc.missQuoted"] = th(unq), th(len(tv) - unq)
        assert unq > (len(tv) - unq) * 4, "text: most of Trivy's misses are unquoted"
    for name, t in w["tools"].items():
        se = t["intervention_side_effects"]
        assert se["follow_edit_loses_a_line_detection"] == 0 or name in quote_dependent, name
        if recs is not None and name in quote_dependent:
            lost = [r for r in recs if r["outcomes"].get(name, "")[:2] == "11"
                    and r["outcomes"][name][3] == "0" and not r["suppression_directive"]]
            assert len(lost) == se["follow_edit_loses_a_line_detection"], name
            assert all(r["follow"] == "quote" and r["precede"] == "quote" for r in lost), name
        assert se["lead_swap_loses_a_line_detection"] == 0 or name == "detectsecrets@1.5.0", name
    for name, per_cond in w.get("build_vs_release", {}).items():
        n[f"w.buildDiff.{WILD_TOOLS.get(name, name)}"] = th(sum(per_cond.values()))


# ── follow sets (bench_followsets.py) ───────────────────────────────────────
def followsets(n):
    s = load("followsets_summary.json")
    if not s:
        return
    n["fs.types"], n["fs.samples"] = th(s["n_types"]), str(s["samples_per_type"])
    n["fs.followers"], n["fs.files"] = str(s["n_followers"]), th(s["n_files"])
    n["fs.multiFiles"] = th(s["n_multi_files"])
    n["fs.multiVariants"] = str(sum(len(v) for v in s["multi_followers"].values()))

    # closed form (Proposition 1) against the binaries, Gitleaks lineage
    d = s["derive"]
    tot = lambda k: sum(v[k] for v in d.values())  # noqa: E731
    n["fs.cf.configs"] = str(len(d))
    n["fs.cf.n"], n["fs.cf.agree"] = th(tot("n")), th(tot("agree"))
    n["fs.cf.pathsTwo"] = th(tot("agree_paths_i_ii"))
    n["fs.cf.differ"] = th(tot("differ"))
    assert tot("uncompiled") == 0
    shift_rules = sorted({r for v in d.values() for r in v["shift_rules"]})
    n["fs.cf.shiftRules"] = str(len(shift_rules))
    differ_rules = sorted({r for v in d.values() for r in v["differ_rules"]})
    # text: the only disagreement is one sibling rule of the same provider
    assert differ_rules == ["twitter-access-token"] and tot("differ") == 1, differ_rules
    for name, v in d.items():
        k = WILD_TOOLS[name]
        n[f"fs.cf.{k}.n"], n[f"fs.cf.{k}.agree"] = th(v["n"]), th(v["agree"])

    # strategy shapes of the measured follow sets
    for name, counts in s["shapes"].items():
        if name.startswith("_"):
            continue
        k = WILD_TOOLS[name]
        rows = sum(counts.values())
        n[f"fs.shape.{k}.n"] = th(rows)
        for shape, c in counts.items():
            key = shape.replace("_", "")
            n[f"fs.shape.{k}.{key}"] = th(c)
            n[f"fs.shape.{k}.{key}.share"] = pct(c / rows, 0)
    n["fs.shape.undetermined"] = th(len(s["shapes"].get("_undetermined", {})))

    # prediction of real-value outcomes from the follow sets
    # Proposition 2 on real values: R2P's following-character misses
    for name, c in s["r2p_following_character_misses"].items():
        k = WILD_TOOLS[name]
        assert c.get("outside_alphabet", 0) == 0, (name, c)   # text: none outside
        n[f"fs.r2.{k}.inAlpha"] = th(c.get("in_alphabet", 0))
        n[f"fs.r2.{k}.noRule"] = th(c.get("no_table_rule", 0))
    tg = s["targeted"]
    n["fs.tg.rules"], n["fs.tg.files"] = str(tg["n_targets"]), th(tg["n_files"] + tg["n_multi_files"])
    n["fs.pred.configs"] = str(len(s["predict"]))
    bases = ("by_type", "by_rule")
    agg = {b: {"pm": 0, "pmHit": 0, "pd": 0, "pdHit": 0} for b in bases + ("all",)}
    agg_abstain, agg_why = 0, {}
    for name, p in s["predict"].items():
        k = WILD_TOOLS[name]
        c = p["cells"]
        assert all(x.split("/")[0] in bases for x in c), c
        tot = {"pm": 0, "pmHit": 0, "pd": 0, "pdHit": 0, "lead": 0, "follow": 0, "neither": 0}
        for b in bases:
            pm_hit = c.get(f"{b}/pred_miss/obs_miss", 0)
            # text: every value predicted missed is missed, in every
            # configuration, whether predicted by type or by rule
            assert c.get(f"{b}/pred_miss/obs_detect", 0) == 0, (name, b)
            pd_hit = c.get(f"{b}/pred_detect/obs_detect", 0)
            lead = c.get(f"{b}/pred_detect/obs_miss/lead_restores", 0)
            follow = c.get(f"{b}/pred_detect/obs_miss/follow_edit_restores", 0)
            neither = c.get(f"{b}/pred_detect/obs_miss/neither_edit_restores", 0)
            assert not [x for x in c if x.startswith(f"{b}/pred_detect/obs_miss/")
                        and x.split("/")[3] not in ("lead_restores", "follow_edit_restores",
                                                    "neither_edit_restores")]
            pd = pd_hit + lead + follow + neither
            for key, val in (("pm", pm_hit), ("pmHit", pm_hit), ("pd", pd), ("pdHit", pd_hit),
                             ("lead", lead), ("follow", follow), ("neither", neither)):
                tot[key] += val
            if name in FS_CURRENT:
                for key, val in (("pm", pm_hit), ("pmHit", pm_hit), ("pd", pd), ("pdHit", pd_hit)):
                    agg[b][key] += val
                    agg["all"][key] += val
            if b == "by_rule":
                n[f"fs.pred.{k}.rule"] = th(pm_hit + pd)
        pm, pm_hit, pd, pd_hit = tot["pm"], tot["pmHit"], tot["pd"], tot["pdHit"]
        lead, follow, neither = tot["lead"], tot["follow"], tot["neither"]
        abstain = sum(p["no_prediction"].values())
        n[f"fs.pred.{k}.pm"], n[f"fs.pred.{k}.pmHit"] = th(pm), th(pm_hit)
        n[f"fs.pred.{k}.pmWrong"] = th(pm - pm_hit)
        n[f"fs.pred.{k}.pd"], n[f"fs.pred.{k}.pdHit"] = th(pd), th(pd_hit)
        n[f"fs.pred.{k}.pdMiss"] = th(lead + follow + neither)
        n[f"fs.pred.{k}.pdLead"], n[f"fs.pred.{k}.pdFollow"] = th(lead), th(follow)
        n[f"fs.pred.{k}.pdNeither"] = th(neither)
        n[f"fs.pred.{k}.n"], n[f"fs.pred.{k}.abstain"] = th(pm + pd), th(abstain)
        n[f"fs.pred.{k}.acc"] = pct((pm_hit + pd_hit) / (pm + pd)) if pm + pd else "---"
        for why, cnt in p["no_prediction"].items():
            n[f"fs.pred.{k}.why.{why.replace('_', '').replace('/', '.')}"] = th(cnt)
        if name == "trivy@0.77.0":
            assert neither == 0   # text: Trivy's are all lead- or follow-restored
        if name in FS_CURRENT:
            agg_abstain += abstain
            for why, cnt in p["no_prediction"].items():
                agg_why[why] = agg_why.get(why, 0) + cnt
    for b, a in agg.items():
        tag = {"by_type": "type.", "by_rule": "rule.", "all": ""}[b]
        for key, val in a.items():
            n[f"fs.pred.cur.{tag}{key}"] = th(val)
        n[f"fs.pred.cur.{tag}n"] = th(a["pm"] + a["pd"])
        n[f"fs.pred.cur.{tag}pmPrec"] = pct(a["pmHit"] / a["pm"]) if a["pm"] else "---"
        n[f"fs.pred.cur.{tag}pdPrec"] = pct(a["pdHit"] / a["pd"])
        # one-sided 95% upper bound on the share of predicted-missed values
        # that are reported, none having been observed (rule of three)
        if a["pm"]:
            n[f"fs.pred.cur.{tag}pmLower"] = pct(1 - 3 / a["pm"])
    n["fs.pred.cur.abstain"] = th(agg_abstain)
    cur_cov = agg["all"]["pm"] + agg["all"]["pd"] + agg_abstain
    n["fs.pred.cur.covered"] = th(cur_cov)
    n["fs.pred.cur.share"] = pct((agg["all"]["pm"] + agg["all"]["pd"]) / cur_cov, 0)
    n["fs.pred.cur.abstainNoFollow"] = th(sum(v for w, v in agg_why.items()
                                              if w.endswith("no_follow_set")))
    n["fs.pred.cur.abstainContinuation"] = th(sum(v for w, v in agg_why.items()
                                                  if "depends_on_characters_after" in w))
    n["fs.pred.cur.abstainAmbiguous"] = th(sum(v for w, v in agg_why.items()
                                               if w.endswith("ambiguous")))


# the unmodified current releases of the eight scanners with a release
FS_CURRENT = ("gitleaks@8.30.1", "betterleaks@1.10.1", "kingfisher@2.20.0", "trivy@0.77.0",
              "trufflehog@3.100.1", "noseyparker@0.24.0", "secretlint@14.1.0",
              "detectsecrets@1.5.0")


def _rng(n, keys):
    """A range of already-formatted shares, low to high; one value when they
    are all equal, so the text never prints '5.6%--5.6%'."""
    vals = sorted({n[k] for k in keys}, key=lambda v: float(v.replace("\\%", "").replace("{,}", "")))
    return vals[0] if len(vals) == 1 else f"{vals[0]}--{vals[-1]}"


def ranges(n):
    lineage = ("w.GLc", "w.BLc", "w.KFc")
    n["w.lineage.rate"] = _rng(n, [f"{k}.rate" for k in lineage])
    n["w.blkf.rate"] = _rng(n, [f"{k}.rate" for k in lineage[1:]])
    n["w.lineage.restored"] = _rng(n, [f"{k}.restored.share" for k in lineage])
    def num(k):
        return int(n[k].replace("{,}", ""))
    # R2P covers a few more values canonically; the misses add up exactly
    new_cov = num("w.GLcR2.cov") - num("w.GLc.cov")
    assert num("w.GLc.miss") - num("w.rvb.GLcR2.line.gained") + new_cov == num("w.GLcR2.miss")
    n["w.GLcR2.newCov"] = th(new_cov)
    # misses that end the line have no following character to replace
    n["w.GLc.eolMiss"] = th(int(n["w.GLc.miss"].replace("{,}", ""))
                            - int(n["w.GLc.restored.n"].replace("{,}", "")))


def generate():
    n = {}
    for f in (battery, fulltable, realcode, repairs, repairs_current, current, fixtures_and_baseline, wild,
              followsets, ranges):
        f(n)
    lines = ["% Generated by make_numbers.py from results/; do not edit."]
    for k in sorted(n):
        lines.append(f"\\expandafter\\def\\csname nm@{k}\\endcsname{{{n[k]}}}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    text = generate()
    if "--check" in sys.argv:
        current_text = open(OUT).read() if os.path.exists(OUT) else ""
        if current_text != text:
            print("numbers.tex is stale: run make_numbers.py")
            sys.exit(1)
        print("numbers.tex is current")
    else:
        with open(OUT, "w") as fh:
            fh.write(text)
        print(f"wrote {OUT}: {text.count(chr(10)) - 1} numbers")
