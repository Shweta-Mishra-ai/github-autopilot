"""
bench_followsets.py -- the follow set of every rule, measured on the real binaries.

For a credential type t and a scanner S, the follow set F_S(t) is the set of
characters c such that S's rule for t still reports a credential v of t in the
canonical line with the closing quote replaced by c:

    <key> = "<v><c>          (c = "" is the end of the line)

Everything else is held fixed: the key, the opening quote, the value. The
canonical line itself is the case c = '"'. A type counts as covered by S when
S reports it there; F is defined only for covered (type, sample) pairs.

The battery's seeded types, generator and label-matching oracle are reused
unchanged, and every scanner configuration of the real-value study is run as
a binary, so the follow sets carry no regex-translation error. Results hold
follow sets and the class of each sample's last character, never a value.

Stages:  build | scan [names...] | analyse > $FOLLOW_ROOT/followsets.json
         | derive > derive.json | shapes > shapes.json
         | predict OCCURRENCES.jsonl.gz MULTI/followsets.json > predict.json
         | summary MULTI_ROOT OCCURRENCES > results/followsets_summary.json | clean
Batteries: FOLLOW_SET unset (one following character) or 'multi' (a backslash
         or '%' and what follows it), each under its own FOLLOW_ROOT.
Root:    FOLLOW_ROOT (default /home/user/rw/followsets)
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bench_multitool as bm  # noqa: E402
import bench_wild_literals as wl  # noqa: E402

ROOT = os.environ.get("FOLLOW_ROOT", "/home/user/rw/followsets")
SAMPLES_PER_TYPE = 3
# printable ASCII, the two blanks, two non-ASCII letters, and the end of line
CHARS = [chr(c) for c in range(0x21, 0x7F)] + [" ", "\t", "é", "日", ""]
# Some endings read two characters (Gitleaks 8.30.1's \\[nr], Betterleaks'
# \\?['"`]), so after a backslash the next character decides; and scanners
# that decode percent-encoding (Gitleaks 8.30.1 by default) read '%3D' as '='.
# For these two followers the multi-character battery (FOLLOW_SET=multi, its
# own FOLLOW_ROOT) measures every listed continuation, and a prediction is made
# only when all of them agree.
MULTI = {"\\": ["\\" + c for c in "\"'`nr\\ "] + ["\\"],
         "%": ["%3D", "%22", "%27", "%2C", "%26", "%20", "%2F", "%"]}
if os.environ.get("FOLLOW_SET") == "multi":
    CHARS = [x for v in MULTI.values() for x in v] + ['"']   # '"': canonical, for coverage


def _jload(path):
    with open(path) as fh:
        return json.load(fh)


def _jdump(obj, path):
    with open(path, "w") as fh:
        json.dump(obj, fh)


def _occurrences(path):
    import gzip
    with gzip.open(path, "rt") as fh:
        for line in fh:
            yield json.loads(line)


def _tload(path):
    import tomllib
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def _p(*parts):
    return os.path.join(ROOT, *parts)


def char_name(c):
    return {"": "EOL", " ": "SP", "\t": "TAB"}.get(c, c)


def line_for(key, value, c):
    return f'{key} = "{value}{c}'


def battery_types():
    """The battery's label-matched, provider-named types, generated exactly as
    the battery generates them (seeded, same call order)."""
    per_type = _jload(wl.MULTITOOL)["per_type"]
    types = [t for t in wl.all_types() if t["id"] in per_type
             and per_type[t["id"]]["provider"] != "generic"]
    random.seed(bm.SEED + 11)
    out = []
    for t in types:
        got = bm.sample(t)[0][:SAMPLES_PER_TYPE]
        if got:
            out.append((t["id"], got))
    return out


def stage_build():
    shutil.rmtree(_p("tree"), ignore_errors=True)
    os.makedirs(_p("tree"))
    index, n = [], 0
    for tid, samples in battery_types():
        for si, (key, v) in enumerate(samples):
            for ci, c in enumerate(CHARS):
                n += 1
                sid = f"s{n:07d}"
                with open(_p("tree", f"{sid}.txt"), "w", newline="") as fh:
                    fh.write(line_for(key, v, c) + "\n")
                index.append([sid, tid, si, ci])
            # the sample's last character, as a class: what a word boundary sees
            index.append(["last", tid, si, wl.follow_class(v[-1])])
    _jdump(index, _p("index.json"))
    print(f"built {n} files", file=sys.stderr)


def stage_scan(only=None):
    os.makedirs(_p("scans"), exist_ok=True)
    for name, (kind, run) in wl.tool_configs().items():
        if only and name not in only:
            continue
        out = _p("scans", f"{name}.json")
        if os.path.exists(out):
            print(f"{name}: cached", file=sys.stderr)
            continue
        t0 = time.perf_counter()
        found = run(_p("tree"), "control")
        _jdump({"kind": kind, "found": {s: sorted(r) for s, r in found.items() if r},
                "wall_s": round(time.perf_counter() - t0, 1)}, out)
        print(f"{name}: {len(found)} files with findings "
              f"({time.perf_counter() - t0:.0f}s)", file=sys.stderr)


def stage_analyse():
    index = _jload(_p("index.json"))
    last = {(tid, si): cls for tag, tid, si, cls in index if tag == "last"}
    cells = [(sid, tid, si, ci) for sid, tid, si, ci in index if sid != "last"]
    quote_i = CHARS.index('"')
    out = {"design": __doc__.strip().splitlines()[0], "chars": [char_name(c) for c in CHARS],
           "samples_per_type": SAMPLES_PER_TYPE, "scanners": {}}
    for f in sorted(os.listdir(_p("scans"))):
        name = f[:-5]
        res = _jload(_p("scans", f))
        kind, found = res["kind"], res["found"]
        acc = {}
        for sid, tid, si, ci in cells:
            ok = wl.detected({"types": [tid]}, kind, found.get(sid, []))
            acc.setdefault((tid, si), [False] * len(CHARS))[ci] = ok
        per_type = {}
        for (tid, si), row in sorted(acc.items()):
            if not row[quote_i]:
                continue  # not covered in the canonical line
            per_type.setdefault(tid, []).append(
                {"si": si, "last": last[(tid, si)],
                 "F": "".join("1" if a else "0" for a in row)})
        out["scanners"][name] = {"covered_types": len(per_type), "per_type": per_type,
                                 "wall_s": res.get("wall_s")}
    json.dump(out, sys.stdout, indent=None, sort_keys=True)
    sys.stdout.write("\n")


# ── closed form for the Gitleaks lineage ──────────────────────────────────
# A rule  P(S)E  (P: what precedes the secret, S: the first capture group,
# E: the text after it) reports v in  <key> = "v<c>\n  in one of two ways:
#   (i)  S matches v and E matches at c                 -> c in T(E)
#   (ii) S matches v·c (c continues the secret) and E matches at the line break
# so  F(r, v) = T(E) ∪ {c : v·c ∈ L(S)}  when E admits the line break, and T(E)
# otherwise. T(E) depends on the rule alone, never on v. The derivation
# reads E and S from the table each binary was run with.

TABLES = {
    "gitleaks@8.21.2": "/home/user/rw/src/gitleaks.toml",
    "gitleaks@8.30.1": "/home/user/rw/src/tables/gitleaks-8.30.1.toml",
    "betterleaks@1.10.1": "/home/user/rw/src/tables/betterleaks-1.10.1.toml",
    "gitleaks@8.21.2+R1P": "GL_R1P_CONFIG",
    "gitleaks@8.30.1+R": "GL830_R_CONFIG",
    "betterleaks@1.10.1+R": "BL_R_CONFIG",
    "gitleaks@8.30.1+R2P": "GL830_R2P_CONFIG",
    "betterleaks@1.10.1+R2P": "BL_R2P_CONFIG",
}
_GO_CLASS = {"w": "A-Za-z0-9_", "d": "0-9", "s": " \\t\\n\\f\\r"}


def go_to_py(p):
    """A Go (RE2) fragment as a Python pattern with Go's semantics for the
    constructs these tables use: ASCII \\w \\d \\s (\\s includes the line
    break), '$' as the end of the text, and inline flags lifted to the front."""
    out, i, incls, flags = [], 0, False, set()
    while i < len(p):
        ch = p[i]
        if ch == "\\" and i + 1 < len(p):
            esc = p[i + 1]
            if esc in _GO_CLASS:
                out.append(_GO_CLASS[esc] if incls else f"[{_GO_CLASS[esc]}]")
            elif esc == "z":
                out.append(r"\Z")
            else:
                out.append(p[i:i + 2])
            i += 2
            continue
        if incls:
            if ch == "[" and p[i + 1:i + 2] == ":":
                raise re.error("POSIX class")      # not used by these tables
            if ch == "]":
                incls = False
            out.append(ch)
        elif ch == "[":
            incls = True
            out.append("[^" if p[i + 1:i + 2] == "^" else "[")
            i += 2 if p[i + 1:i + 2] == "^" else 1
            if p[i:i + 1] == "]":          # a leading ']' is literal
                out.append(r"\]")
                i += 1
            continue
        elif ch == "$":
            out.append(r"\Z")
        elif p.startswith("(?", i) and (m := re.match(r"\(\?([imsU]+)\)", p[i:])):
            flags |= set(m.group(1)) - {"U"}
            i += m.end()
            continue
        else:
            out.append(ch)
        i += 1
    return ("(?" + "".join(sorted(flags)) + ")" if flags else "") + "".join(out)


def _rule_parts(regex):
    """(S, E): the first capture group's body and the text after it. Without
    a capture group the whole match is the secret, and trailing anchors
    (\\b, $) are its ending."""
    import bench_gitleaks_fulltable as gl
    span = gl._first_capture(regex)
    if span is None:
        m = re.search(r"(?:\\b|\$)+$", regex)
        return (regex[:m.start()], m.group(0)) if m else (regex, "")
    a, b = span
    inner = regex[a + 1:b - 1]
    if inner.startswith("?P<"):
        inner = inner[inner.index(">") + 1:]
    head = re.match(r"\(\?[a-zA-Z]+\)", regex)
    lead_flags = head.group(0) if head else ""
    return lead_flags + inner, regex[b:]


def derived_follow(regex, value, key=None):
    """F(r, v) from the rule text, as a bit string over CHARS, and the
    characters only path (iii) explains; None when the rule cannot be
    compiled in Python (reported, never guessed).

    (i)   T_v(E): E matches after v, seeing v's last character (a \\b does)
    (ii)  absorbed: v·c is in L(S) and E matches after it, at the line break
    (iii) shifted: with `key`, the whole rule matches the line with a secret
          other than v and v·c -- its leading part consumed v's first
          character and S re-aligned one position later."""
    s, e = _rule_parts(regex)
    try:
        # re.ASCII: RE2's \b and \w are ASCII-only, as Go's are
        ers = re.compile(go_to_py(e), re.ASCII) if e else None
        srx = re.compile(go_to_py(s), re.ASCII)
        full = re.compile(go_to_py(regex), re.ASCII) if key is not None else None
    except re.error:
        return None
    def end_ok(text, pos):
        return True if ers is None else bool(ers.match(text, pos))
    bits, shifted = [], []
    for c in CHARS:
        line = value + c + "\n"
        direct = end_ok(line, len(value))
        absorbed = bool(c) and bool(srx.fullmatch(value + c)) and end_ok(line, len(value) + 1)
        shift = False
        if full is not None and not (direct or absorbed):
            for m in full.finditer(f'{key} = "{value}{c}\n'):
                g = m.group(1) if full.groups else m.group(0)
                if g not in (value, value + c):
                    shift = True
                    break
        bits.append("1" if direct or absorbed or shift else "0")
        shifted.append(shift)
    return "".join(bits), sum(shifted)


def ending_set(regex):
    """T(E) over CHARS, the part of F that no value can change."""
    _s, e = _rule_parts(regex)
    ers = re.compile(go_to_py(e)) if e else None
    return "".join("1" if (ers is None or ers.match((c or "") + "\n")) else "0"
                   for c in CHARS)


def stage_derive():
    """Compare every measured F of a Gitleaks-lineage configuration with the
    closed form. Values are regenerated (seeded) only in memory."""
    measured = _jload(_p("followsets.json"))["scanners"]
    samples = dict(battery_types())
    out = {}
    for name, src in TABLES.items():
        path = os.environ.get(src, src)
        if name not in measured or not os.path.exists(path):
            continue
        rules = {r["id"]: r.get("regex") for r in _tload(path)["rules"]}
        agree2 = agree = differ = uncompiled = no_rule = shifted_pairs = 0
        diffs, differ_rules, shift_rules = {}, set(), set()
        for tid, rows in measured[name]["per_type"].items():
            rid = tid.split(":", 1)[1]
            if not tid.startswith("GL:") or not rules.get(rid):
                no_rule += len(rows)
                continue
            for row in rows:
                key, value = samples[tid][row["si"]]
                two = derived_follow(rules[rid], value)
                three = derived_follow(rules[rid], value, key)
                if two is None or three is None:
                    uncompiled += 1
                    continue
                agree2 += two[0] == row["F"]
                if three[1]:
                    shifted_pairs += 1
                    shift_rules.add(rid)
                if three[0] == row["F"]:
                    agree += 1
                    continue
                differ += 1
                differ_rules.add(rid)
                for ci, (x, y) in enumerate(zip(three[0], row["F"], strict=True)):
                    if x != y:
                        k = f"{char_name(CHARS[ci])}:{'derived' if x == '1' else 'measured'}_only"
                        diffs[k] = diffs.get(k, 0) + 1
        out[name] = {"n": agree + differ, "agree": agree, "agree_paths_i_ii": agree2,
                     "differ": differ, "differ_rules": sorted(differ_rules),
                     "shifted_pairs": shifted_pairs, "shift_rules": sorted(shift_rules),
                     "uncompiled": uncompiled, "not_a_table_rule": no_rule,
                     "char_differences": dict(sorted(diffs.items(), key=lambda kv: -kv[1]))}
    json.dump(out, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")


# ── strategy shapes, for scanners without a Gitleaks table ────────────────
# Each closed form is F = core ∪ absorbed, where absorbed = {c : v·c is still
# a credential of the type} (the secret group swallows c and ends at the line
# break). The cores, with EOL in the last position of CHARS:
#   word boundary   c ∈ core  iff  word(c) ≠ word(last(v))  (EOL: non-word)
#   complement      c ∈ core  iff  c is outside the type's alphabet, or EOL
#   quotes          core = { ' " ` } ∩ F, and no other character
#   none            core = every character (the rule does not look past v)
# A measured F is classified by the first form it equals exactly, else 'other'.

def _word(c):
    return bool(c) and (c.isascii() and (c.isalnum() or c == "_"))


def _absorbed_worker(items, conn):
    # Connection.send writes synchronously; an mp.Queue would hand the result
    # to a feeder thread that cannot run while the next match holds the GIL
    # inside the regex engine, so a finished item would look unfinished.
    for key, secret_py, value in items:
        try:
            srx = re.compile(secret_py)
            res = sorted(i for i, c in enumerate(CHARS) if c and srx.fullmatch(value + c))
        except re.error:
            res = "uncompiled"
        conn.send((key, res))
    conn.close()


def absorbed_sets(items, timeout=10.0):
    """{key: sorted indices c with value·c in L(secret)} for (key, secret,
    value) items. Python's re can backtrack catastrophically on some generated
    patterns and cannot be interrupted, so the matching runs in a child
    process that is killed and restarted past an item that takes longer than
    `timeout`; such an item is recorded as 'timeout', never guessed."""
    import multiprocessing as mp
    out, pending = {}, list(items)
    while pending:
        recv, send = mp.Pipe(duplex=False)
        proc = mp.Process(target=_absorbed_worker, args=(pending, send), daemon=True)
        proc.start()
        send.close()
        for it in pending:
            if not recv.poll(timeout):
                out[it[0]] = "timeout"   # the item being matched when time ran out
                proc.kill()
                break
            key, res = recv.recv()
            assert key == it[0]
            out[key] = res
        proc.join()
        recv.close()
        pending = [it for it in pending if it[0] not in out]
    return out


def shape_of(F, value, absorbed, alpha):
    if isinstance(absorbed, str):
        return absorbed          # 'uncompiled' or 'timeout'
    absorbed = set(absorbed)
    bits = {i for i, b in enumerate(F) if b == "1"}
    allc = set(range(len(CHARS)))
    last_word = _word(value[-1])
    wb = {i for i, c in enumerate(CHARS) if _word(c) != last_word}
    # absorbed characters end the match at the line break, a word boundary
    # only after a word character
    forms = {
        "none": allc,
        "word_boundary": wb | {i for i in absorbed if _word(CHARS[i])},
        "complement": ({i for i, c in enumerate(CHARS) if not c or c not in alpha}
                       | absorbed) if alpha else None,
    }
    for name, form in forms.items():
        if form is not None and bits == form:
            return name
    quotes = {CHARS.index(q) for q in "'\"`" if q in CHARS}
    if bits and bits <= quotes | absorbed:
        return "quotes"
    return "other"


def stage_shapes():
    sys.path.insert(0, os.path.join(HERE, "..", "repair"))
    import repair_gitleaks as rg
    measured = _jload(_p("followsets.json"))["scanners"]
    samples = dict(battery_types())
    secrets = {t["id"]: t["secret"] for t in wl.all_types()}
    needed = sorted({(tid, row["si"]) for m in measured.values()
                     for tid, rows in m["per_type"].items() for row in rows})
    absorbed = absorbed_sets([(f"{tid}#{si}", secrets[tid], samples[tid][si][1])
                              for tid, si in needed])
    alphas = {}
    for tid, _si in needed:
        sec = secrets[tid]
        try:
            alphas[tid] = rg.alphabet(sec, sec.startswith("(?i)"))
        except Exception:           # a pattern the Go-syntax walker cannot read
            alphas[tid] = None
    out = {"_undetermined": {k: v for k, v in absorbed.items() if isinstance(v, str)}}
    for name, m in measured.items():
        counts = {}
        for tid, rows in m["per_type"].items():
            for row in rows:
                s = shape_of(row["F"], samples[tid][row["si"]][1],
                             absorbed[f"{tid}#{row['si']}"], alphas[tid])
                counts[s] = counts.get(s, 0) + 1
        out[name] = dict(sorted(counts.items(), key=lambda kv: -kv[1]))
    json.dump(out, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")


# ── prediction of the real-value outcomes ─────────────────────────────────
# Each real occurrence records the class of the character after its value
# (bench_wild_literals.follow_class) and whether the value ends in '-'. The
# follow sets predict, before looking at the real line, whether the scanner
# reports a covered value in it; a value predicted reported but missed must
# owe the miss to the text before it, which the lead intervention tests.

CLASS_CHARS = {"EOL": [""], "quote": ["'", '"', "`"], "whitespace": [" ", "\t"]}


def class_bits(cls):
    chars = CLASS_CHARS.get(cls, [cls])
    if not all(c in CHARS for c in chars):
        return None
    return [CHARS.index(c) for c in chars]


def predict_one(rows, follow, ends_in_hyphen, bs_rows=None):
    """'detect', 'miss', or why no prediction is made. A backslash or '%' is
    predicted from the multi-character battery: only when every variant agrees."""
    if follow in MULTI:
        if bs_rows is None:
            return "no_multi_character_battery"
        flat = [x for v in MULTI.values() for x in v]
        rows, idx = bs_rows, [flat.index(x) for x in MULTI[follow]]
    else:
        idx = class_bits(follow)
    if not rows:
        return "no_follow_set"
    same_end = [r for r in rows if (r["last"] == "-") == ends_in_hyphen]
    if not same_end:
        return "no_sample_with_same_ending"
    if idx is None:
        return "unmapped_character"
    votes = {r["F"][i] for r in same_end for i in idx}
    if len(votes) > 1:
        return ("depends_on_characters_after_" + {"\\": "backslash", "%": "percent"}[follow]
                if follow in MULTI else "ambiguous")
    return "detect" if votes == {"1"} else "miss"


def stage_predict(occ_path, bs_path=None):
    measured = _jload(_p("followsets.json"))["scanners"]
    bs = _jload(bs_path)["scanners"] if bs_path else {}
    out = {}
    for name, m in measured.items():
        cells, why = {}, {}
        for o in _occurrences(occ_path):
            res = o["outcomes"].get(name)
            if not res or res[0] != "1":
                continue                    # not covered in the canonical line
            rows = [r for t in o["types"] for r in m["per_type"].get(t, [])]
            bs_rows = ([r for t in o["types"] for r in bs[name]["per_type"].get(t, [])]
                       if name in bs else None)
            p = predict_one(rows, o["follow"], o["ends_in_hyphen"], bs_rows)
            if p not in ("detect", "miss"):
                why[p] = why.get(p, 0) + 1
                continue
            observed = "detect" if res[1] == "1" else "miss"
            key = f"pred_{p}/obs_{observed}"
            if p == "detect" and observed == "miss":
                # what the paired interventions show (positions: control,
                # line, file, follow, lead); '-' is no follow file (EOL)
                key += ("/lead_restores" if res[4] == "1" else
                        "/follow_edit_restores" if res[3] == "1" else
                        "/neither_edit_restores")
            cells[key] = cells.get(key, 0) + 1
        out[name] = {"cells": dict(sorted(cells.items())), "no_prediction": why}
    json.dump(out, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")


def _table_rule_id(type_id):
    """A battery type's rule in a Gitleaks-lineage table: GL:<id>, or a
    Kingfisher type imported from Betterleaks, KF:betterleaks.<id>[.<n>]."""
    src, rid = type_id.split(":", 1)
    if src == "KF" and rid.startswith("betterleaks."):
        return re.sub(r"\.\d+$", "", rid[len("betterleaks."):])
    return rid if src == "GL" else None


def r2p_alphabet_check(occ_path):
    """Proposition 2 on real values: for each R2P configuration, the misses
    the following character causes (the follow edit restores them), and
    whether that character lies in the alphabet of the rule's secret group."""
    sys.path.insert(0, os.path.join(HERE, "..", "repair"))
    import repair_gitleaks as rg
    originals = {"gitleaks@8.30.1+R2P": TABLES["gitleaks@8.30.1"],
                 "betterleaks@1.10.1+R2P": TABLES["betterleaks@1.10.1"]}
    out = {}
    for name, table in originals.items():
        rules = {r["id"]: r.get("regex") for r in _tload(table)["rules"]}
        counts = {}
        for o in _occurrences(occ_path):
            res = o["outcomes"][name]
            if res[:2] != "10" or res[3] != "1":
                continue
            verdicts = set()
            for t in o["types"]:
                rid = _table_rule_id(t)
                if rid and rules.get(rid):
                    rx = rules[rid]
                    alpha = rg.alphabet(rg.secret_of(rx), rx.startswith("(?i)"))
                    verdicts.add(o["follow"] in alpha)
            k = ("no_table_rule" if not verdicts else
                 "in_alphabet" if True in verdicts else "outside_alphabet")
            counts[k] = counts.get(k, 0) + 1
        out[name] = counts
    return out


