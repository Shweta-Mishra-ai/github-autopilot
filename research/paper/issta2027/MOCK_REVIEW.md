# Mock review — what a strict ISSTA reviewer would write

The EMSE submission (three scanners, ten shared types; `paper/main.tex` at
tag `paper/emse-2026-09-01`) was rejected without detailed reviews. This is the
review a strict program-committee member at a top testing venue would write of
it, and of the six-scanner TSE draft that followed. Every point is mapped to
what the ISSTA 2027 version does about it; a point with no fix is said to have
none.

Overall merit of the EMSE version as submitted: **weak reject**.

## Summary of the submission

The paper proposes boundary-mutation testing: credentials are generated from a
secret scanner's own regular expressions, embedded in a battery of source
contexts, and judged by whether the rule that should fire does. Applied to the
author's own 43-rule scanner, Gitleaks and TruffleHog, it finds a hyphen-ending
defect in two tools and a terminator-allowlist defect in Gitleaks, repairs
them, and compares the tools' coverage on generated types.

## Strengths

- The metamorphic framing is clean, and the rule-level oracle (own rule fired,
  another rule fired, only a fallback fired, nothing fired) is a real
  improvement over tool-level detection metrics; it is what exposes a
  severity downgrade that a binary metric scores as a detection.
- Defects are traced to the regular-expression construct that causes them,
  not reported as aggregate accuracy.
- Reproducibility is exceptional: pinned binaries, pinned corpora, seeded
  generation, and a verifier that re-derives every number.
- Results unfavourable to the author's own tool are reported plainly.

## Weaknesses

**W1. Every positive is synthetic (decisive).** All credentials are strings
generated from the rules under test, and validity is syntactic only. The
real-code part found 80 provider-prefixed literals in 9.87 million lines, and
3 of them in a context Gitleaks rejects. Nothing shows that a credential
someone actually wrote is missed because of the reported defects, or how often.
A reviewer cannot distinguish "a real detection gap" from "a property of
strings no provider issues in contexts no one writes".

**W2. The primary subject is the author's own tool, with no user base.** The
deepest analysis (RQ1–RQ2, the metrics, the repair) is spent on a 43-rule
scanner from a hobby project. Calling it an "engineering artefact" does not
change that the paper's centre of gravity is a tool the community does not use,
or that the author wrote it.

**W3. Novelty is under-argued against regular-expression testing.** Generating
test strings from a regular expression, and mutation/metamorphic testing of
regex-based components, have prior work (string generation for regex testing,
mutation-based fault-detecting strings, regex bug studies). The paper positions
itself against secret-detection studies and against mutation/metamorphic
testing in general, but not against regex test generation, which is the
closest line.

**W4. No evidence the defects matter to maintainers.** The upstream reports are
drafts that were never filed. A testing paper reporting defects in widely used
tools is expected to say how many were reported, confirmed and fixed.

**W5. Old versions.** Gitleaks 8.21.2 and TruffleHog 3.82.13 were not the
current releases at submission. "Persists in the current release" is the claim
practitioners need.

**W6. Scope sprawl.** Six research questions, a coverage ranking that is
orthogonal to the method, an operational characterisation of an unrelated bot
in an online resource, and a section on what was not measured. The paper reads
as a technical report of everything that was done.

**W7. Oracle construct validity.** The expected rule is the one fired most often
in the canonical context, and "label-matched" is decided by provider-name
heuristics (equal names, prefixes, a shared five-character prefix). Mistakes in
either would move the counts, and their size is not bounded.

**W8. The marginal-probability analysis assumes a uniform final character.**
Real token formats are not uniform at their end (checksummed tails, base64
padding, encoded signatures). The "1 in 64" figures are model outputs, not
measurements.

**W9. Exposure is measured on a proxy.** "Credential-shaped tokens" are not
credentials; the 28.9% figure says where token-like strings sit, not where
credentials do.

## Minor

- BR/RLP/SP are defined for all tools but SP is computable for one.
- The abstract carries numbers from four experiments; it should carry the claim.
- "Shared lineage" (Kingfisher) and the six-tool comparison appear only in the
  TSE draft, which fixes some of the above but adds length.

## What the ISSTA 2027 version does about each point

| Point | Response | Where |
|---|---|---|
| W1 | **A metamorphic test on real values**: thousands of provider-format literals from public code (code search, commit-pinned, blob-hash verified); each scanned in its real line and in the battery's canonical line, so a miss in situ with a detection in the control is caused by the context, on a value someone wrote. | `benchmarks/bench_wild_literals.py`, new RQ |
| W2 | Six scanners, five widely used; the author's scanner is one of six, anonymised for review, and no RQ is specific to it. | Study design |
| W3 | Related work on regex test generation and regex bugs added and positioned: the delta is the rule-level oracle over a rule *table*, context as the treatment, and inheritance across tools. Every new reference verified before citing. | Related work |
| W4 | **Needs the author**: file the four upstream drafts (`upstream/`) before submission, and report their status. Without it, this weakness stands. | Author action |
| W5 | Current releases measured (Gitleaks 8.30.1, TruffleHog 3.100.1, Kingfisher 2.20.0, Betterleaks 1.10.1), in the real-value study and the reproducer matrix. | RQ on current releases |
| W6 | Four RQs; the coverage ranking shrinks to a paragraph; the bot's operational data and LLM layer leave the paper. | Whole paper |
| W7 | The real-value study is paired: both conditions use the same oracle, so an oracle error shifts both and cannot create a context effect. | Threats |
| W8 | The final-character distribution is measured on real literals instead of assumed. | Real-value study |
| W9 | Replaced by literals of real provider formats, by following character. | Real-value study |
| Repro | The published six-scanner battery was re-executed from scratch in a fresh environment on 2026-12-02 and reproduced every number (wall times aside). | Data availability |
