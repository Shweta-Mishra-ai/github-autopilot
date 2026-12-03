"""
bench_multitool_current.py — the six-scanner battery, unchanged, through the
releases current on 2026-12-02 and through the repairs of them.

WHY THIS EXPERIMENT
  The battery measured Gitleaks 8.21.2, TruffleHog 3.82.13 and Kingfisher
  2.11.1, and the claim that the defects persist in current releases rested on
  a dozen minimal reproducers (upstream/reproduce_matrix.py). This re-runs the
  whole battery -- the same seeded corpus, regenerated -- through:
    gitleaks@8.30.1       and with the R1P repair of its table
    betterleaks@1.10.1    (whose table Kingfisher imports) and with R1P
    trufflehog@3.100.1    the release, a build of its source, and that build
                          with repair_trufflehog.py applied
    kingfisher@2.20.0
  Nosey Parker 0.24.0 and detect-secrets 1.5.0 are still current, and their
  battery results stand as published.

WHAT IS COMPARABLE
  The types are those of the studied tables (bench_multitool.py), so a cell
  here is the same cell as in multitool_bench.json. Types a newer table added
  are not measured: they were never in the battery. The corpus is generated
  by the published, seeded code; its SHA-256 (over file names and contents in
  order) is recorded so a re-run can show it measured the same files.

ORACLE AND ANALYSIS
  bench_multitool.analyse_tool and label_matches, unchanged; Betterleaks uses
  Gitleaks' rule-id scheme and fallback rule (generic-api-key). Prevalence is
  analysis_multitool.prevalence: label-matched types a context defeats
  entirely, with a provider-cluster bootstrap interval.

Run: python bench_multitool_current.py > results/multitool_current_bench.json
     (binaries and repaired tables per metadata/tool_versions_current.txt)
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import shutil
import sys
import tempfile
import time
import tomllib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analysis_multitool as am  # noqa: E402
import bench_gitleaks_fulltable as gl  # noqa: E402
import bench_multitool as bm  # noqa: E402
import bench_threetool_expanded as tt  # noqa: E402
import bench_wild_literals as w  # noqa: E402

logging.disable(logging.CRITICAL)

BIN = os.environ.get("WILD_BIN", os.path.join(gl._ROOT, "bin"))
REPAIRED = os.environ.get("REPAIRED_TABLES", os.path.join(gl._ROOT, "repair"))


def configs():
    """name -> (label scheme, run). Every run returns (findings, unstable)."""
    return {
        "gitleaks@8.30.1": ("gitleaks", lambda d: (w.run_gitleaks(
            d, f"{BIN}/gitleaks-8.30.1", None, "dir"), 0)),
        "gitleaks@8.30.1+R1P": ("gitleaks", lambda d: (w.run_gitleaks(
            d, f"{BIN}/gitleaks-8.30.1", f"{REPAIRED}/gl8301/gitleaks-8.30.R1P.toml", "dir"), 0)),
        "betterleaks@1.10.1": ("gitleaks", lambda d: (w.run_gitleaks(
            d, f"{BIN}/betterleaks-1.10.1", None, "dir"), 0)),
        "betterleaks@1.10.1+R1P": ("gitleaks", lambda d: (w.run_gitleaks(
            d, f"{BIN}/betterleaks-1.10.1", f"{REPAIRED}/bl1101/betterleaks-1.9.R1P.toml", "dir"), 0)),
        "trufflehog@3.100.1": ("trufflehog", lambda d: w.run_trufflehog(
            d, f"{BIN}/trufflehog-3.100.1")),
        "trufflehog@3.100.1-src": ("trufflehog", lambda d: w.run_trufflehog(
            d, f"{BIN}/trufflehog-3.100.1-src")),
        "trufflehog@3.100.1+R": ("trufflehog", lambda d: w.run_trufflehog(
            d, f"{BIN}/trufflehog-3.100.1-rep")),
        "kingfisher@2.20.0": ("kingfisher", lambda d: (w.run_kingfisher(
            d, f"{BIN}/kingfisher-2.20.0")[0], 0)),
        # Scanners added 2026-12-03 (not generators; their own rules are not in
        # the battery's types). Trivy's `examples` allow rule is disabled: it
        # drops any line containing "example", and the URL contexts use
        # example.com (TRIVY_SECRET_CONFIG, written by this harness).
        "trivy@0.77.0": ("trivy", lambda d: (w.run_trivy(
            d, f"{BIN}/trivy-0.77.0", _trivy_config()), 0)),
        "secretlint@14.1.0": ("secretlint", lambda d: (w.run_secretlint(d), 0)),
        # R2P: each provider rule ends where its secret's alphabet ends
        # (repair_gitleaks.py --release-r2), against R1P's added delimiters
        "gitleaks@8.30.1+R2P": ("gitleaks", lambda d: (w.run_gitleaks(
            d, f"{BIN}/gitleaks-8.30.1", f"{REPAIRED}/gl8301r2/gitleaks-8.30.R2P.toml", "dir"), 0)),
        "betterleaks@1.10.1+R2P": ("gitleaks", lambda d: (w.run_gitleaks(
            d, f"{BIN}/betterleaks-1.10.1", f"{REPAIRED}/bl1101r2/betterleaks-1.9.R2P.toml", "dir"), 0)),
    }


def _trivy_config():
    path = os.path.join(tempfile.gettempdir(), "trivy-secret-battery.yaml")
    with open(path, "w") as fh:
        fh.write("disable-allow-rules:\n  - examples\n")
    return path


def corpus_digest(workdir, meta):
    h = hashlib.sha256()
    for sid in sorted(meta):
        with open(os.path.join(workdir, f"{sid}.txt"), "rb") as fh:
            h.update(sid.encode() + b"\0" + fh.read())
    return h.hexdigest()


def compact(rec):
    return {"expected_rule": rec["expected_rule"], "covered": rec["covered"],
            "label_matched": rec["label_matched"],
            # An uncovered type has no cells: there is no expected rule to retain.
            "retention": {c: v["paired_retention"] for c, v in rec.get("cells", {}).items()}}


def main(only=None):
    random.seed(bm.SEED)
    cfg = tomllib.loads(open(gl.GITLEAKS_TOML, "rb").read().decode())
    th_types, _ = tt.types_trufflehog(tt.TRUFFLEHOG_SRC)
    gl_types = [t for t in tt.types_gitleaks(cfg) if t["id"] != f"GL:{gl.GENERIC}"]
    np_types, _ = bm.types_from_rust_rules(
        "NP", bm.load_noseyparker_rules(bm.NOSEYPARKER_RULES), bm._skip_np)
    kf_types, _ = bm.types_from_rust_rules(
        "KF", bm.load_kingfisher_rules(bm.KINGFISHER_RULES), bm._skip_kf)
    types = gl_types + th_types + tt.types_autopilot() + np_types + kf_types
    tmp = tempfile.mkdtemp(prefix="multicur_")
    wd = os.path.join(tmp, "corpus")
    os.mkdir(wd)
    out = {"design": __doc__.strip().splitlines()[0], "seed": bm.SEED}
    try:
        meta, info = bm.build(types, wd)
        out["n_files"] = len(meta)
        out["corpus_sha256"] = corpus_digest(wd, meta)
        tids = sorted({tid for tid, _, _ in meta.values()})
        provider = {t: bm.provider_of_type(t) for t in tids}
        rng = random.Random(am.SEED + 7)
        out["tools"] = {}
        for name, (kind, run) in configs().items():
            if only and name not in only:
                continue
            t0 = time.perf_counter()
            found, unstable = run(wd)
            wall = round(time.perf_counter() - t0, 1)
            findings = {sid: set(found.get(sid, ())) for sid in meta}
            per = bm.analyse_tool(kind, meta, findings)
            for t in tids:
                rec = per[t]
                rec["label_matched"] = bool(rec["covered"] and
                                            bm.label_matches(t, kind, rec["expected_rule"]))
            pt = {t: {"provider": provider[t], name: per[t]} for t in tids}
            out["tools"][name] = {
                "kind": kind, "scan_wall_s": wall, "trufflehog_unstable": unstable,
                "label_matched_total": sum(per[t]["label_matched"] for t in tids),
                "covered_total": sum(per[t]["covered"] for t in tids),
                "defect_prevalence": {c: am.prevalence(pt, name, c, rng) for c in am.BOUNDARY},
                "per_type": {t: compact(per[t]) for t in tids},
            }
            print(f"{name}: {out['tools'][name]['label_matched_total']} label-matched, "
                  f"{wall}s", file=sys.stderr)
            # Partial results survive a later configuration's failure.
            if os.environ.get("PARTIAL_OUT"):
                with open(os.environ["PARTIAL_OUT"], "w") as fh:
                    json.dump(out, fh)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:] or None), indent=1))
