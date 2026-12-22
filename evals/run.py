"""
evals/run.py — run the AI-output eval suite against real providers.

    python -m evals.run                 # all tasks
    python -m evals.run --task fix      # just /fix cases
    python -m evals.run --task review   # just PR-review cases
    python -m evals.run --task gaps     # just test-gap cases
    python -m evals.run --min-pass-rate 0.8

Requires a real GROQ_API_KEY (and optionally GEMINI_API_KEY etc.) — this
deliberately spends provider quota, which is why it is NOT part of pytest.

Exit codes, and they are distinct on purpose:

    0  pass-rate >= --min-pass-rate
    1  the bot answered, and answered worse than the threshold allows
       (judged on the scored cases only, even when others were not scored)
    2  unrunnable — no provider key
    3  the configured model does not exist at the provider
    4  the provider throttled us, or answered unusably, on some cases: every
       scored case passed, but those were never measured
    5  a case raised — a fault in the code or the harness

3 and 4 are separate from 1 because they send a maintainer to opposite ends
of the codebase. The first scheduled run of this suite returned a 0.0 pass rate and
filed an issue saying review quality had regressed; the actual cause was a
404 from Groq for a retired model id, so every case scored zero on "no code
fence" because there was no output at all. Eleven failing cases described a
prompt problem that did not exist.

Design: cases are pushed through the REAL production code paths (cmd_fix,
_review_code with gh_post captured), never through copies of the prompts —
so what we measure is what users get, and prompt edits are automatically
covered. Scoring is deterministic (see scorers.py).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

CASES_DIR = Path(__file__).parent / "cases"


def _real_collaborators():
    """
    The config, confidence gate and logger the PR handler builds, with the
    repository's config file absent.

    These were MagicMocks. A mock gate's verdict is a mock whose
    `auto_apply` is truthy and whose float() is 1.0, so the low-confidence
    demotion the production review applies never ran here — the suite scored
    output users would have seen marked "treat it as a prompt to look". And
    the mock config answered True to every setting, which no repository is.
    """
    from app.core.confidence import ConfidenceGate
    from app.core.config import Config
    from app.core.logger import EventLogger

    cfg = Config({})
    return cfg, ConfidenceGate(cfg), EventLogger("eval", repo="eval/repo")


# Model ids are configuration, and providers retire them. Checking before the
# suite runs costs one cheap request and turns "eleven cases failed, review
# quality has regressed" into one line naming the model that no longer exists.
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"


def configured_models() -> list[str]:
    """
    The Groq model ids this deployment will actually ask for.

    Defaults are imported from the router rather than copied: a preflight that
    validates a different model than the one in use is worse than no preflight,
    because it reports success for a configuration that cannot work.
    """
    from app.ai.router import DEFAULT_FALLBACK_MODEL, DEFAULT_PRIMARY_MODEL

    return [
        os.environ.get("LLM_PRIMARY_MODEL", DEFAULT_PRIMARY_MODEL),
        os.environ.get("LLM_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL),
    ]


def _inventory_block() -> str:
    """What every configured provider serves, and what this deployment would
    pick from it. Never raises: a preflight that dies reporting is worse than
    one that reports nothing."""
    try:
        from app.ai.model_catalog import format_inventory

        return "\n-- provider catalogue --\n" + format_inventory()
    except Exception as exc:  # pragma: no cover - diagnostic only
        return f"\n-- provider catalogue unavailable: {type(exc).__name__} --"


def check_configured_models(key: str) -> tuple[bool, str]:
    """
    (ok, human-readable detail) — does the provider still serve our models?

    Never raises: a diagnostic that fails on its own network call would be
    reporting itself rather than the thing it was asked about. A check that
    cannot be completed returns ok=True with a note, because refusing to run
    the suite over an inconclusive probe would be the worse failure — the
    suite itself is the real measurement.
    """
    import requests

    wanted = configured_models()
    try:
        r = requests.get(GROQ_MODELS_URL, headers={"Authorization": f"Bearer {key}"}, timeout=15)
    except Exception as exc:
        return True, f"NOTE: could not check model ids ({type(exc).__name__}); running anyway."

    if r.status_code == 401:
        return False, (
            "FAIL: the provider rejected GROQ_API_KEY (401). The key is set but not "
            "valid — regenerate it and update the repository secret."
        )
    if r.status_code != 200:
        return True, (
            f"NOTE: model list returned {r.status_code}; could not check ids. Running anyway."
        )

    try:
        available = sorted(m.get("id", "") for m in (r.json().get("data") or []))
    except Exception:
        return True, "NOTE: model list was not readable; running anyway."

    missing = [m for m in wanted if m not in available]
    if not missing:
        # The inventory is printed on success too. Only printing it on failure
        # meant the one moment an operator could see what to switch TO was the
        # moment everything was already broken -- and choosing a replacement is
        # exactly what you want to do calmly, before the id you use is retired.
        return True, f"Model check: {', '.join(wanted)} — all available.\n{_inventory_block()}"

    listing = "\n".join(f"    {m}" for m in available if m)
    if len(missing) == len(wanted):
        return False, (
            f"FAIL: none of the configured models exist at the provider.\n"
            f"  Configured: {', '.join(wanted)}\n"
            f"  Missing:    {', '.join(missing)}\n\n"
            f"This is not a quality regression — every request would 404, so the\n"
            f"suite would score zero on empty output. The live bot is failing the\n"
            f"same way for every AI command right now.\n\n"
            f"Fix: set LLM_PRIMARY_MODEL and LLM_FALLBACK_MODEL to ids the provider\n"
            f"still serves. Currently available:\n{listing}"
        )

    return True, (
        f"WARNING: {', '.join(missing)} no longer exists at the provider, so the\n"
        f"suite is measuring the remaining model only. Update LLM_PRIMARY_MODEL /\n"
        f"LLM_FALLBACK_MODEL. Currently available:\n{listing}"
    )


# The suite fires every case back to back. On a small model that fitted under
# the provider's rate limit; on a larger one it does not — the 2026-08-29 run
# passed all six /fix cases at 1.0, then tripped the limit, opened both circuit
# breakers, and the five review cases received empty output and were scored as
# QUALITY failures. pass_rate 0.545 on a run that never measured review quality
# at all.
#
# Pacing prevents it; the retry survives a burst; and a case still empty after
# that is reported as blocked rather than counted against the score.
#
# 3 seconds was not enough: all four live runs on 2026-11-05 met 2 to 9 Groq
# rate limits (and the fallbacks behind them), on a suite now 25 cases long.
# Ten seconds adds about four minutes to a nightly run with a 30-minute limit.
CASE_DELAY_SECONDS = float(os.environ.get("EVAL_CASE_DELAY_SECONDS", "10"))
THROTTLE_BACKOFF_SECONDS = float(os.environ.get("EVAL_THROTTLE_BACKOFF_SECONDS", "20"))

# Anything shorter than this is not an answer. The providers return an empty
# string when the circuit is open or the request was refused, and the router's
# degraded reply is a short sentence.
_BLOCKED_OUTPUT_CHARS = 40

# The markers below are only evidence of a degraded reply in a SHORT output.
# A real review is long, and one that happens to discuss rate limiting or
# retrying would otherwise be thrown away as "the provider never answered" --
# scoring nothing and reporting infrastructure, which is the exact mistake
# this function exists to prevent. None of the current cases trip it; the
# bound is here so adding a case about retry logic cannot silently blind the
# suite again.
_DEGRADED_REPLY_CHARS = 200
_BLOCKED_MARKERS = (
    "providers down",
    "provider error",
    "rate limit",
    "circuit open",
    "try again",
    "temporarily unavailable",
    # The bot's honest reply when the model answered with something that was
    # not JSON (app.ai.guarded.degraded_comment, reason "unparseable"). It
    # was scored as a /fix quality failure: on 2026-11-05, with Groq
    # rate-limited, two /fix cases "failed" on a reply that says no fix was
    # produced. A fix WITHHELD for low confidence is not listed: the model
    # answered and the bot refused it, which is a quality result.
    "could not be parsed",
)


def _blocked_reason(output: str) -> str:
    """Why a /fix or review case was not scored, from the text it produced."""
    lowered = (output or "").strip().lower()
    if not lowered:
        return "no answer from the provider"
    if "could not be parsed" in lowered:
        return "the model's answer was not valid JSON"
    if len(lowered) < _BLOCKED_OUTPUT_CHARS:
        return "an empty or near-empty answer"
    return "the providers were down or rate-limited"


def looks_blocked(output: str) -> bool:
    """
    True when the provider never gave us an answer to score.

    A blocked case says nothing about review quality. Scoring it as a failure
    is the same mistake as reporting a retired model id as a quality
    regression: it puts an infrastructure fault into a number that people read
    as a statement about the prompts.
    """
    text = (output or "").strip()
    if len(text) < _BLOCKED_OUTPUT_CHARS:
        return True
    if len(text) > _DEGRADED_REPLY_CHARS:
        # Long enough to be a real review. The router's degraded reply is a
        # short sentence, so a marker this far in is the reviewer's own words.
        return False
    lowered = text.lower()
    return any(marker in lowered for marker in _BLOCKED_MARKERS)


def _pace() -> None:
    if CASE_DELAY_SECONDS > 0:
        time.sleep(CASE_DELAY_SECONDS)


def _load(name: str) -> list[dict]:
    return json.loads((CASES_DIR / name).read_text(encoding="utf-8"))


def run_fix_cases() -> tuple[list, list]:
    """Push each case through the real /fix command path."""
    from evals.scorers import score_output
    from app.handlers.comments.generator import cmd_fix

    results = []
    blocked = []
    for index, case in enumerate(_load("fix_cases.json")):
        if index:
            _pace()

        # Bound explicitly rather than captured: these are called inside the
        # loop today, but a closure over a loop variable silently reads the
        # LAST case the moment anyone defers the call.
        def _run(case=case):
            return cmd_fix(case["title"], case["context"])

        output = _attempt(_run, case, results)
        if output is None:
            continue
        if looks_blocked(output):
            blocked.append(case["id"])
            _print_blocked(case["id"], _blocked_reason(output))
            continue
        result = score_output(output, case)
        results.append(result)
        _print_case(result)
    return results, blocked


def run_review_cases() -> tuple[list, list]:
    """Push each case through the real PR-review path, capturing the post."""
    from evals.scorers import score_output
    from app.handlers.pull_request import _review_code

    results = []
    blocked = []
    for index, case in enumerate(_load("review_cases.json")):
        if index:
            _pace()
        captured: list[str] = []

        def _capture(path, token, payload, _sink=captured):
            body = payload.get("body", "")
            for c in payload.get("comments", []):
                body += "\n" + c.get("body", "")
            _sink.append(body)
            return {"id": 1}

        cfg, gate, elog = _real_collaborators()
        findings: list[str] = []
        # The same, without the deterministic rules' findings and text.
        model_view: dict[str, str] = {}
        files = [{"filename": case["filename"], "patch": case["patch"]}]
        pr = {"head": {"sha": "eval0000"}}

        # The whole file at the head commit, when the case supplies it — the
        # review fetches it to show the model the code around the change.
        # Without a `source` the fetch fails, as it would for a deleted file,
        # and the review runs on the diff alone.
        def _contents(path, token, _case=case):
            import base64

            if "source" not in _case:
                raise RuntimeError("no source in this eval case")
            body = _case["source"].encode()
            return {"encoding": "base64", "size": len(body), "content": base64.b64encode(body).decode()}

        def _run(
            pr=pr,
            files=files,
            cfg=cfg,
            gate=gate,
            elog=elog,
            captured=captured,
            findings=findings,
            model_view=model_view,
            _contents=_contents,
        ):
            # _review_code RETURNS the review; its own docstring says "This
            # function posts nothing itself." The harness captured gh_post and
            # threw the return value away, so `captured` was always empty and
            # every review case scored "".
            #
            # That is why the review half of this suite has never measured
            # anything. It was read as a rate limit, then as a quality
            # regression -- the failure mode this file's own comments warn
            # about, in the file that warns about it.
            # Cleared per attempt: _attempt retries a case that came back
            # empty, and a list shared across attempts would score the second
            # try's review joined to the first try's.
            captured.clear()
            with (
                patch("app.handlers.pull_request.review.gh_post", side_effect=_capture),
                patch("app.handlers.pull_request.review.gh_get", side_effect=_contents),
            ):
                markdown, inline = _review_code(
                    pr, "eval/repo", 1, files, "tok", cfg, gate, "", elog
                )
            # Everything the reviewer produced: the body, the line-anchored
            # comments, and anything the fallback path did post.
            parts = [markdown]
            parts += [c.get("body", "") for c in inline or []]
            parts += captured
            # The findings alone: anchored comments and the "- **severity**"
            # lines of findings that could not anchor. A planted bug is
            # caught only if it is named HERE. Matching the whole text let a
            # model that reported nothing pass on its file summary — "start
            # + size + 1" matched the off-by-one case's pattern.
            findings[:] = [c.get("body", "") for c in inline or []] + [
                line for line in (markdown or "").splitlines() if line.startswith("- **")
            ]
            from app.handlers.pull_request.rule_checks import RULE_LABEL

            # The model's findings carry their own severity marker, so the
            # per-file heading ("### `f` — 1 major") is dropped from this
            # view: it also counts the rules' findings.
            model_findings = [f for f in findings if RULE_LABEL not in f]
            model_view["findings"] = "\n".join(model_findings)
            model_view["output"] = "\n".join(
                [
                    line
                    for line in (markdown or "").splitlines()
                    if not line.startswith("### ") and RULE_LABEL not in line
                ]
                + model_findings
                + [c for c in captured if RULE_LABEL not in c]
            )
            return "\n".join(p for p in parts if p)

        output = _attempt(_run, case, results)
        if output is None:
            continue
        if looks_blocked(output):
            blocked.append(case["id"])
            _print_blocked(case["id"], _blocked_reason(output))
            continue

        result = score_output(output, case, findings="\n".join(findings))
        result.model_only_passed = score_output(
            model_view.get("output", ""), case, findings=model_view.get("findings", "")
        ).passed
        results.append(result)
        _print_case(result)
        if result.passed and not result.model_only_passed:
            print("         (passed on a rule-based finding; the model alone did not)")
        if not result.passed:
            # What the reviewer actually said, as the gap cases already print:
            # two review cases failed on both live runs of PR #117, and the
            # log could not show whether the model invented a finding or the
            # scorer misread one.
            for finding in findings or ["(no findings reported)"]:
                print(f"    finding: {' '.join(str(finding).split())[:200]}")
    return results, blocked


def _eval_repo_github(case: dict):
    """
    GitHub as seen from the eval case's repository, which does not exist.

    The gap check searches the repository for tests of each function and
    reads the changed file at the head commit. Those calls went to the real
    API for "eval/repo" with the token "tok", so the result depended on the
    network and on how GitHub answers a bad token — not on the case. Here the
    repository holds exactly what the case gives it: no tests beyond the
    case's own test files, and the changed file's `source` when one is given.
    """
    from app.github.client import GitHubError

    def _get(path, token):
        if path.startswith("/search/code"):
            return {"items": [], "incomplete_results": False}
        if "/contents/" in path and "source" in case:
            import base64

            body = case["source"].encode()
            return {"encoding": "base64", "size": len(body), "content": base64.b64encode(body).decode()}
        raise GitHubError(f"Not found: {path}", 404)

    return _get


def run_gaps_cases() -> tuple[list, list]:
    """Push each case through the real gap-analysis path.

    This task is scored differently from the other two, because for gap
    analysis the correct answer is frequently NOTHING. Two of the four cases
    are changes whose tests are already adequate, and the bot passes them by
    staying silent.

    That asymmetry is the whole reason this task is here. `/fix` and review are
    scored on what they say, so a model that says more scores better. Gap
    analysis inverts it: a report naming gaps that a reviewer can see are
    already covered costs more than no report at all, and this exact failure
    shipped — PR #103 was told to add tests for four functions the same diff
    tested by name, and for a file it deleted.

    `looks_blocked` cannot be used here for the same reason: a correct silent
    answer and a provider that never replied are both the empty string. The
    structured verdict tells them apart, so it is captured from the router as
    the call passes through.
    """
    from app.ai.validator import is_unusable
    from app.handlers.pull_request import gaps as gaps_module
    from evals.scorers import score_output

    results = []
    blocked = []
    for index, case in enumerate(_load("gaps_cases.json")):
        if index:
            _pace()
        captured: list[dict] = []

        def _run(case=case, captured=captured):
            captured.clear()
            real_ask = gaps_module.router.ask

            def _spy(*args, **kwargs):
                response, meta = real_ask(*args, **kwargs)
                captured.append(response if isinstance(response, dict) else {})
                return response, meta

            files = [
                {"filename": case["filename"], "patch": case["patch"], "status": "modified"}
            ]
            files += [
                {"filename": t["filename"], "patch": t["patch"], "status": "modified"}
                for t in case.get("test_files", [])
            ]
            cfg, _gate, elog = _real_collaborators()
            try:
                with (
                    patch.object(gaps_module.router, "ask", side_effect=_spy),
                    patch("app.github.client.gh_get", side_effect=_eval_repo_github(case)),
                ):
                    return gaps_module._detect_test_gaps(
                        {"head": {"sha": "eval0000"}},
                        "eval/repo",
                        1,
                        files,
                        "tok",
                        cfg,
                        elog,
                    )
            except Exception:
                # The section raises when the model never answered or its
                # answer was unusable — blocked, below, not a scored failure.
                # Anything raised after a usable answer is the code's fault.
                if not captured or is_unusable(captured[0]):
                    return ""
                raise

        # An unusable answer is retried too. Only an empty capture used to be,
        # so a reply that was not JSON was never asked again, and was then
        # reported as "provider returned nothing" — the 2026-11-05 run blamed
        # a rate limit for a case that had an answer, just not a usable one.
        output = _attempt(
            _run,
            case,
            results,
            blocked_check=lambda _out, captured=captured: (
                not captured or is_unusable(captured[0])
            ),
        )
        if output is None:
            continue

        # An empty capture means the provider never answered, not that the
        # code under test decided there was nothing to say.
        verdict = captured[0] if captured else None
        if verdict is None or is_unusable(verdict):
            blocked.append(case["id"])
            _print_blocked(case["id"], _unusable_reason(verdict))
            continue

        # Score what the bot PUBLISHES, not the model's first answer. A gap
        # the model proposes in already-tested code is published only when
        # the diff proves it (gaps._proof_of_gap), so the raw verdict and the
        # published one can differ — and the published one is what a reviewer
        # reads. The model's own claims are printed whenever the two differ or
        # a case fails, so the outcome is never a guess about what it said.
        published = {"has_gaps": bool((output or "").strip())}
        claimed_gaps = bool(verdict.get("has_gaps"))
        if claimed_gaps != published["has_gaps"]:
            print(f"    (model said has_gaps={claimed_gaps}; published has_gaps={published['has_gaps']})")
        if claimed_gaps != (case.get("expect_gaps") is True) or published["has_gaps"] != (
            case.get("expect_gaps") is True
        ):
            for g in verdict.get("gaps") or []:
                if isinstance(g, dict):
                    print(
                        f"    claimed: {g.get('function')} | line: {str(g.get('untested_line'))[:80]!r}"
                        f" | {str(g.get('suggested_test'))[:120]}"
                    )
        result = score_output(output, case, structured=published)
        results.append(result)
        _print_case(result)
    return results, blocked


def _attempt(call, case: dict, results: list, blocked_check=None):
    """
    Run one case, retrying once when the provider gave us nothing.

    Returns the output, or None when the case was recorded as an exception —
    which is now PRINTED. Both handlers used to `continue` before _print_case,
    so a raising case was counted in the summary and invisible in the output:
    the 2026-08-29 run showed two FAIL lines above a summary listing five
    failed cases, and the three silent ones were the actual story.

    `blocked_check` overrides how "the provider gave us nothing" is decided.
    The default reads the output text, which is right for /fix and review and
    wrong for gap analysis, where an empty output is frequently the correct
    answer and retrying it would spend quota to confirm a pass.
    """
    from evals.scorers import CaseResult

    for attempt in (1, 2):
        try:
            output = call()
        except Exception as exc:
            if attempt == 1:
                print(f"  [RETRY] {case['id']}  after {type(exc).__name__}")
                time.sleep(THROTTLE_BACKOFF_SECONDS)
                continue
            if _is_outage(exc):
                # Not a fault in the code: every provider was down or
                # rate-limited on both tries. It was recorded as a crash, and
                # the 2026-11-05 run on PR #117 exited 5 — "fix the code, not
                # the prompts" — because Groq was rate-limiting.
                _OUTAGES[case["id"]] = f"all providers were down or rate-limited ({type(exc).__name__})"
                return ""
            result = CaseResult(case["id"], 0.0, False, [f"exception: {exc}"])
            results.append(result)
            _print_case(result)
            return None

        is_blocked = blocked_check(output) if blocked_check else looks_blocked(output)
        if attempt == 1 and is_blocked:
            print(f"  [RETRY] {case['id']}  no answer from the provider")
            time.sleep(THROTTLE_BACKOFF_SECONDS)
            continue
        return output
    return output


# Why each case of this run was not scored, by case id. Read by main() for the
# summary and the nightly issue, which used to say "rate-limited" for every
# blocked case whatever had actually happened.
BLOCK_REASONS: dict[str, str] = {}


def _unusable_reason(verdict) -> str:
    """What was wrong with a gap answer that cannot be scored."""
    if verdict is None:
        return "no answer from the provider"
    if isinstance(verdict, dict) and verdict.get("error"):
        return f"provider error: {str(verdict['error'])[:120]}"
    if isinstance(verdict, dict) and "raw" in verdict:
        return "the model's answer was not valid JSON"
    return "the model's answer could not be read"


# Cases whose call raised a provider outage on both tries, by case id.
_OUTAGES: dict[str, str] = {}


def _is_outage(exc: BaseException) -> bool:
    """A provider outage or spent quota: infrastructure, not a code fault."""
    from app.ai.circuit_breaker import AllProvidersDown
    from app.core.guardrails import AIBudgetExceeded

    return isinstance(exc, (AllProvidersDown, AIBudgetExceeded))


def _print_blocked(case_id: str, reason: str = "empty or refusal-looking answer") -> None:
    reason = _OUTAGES.pop(case_id, reason)
    BLOCK_REASONS[case_id] = reason
    print(f"  [BLOCKED] {case_id}  {reason} (after a retry) — not scored")


def _case_report(results: list, blocked: list[str]) -> str:
    """
    The cases a reader has to look at, as Markdown: written next to the run
    output for the nightly issue, so the issue names what failed and why
    instead of a generic paragraph that sends everyone to the log.
    """
    lines = []
    failed = [r for r in results if not r.passed]
    if failed:
        lines.append(f"**Failed ({len(failed)} of {len(results)} scored):**")
        lines += [f"- `{r.case_id}`: {r.failures[0] if r.failures else 'failed'}" for r in failed]
    if blocked:
        if lines:
            lines.append("")
        lines.append(f"**Not scored ({len(blocked)}):**")
        lines += [f"- `{c}`: {BLOCK_REASONS.get(c, 'not scored')}" for c in blocked]
    return "\n".join(lines)


def _print_case(result) -> None:
    mark = "PASS" if result.passed else "FAIL"
    print(f"  [{mark}] {result.case_id}  score={result.score}")
    for f in result.failures:
        print(f"         - {f}")


def main() -> int:
    parser = argparse.ArgumentParser(description="GitHub Autopilot AI evals")
    parser.add_argument("--task", choices=["all", "fix", "review", "gaps"], default="all")
    parser.add_argument("--min-pass-rate", type=float, default=0.7)
    args = parser.parse_args()

    key = os.environ.get("GROQ_API_KEY", "")
    if not key or key.startswith("test_"):
        print("SKIP: evals need a real GROQ_API_KEY (they spend provider quota).")
        return 2

    ok, detail = check_configured_models(key)
    print(detail)
    if not ok:
        return 3

    from evals.scorers import summarize

    results = []
    blocked: list[str] = []
    if args.task in ("all", "fix"):
        print("== /fix cases ==")
        fix_results, fix_blocked = run_fix_cases()
        results += fix_results
        blocked += fix_blocked
    if args.task in ("all", "review"):
        print("== PR review cases ==")
        review_results, review_blocked = run_review_cases()
        results += review_results
        blocked += review_blocked
    if args.task in ("all", "gaps"):
        print("== test-gap cases ==")
        gaps_results, gaps_blocked = run_gaps_cases()
        results += gaps_results
        blocked += gaps_blocked

    stats = summarize(results)
    stats["blocked_cases"] = blocked
    print("\n== summary ==")
    print(json.dumps(stats, indent=2))

    # The nightly issue quotes this file, so it names the cases and the reason
    # for each rather than a paragraph that guesses.
    report = _case_report(results, blocked)
    try:
        Path(os.environ.get("EVAL_REPORT_PATH", "eval-cases.md")).write_text(report + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"(could not write the case report: {exc})")

    # A case that raised is a fault in the code or the harness, not a quality
    # result. It was scored 0 and folded into the pass rate, so a broken call
    # signature read as "the model got worse".
    crashed = [r.case_id for r in results if any(f.startswith("exception:") for f in r.failures)]
    if crashed:
        print(f"\nERROR: {len(crashed)} case(s) raised — fix the code, not the prompts: {', '.join(crashed)}")
        return 5

    from evals.scorers import gate

    # An unscored case is not a quality signal, and averaging it into the
    # pass-rate turns a provider limit into a statement about the prompts.
    # The 2026-08-29 run reported 0.545 having never scored a single review
    # case: all five were empty because both breakers had opened on rate
    # limits, and every one counted as a failure. So the gate reads only the
    # cases that were scored — but it still reads them. Returning "blocked"
    # before the gate hid real failures: the 2026-11-05 run had one unscored
    # case and two gap cases that invented gaps in tested code, and the issue
    # it opened said "NOT a regression".
    ok, detail = gate(stats, args.min_pass_rate) if results else (True, "no case was scored")
    if blocked:
        print(
            f"\nNOT SCORED: {len(blocked)} of {len(blocked) + len(results)} cases, after a retry each:\n"
            + "\n".join(f"  {c}: {BLOCK_REASONS.get(c, 'not scored')}" for c in blocked)
            + "\n\nThose cases are left out of the pass rate. If the reason is a rate\n"
            f"limit, raise EVAL_CASE_DELAY_SECONDS (currently {CASE_DELAY_SECONDS:g}s between cases)."
        )
    print(f"\n{'PASS' if ok else 'FAIL'}: {detail}")
    if not ok:
        return 1
    return 4 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
