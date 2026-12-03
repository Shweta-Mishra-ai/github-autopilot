"""
bench_egret_baseline.py — can a regular-expression test generator find the
terminator defect?

EGRET (Larson and Kirk, ICST 2016) generates strings from a regular
expression and labels each one a match or a non-match by the expression
itself. For every Gitleaks 8.30.1 rule that ends in the shared terminator
group, this runs EGRET on the rule's expression and asks two questions:

  1. Does EGRET generate an input that exposes the defect -- a string the
     rule accepts when followed by a quote, but followed instead by ')', ','
     or '&'? (A string s is such an input when s[:-1] + '"' matches the rule
     and s does not.)
  2. How is that input labelled? EGRET's oracle is the expression, so the
     answer is always "non-match": the rule behaving as written. A test
     suite built from EGRET's output passes on the defective rule.

Boundary-mutation testing differs exactly in (2): its oracle is the
metamorphic relation across contexts, under which the same input is a
failure. Generated strings are EGRET's own; nothing real is involved.

Inputs (env): EGRET_DIR (built EGRET checkout), GL_TABLE (gitleaks 8.30.1
config). Run: python bench_egret_baseline.py > results/egret_baseline.json
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from collections import Counter

TERM = r"""(?:[\x60'"\s;]|\\[nr]|$)"""
AT_ISSUE = (")", ",", "&")


def for_egret(regex):
    """EGRET does not parse inline flags or a tab inside a class. Both occur
    only in the keyword prefix of these rules, never in the secret or the
    terminator, so dropping a leading (?i) and the tab of the keyword-gap
    class changes nothing this baseline asks about."""
    if regex.startswith("(?i)"):
        regex = regex[4:]
    return regex.replace("[ \\t\\w.-]", "[ \\w.-]")


def egret(regex, egret_dir):
    p = subprocess.run([sys.executable, "egret.py", "-r", for_egret(regex)], cwd=egret_dir,
                       capture_output=True, text=True, timeout=120)
    out = p.stdout
    if "Matches:" not in out:
        return None
    body = out[out.index("Matches:"):]
    m_part, _, n_part = body.partition("Non-matches:")
    lines = lambda part: [x for x in part.split("\n")[1:] if x != ""]
    return lines(m_part), lines(n_part)


def main():
    egret_dir, table = os.environ["EGRET_DIR"], os.environ["GL_TABLE"]
    rules = [r for r in tomllib.loads(open(table).read())["rules"]
             if r.get("regex", "").endswith(TERM) and not r["id"].startswith("generic-")]
    per = {}
    failed = []
    for r in rules:
        res = egret(r["regex"], egret_dir)
        try:
            rx = re.compile(r["regex"].replace("\\x60", "`"))
        except re.error:
            rx = None
        if res is None or rx is None:
            failed.append(r["id"])
            continue
        matches, nonmatches = res
        # sanity: the check below uses the rule compiled by Python's re; it is
        # meaningful only if it agrees with EGRET's own labels
        agree = sum(bool(rx.search(m)) for m in matches) + sum(not rx.search(n) for n in nonmatches)
        exposing = Counter()
        for s in nonmatches:
            if s and rx.search(s[:-1] + '"') and not rx.search(s):
                exposing[s[-1]] += 1
        per[r["id"]] = {"matches": len(matches), "non_matches": len(nonmatches), "labels_agreeing": agree,
                        "exposing_non_matches_by_char": dict(exposing)}
    analysed = len(per)
    any_exposing = [k for k, v in per.items() if v["exposing_non_matches_by_char"]]
    at_issue = [k for k, v in per.items()
                if any(c in v["exposing_non_matches_by_char"] for c in AT_ISSUE)]
    return {"design": __doc__.strip().splitlines()[0],
            "egret": "davisjam/egret d3dd50c12290943fd74dc06214bd12011add5e6e",
            "rules_ending_in_group": len(rules), "egret_failed": failed,
            "rules_analysed": analysed,
            "strings_generated": sum(v["matches"] + v["non_matches"] for v in per.values()),
            "labels_agreeing_with_python_re": sum(v["labels_agreeing"] for v in per.values()),
            "rules_with_an_input_exposing_a_rejected_delimiter": len(any_exposing),
            "rules_with_an_input_exposing_paren_comma_or_amp": len(at_issue),
            "label_of_every_such_input": "non-match (the rule's own language)",
            "rules_flagged_by_egret_oracle": 0,
            "per_rule": per}


if __name__ == "__main__":
    print(json.dumps(main(), indent=1))
