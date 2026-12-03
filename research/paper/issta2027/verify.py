"""
verify.py — checks on the ISSTA 2027 manuscript (main.tex) that no reviewer
should have to do by hand.

  1. numbers.tex is exactly what make_numbers.py computes from results/ now.
  2. Every \\nm{key} the text uses is defined there (an undefined key would
     print as a red PENDING marker).
  3. No \\PENDING{...} marker remains (unless --allow-pending).
     Numbers awaiting an experiment that is running are declared, with the
     experiment, in awaiting_results.txt: with --allow-pending they are
     noted, not failed; without it they fail like any other. Any undefined
     number not declared there fails either way, and a declared number that
     is now defined fails too, so the list cannot outlive the experiment.
  4. Digits typed into the prose are listed for review: a result belongs in
     \\nm{}, and this list is how one that slipped past is found. Versions,
     years, section numbers and the like are expected; anything else is
     checked by hand.

Run: python verify.py [--allow-pending] [--list-digits]
"""
from __future__ import annotations

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_numbers  # noqa: E402

TEX = os.path.join(HERE, "main.tex")
AWAITING = os.path.join(HERE, "awaiting_results.txt")


def awaiting_keys():
    """{key: experiment} from awaiting_results.txt (`key  # experiment`)."""
    out = {}
    if os.path.exists(AWAITING):
        for line in open(AWAITING):
            key, _, why = line.partition("#")
            if key.strip():
                out[key.strip()] = why.strip()
    return out


def defined_keys(numbers_tex):
    return set(re.findall(r"\\csname nm@(.+?)\\endcsname", numbers_tex))


def main(allow_pending, list_digits):
    ok = True
    generated = make_numbers.generate()
    with open(make_numbers.OUT) as fh:
        current = fh.read()
    if generated != current:
        print("FAIL numbers.tex is stale: run make_numbers.py")
        ok = False
    keys = defined_keys(generated)
    with open(TEX) as fh:
        tex = fh.read()
    body = tex[tex.index("\\begin{document}"):]
    used = re.findall(r"\\nm\{([^}]*)\}", body)
    undefined = sorted(set(used) - keys)
    awaiting = awaiting_keys()
    for k in sorted(set(awaiting) & keys):
        print(f"FAIL {k} is defined now: remove it from awaiting_results.txt")
        ok = False
    for k in sorted(set(awaiting) - set(used)):
        print(f"FAIL {k} is in awaiting_results.txt but not used in the text")
        ok = False
    declared = [k for k in undefined if k in awaiting]
    undefined = [k for k in undefined if k not in awaiting]
    for k in declared:
        print(f"{'note' if allow_pending else 'FAIL'} awaiting results: \\nm{{{k}}} ({awaiting[k]})")
    ok &= allow_pending or not declared
    for k in undefined:
        print(f"FAIL undefined number: \\nm{{{k}}}")
    ok &= not undefined
    pending = re.findall(r"\\PENDING\{([^}]*)\}", body)
    for p in pending:
        print(f"{'note' if allow_pending else 'FAIL'} pending: {p}")
    ok &= allow_pending or not pending
    print(f"{len(undefined)} undefined numbers" if undefined else
          f"{len(used)} numbers used ({len(set(used))} distinct): all from results/"
          + (f" except {len(declared)} awaiting results" if declared else ""))
    if list_digits:
        prose = re.sub(r"\\(nm|ref|label|cite|citep|citet|url|input|includegraphics)\{[^}]*\}", "", body)
        prose = re.sub(r"\\verb(.).*?\1", "", prose)
        prose = re.sub(r"\\begin\{(CCSXML|lstlisting)\}.*?\\end\{\1\}", "", prose, flags=re.S)
        for i, line in enumerate(prose.splitlines(), 1):
            if line.lstrip().startswith("%"):
                continue
            for m in re.finditer(r"(?<![\\\w])\d[\d.,{}]*", line):
                print(f"digit  {m.group(0):>12}  {line.strip()[:110]}")
    return ok


if __name__ == "__main__":
    sys.exit(0 if main("--allow-pending" in sys.argv, "--list-digits" in sys.argv) else 1)
