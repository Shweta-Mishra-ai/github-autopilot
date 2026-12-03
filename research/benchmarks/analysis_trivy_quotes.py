"""
analysis_trivy_quotes.py — does Trivy's quote-enclosed rule form predict which
of its rules the battery defeats in unquoted contexts?

Trivy 0.77.0's keyword rules end `['\\"](?P<secret>...)['\\"]`: the credential
must sit between quotes. For every label-matched battery type, the expected
rule's expression (pkg/fanal/secret/builtin-rules.go at v0.77.0, TRIVY_RULES)
is classified as quote-enclosed or not, and set against whether the unquoted
context defeats the type entirely.

Run: python analysis_trivy_quotes.py > results/trivy_quote_enclosure.json
"""
import json
import os
import sys

RES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "results")


def regex_of(src, rid):
    i = src.find(f'"{rid}"')
    j = src.find("Regex:", i)
    return src[j:src.find("\n", j)]


def main():
    src = open(os.environ["TRIVY_RULES"]).read()
    t = json.load(open(os.path.join(RES, "multitool_newtools_bench.json")))["tools"]["trivy@0.77.0"]
    rows = {}
    for r in t["per_type"].values():
        if r["label_matched"]:
            rows.setdefault(r["expected_rule"], []).append(r["retention"].get("unquoted") == 0)
    enclosed = {rid: regex_of(src, rid).count("['\\\"]") >= 2 for rid in rows}
    fails = {rid: any(v) for rid, v in rows.items()}
    cell = lambda e, f: sorted(r for r in rows if enclosed[r] == e and fails[r] == f)
    return {"design": __doc__.strip().splitlines()[0],
            "rules": len(rows),
            "enclosed_and_defeated_unquoted": len(cell(True, True)),
            "enclosed_not_defeated": cell(True, False),
            "not_enclosed_and_defeated": cell(False, True),
            "not_enclosed_not_defeated": len(cell(False, False))}


if __name__ == "__main__":
    print(json.dumps(main(), indent=1))
