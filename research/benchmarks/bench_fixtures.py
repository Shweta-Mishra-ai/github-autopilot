"""
bench_fixtures.py — where the scanners' own tests put a credential.

The paper's premise is that rule tables are tested by example and that the
examples hold the context constant. This measures it, from each project's
own test material, for the character after the credential (Gitleaks, Nosey
Parker, Kingfisher) and the credential's last character (TruffleHog):

  Gitleaks 8.30.1   every true-positive example its rule generator validates
                    (6,396 strings, 220 rules), recorded by a two-function
                    patch to cmd/generate/config/utils/validate.go
                    (patches/gitleaks-8.30.1-record-true-positives.patch) and
                    `go run ./cmd/generate/config out.toml` with GL_TP_DUMP
                    set; the secret each rule reports is located in its
                    example and the next character classified. Also the
                    sample templates of utils.GenerateSampleSecrets, active
                    and TODO, read from generate.go.
  Nosey Parker      the `examples:` of every rule in the 0.24.0 rule files,
                    matched by the rule's translated pattern.
  Kingfisher        the examples in `kingfisher-2.20.0 rules list --format json`.
  TruffleHog 3.100.1  for each of the patterns repair_trufflehog.py changes
                    (their final class admits a non-word character), the
                    strings in the detector's unit tests (*_test.go, not the
                    integration tests) that the widened pattern matches, and
                    whether any ends in a non-word character.

Inputs (env): GL_TP_DUMP, GL_SRC (gitleaks source), NP_RULES, KF_RULES_JSON,
TH_SRC (trufflehog 3.100.1 source), TH_REPORT (results/repair/
repair_trufflehog_3.100.1.json). Output: JSON on stdout. The examples are the
projects' own test strings; none is written out.

Run: python bench_fixtures.py > results/fixture_contexts.json
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_multitool as bm  # noqa: E402

# Characters every studied terminator accepts after a secret, and the ones
# the defect is about.
DELIMS_AT_ISSUE = (")", ",", "&")


def follow_class(ch):
    if ch == "":
        return "EOL"
    if ch in "'\"`":
        return "quote"
    if ch in " \t":
        return "whitespace"
    if ch in "\n\r":
        return "newline"
    return ch


def summarise(follow, per_rule):
    tot = sum(follow.values())
    return {"n_examples": tot, "n_rules": len(per_rule),
            "by_following_character": dict(follow.most_common()),
            "before_paren_comma_amp": sum(follow[c] for c in DELIMS_AT_ISSUE),
            "rules_with_an_example_before_paren_comma_amp": sorted(
                r for r, c in per_rule.items() if any(c[d] for d in DELIMS_AT_ISSUE)),
            "share_quote_or_line_end": round(
                sum(follow[c] for c in ("quote", "EOL", "newline")) / tot, 4) if tot else None}


def gitleaks(dump, src):
    follow, per_rule = Counter(), {}
    for line in open(dump):
        r = json.loads(line)
        if not r["secrets"]:
            continue
        s = r["secrets"][0]
        i = r["tp"].find(s)
        if i < 0:
            continue
        c = follow_class(r["tp"][i + len(s):i + len(s) + 1])
        follow[c] += 1
        per_rule.setdefault(r["rule"], Counter())[c] += 1
    out = summarise(follow, per_rule)
    # the sample templates, active and left as TODO
    text = open(os.path.join(src, "cmd/generate/config/utils/generate.go")).read()
    body = text[text.index("func GenerateSampleSecrets"):]
    body = body[:body.index("replacer :=")]
    active = re.findall(r'^\s*"([^"]+)":', body, re.M)
    todo = re.findall(r'^\s*//\s*TODO:\s*"([^"]+)":', body, re.M)
    out["sample_templates"] = {"active": len(active), "todo": todo}
    return out


def rust_rule_examples(rules):
    follow, per_rule, n_rules = Counter(), {}, 0
    for r in rules:
        exs = r.get("examples") or []
        if not exs:
            continue
        full, fl = bm.rust_to_python(r["pattern"])
        rx = re.compile(full, fl | re.ASCII)
        n_rules += 1
        for ex in exs:
            for m in rx.finditer(ex):
                end = m.end(1 if rx.groups else 0)
                c = follow_class(ex[end:end + 1])
                follow[c] += 1
                per_rule.setdefault(r["id"], Counter())[c] += 1
    out = summarise(follow, per_rule)
    out["n_rules_with_examples"] = n_rules
    out["n_rules"] = len(rules)
    return out


def trufflehog(src, report):
    d = json.load(open(report))
    root = os.path.join(src, "pkg", "detectors")
    n_pat = with_nonword = 0
    tokens = Counter()
    for f, changes in d["files"].items():
        tests = [t for t in glob.glob(os.path.join(root, os.path.dirname(f), "*_test.go"))
                 if "integration" not in os.path.basename(t)]
        text = "".join(open(t, encoding="utf-8", errors="ignore").read() for t in tests)
        for ch in changes:
            n_pat += 1
            rx = re.compile(ch["repaired"], re.ASCII)
            nonword = False
            for m in rx.finditer(text):
                s = m.group(1) if rx.groups else m.group(0)
                if not s:
                    continue
                last_word = s[-1].isalnum() or s[-1] == "_"
                tokens["ends_in_word_character" if last_word else "ends_in_non_word_character"] += 1
                nonword |= not last_word
            with_nonword += nonword
    return {"n_patterns_admitting_a_non_word_final_character": n_pat,
            "test_strings_matched": dict(tokens),
            "patterns_with_a_test_string_ending_in_a_non_word_character": with_nonword,
            "patterns_with_none": n_pat - with_nonword}


def main():
    env = os.environ
    np_rules = bm.load_noseyparker_rules(env["NP_RULES"])
    kf_rules = json.load(open(env["KF_RULES_JSON"]))
    return {"design": __doc__.strip().splitlines()[0],
            "gitleaks@8.30.1": gitleaks(env["GL_TP_DUMP"], env["GL_SRC"]),
            "noseyparker@0.24.0": rust_rule_examples(np_rules),
            "kingfisher@2.20.0": rust_rule_examples(kf_rules),
            "trufflehog@3.100.1": trufflehog(env["TH_SRC"], env["TH_REPORT"])}


if __name__ == "__main__":
    print(json.dumps(main(), indent=1))