def stage_summary(multi_root, occ_path):
    """One value-free summary for the paper: battery sizes, the closed-form
    check, the strategy shapes and the prediction cells."""
    index = _jload(_p("index.json"))
    cells = [r for r in index if r[0] != "last"]
    m_index = _jload(os.path.join(multi_root, "index.json"))
    out = {
        "n_types": len({r[1] for r in cells}),
        "samples_per_type": SAMPLES_PER_TYPE,
        "n_followers": len(CHARS),
        "n_files": len(cells),
        "n_multi_files": sum(1 for r in m_index if r[0] != "last"),
        "multi_followers": MULTI,
        "derive": _jload(_p("derive.json")),
        "shapes": _jload(_p("shapes.json")),
        "predict": _jload(_p("predict.json")),
        "r2p_following_character_misses": r2p_alphabet_check(occ_path),
        "covered_types": {k: v["covered_types"] for k, v in
                          _jload(_p("followsets.json"))["scanners"].items()},
    }
    json.dump(out, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")


def stage_clean():
    shutil.rmtree(_p("tree"), ignore_errors=True)


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else ""
    {"build": stage_build, "scan": lambda: stage_scan(sys.argv[2:] or None),
     "analyse": stage_analyse, "derive": stage_derive, "shapes": stage_shapes,
     "predict": lambda: stage_predict(*sys.argv[2:4]),
     "summary": lambda: stage_summary(*sys.argv[2:4]), "clean": stage_clean}[stage]()
