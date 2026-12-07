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
| W1 | **A paired metamorphic test on real values**: provider-format literals from public code (code search by prefix, commit-pinned, blob-hash verified), each scanned in the battery's canonical line and in its real line. Two one-change interventions (only the character after the value replaced; only the text before it replaced) attribute every context miss to one side, so the claim is causal, not a correlation between misses and following characters. Reported on all occurrences, outside test/documentation paths, and per distinct value (a documentation example copied into many repositories counts once). | `benchmarks/bench_wild_literals.py`; RQ2 |
| W2 | Six scanners, five widely used; the author's scanner is one of six, anonymised for review, and no RQ is specific to it. | Study design |
| W3 | Positioned against regex test generation (EGRET, MutRex) and regex testing/bug studies (Wang & Stolee 2018; Wang et al. 2022; Davis et al. 2019, two papers): the input is a (credential, context) pair, the oracle needs no specification of the intended language, and the unit is a whole table through a scanner's pipeline. Every reference checked against a bibliographic source before citing. | Related work |
| W4 | **Needs the author**: the four drafts in `upstream/` are updated for the current releases (reproducers re-run on Gitleaks 8.30.1, Betterleaks 1.10.1, Kingfisher 2.20.0, TruffleHog 3.100.1); file them before submission and report their status. Without it, this weakness stands. | Author action; Discussion |
| W5 | The **whole battery** (745,840 files) re-run on the current releases, not only reproducers: the defects persist at the same scale. | RQ3, Table `tab:current` |
| W6 | Four RQs; the coverage ranking is gone from the paper (it stays in the package); the bot's operational data and LLM layer are not in it. | Whole paper |
| W7 | Paired design: both conditions use the same oracle, so an oracle error shifts both and cannot create a context effect. | Method, Threats |
| W8 | The final-character distribution is measured on real values: the share of values ending in `-` among types whose format admits it, with an interval, against the uniform model's 1/64. | RQ2 |
| W9 | The credential-shaped-token proxy is replaced by literals of real provider formats. | RQ2 |
| Repairs | Two repairs per Gitleaks-lineage table: the delimiter allowlist (R1P) and an alphabet complement (R2P), both proven widen-only by test, both checked on the battery, the real values and 9.87M lines of real code (no finding added or removed for Gitleaks 8.30.1 or Betterleaks 1.10.1). TruffleHog's repair checked the same way; its 2-finding difference on real code is the release's own nondeterminism (12-run evidence in the package). | RQ4 |
| Depth | **A model, checked against the binaries.** The follow set of every rule (the characters that may stand after a credential) is measured on every scanner configuration (367,389 + 33,399 one-line files); for the eight Gitleaks-lineage configurations its closed form (three match paths) is derived from each rule's text and agrees on 4,160 of 4,161 cases (the one difference: a sibling rule of the same provider). A proposition shows the alphabet complement (R2P) is the largest non-truncating ending; on real values every R2P following-character miss whose rule is in the table follows an in-alphabet character. Follow sets, measured once on generated values, predict real outcomes: every value predicted missed by a current release is missed (3,255 of 3,255), 99.7% of those predicted reported are reported, and the rest are located by the paired interventions. The prediction abstains, and says so, where decoding or a two-character ending makes later characters decide. | Section 2.1; RQ1; RQ2; RQ4 |
| Repro | The published six-scanner battery was re-executed from scratch on 2026-12-02 and reproduced every number (wall times aside); TruffleHog source builds use the release's own toolchain, read from its build info, and match it file for file. | Data availability |
