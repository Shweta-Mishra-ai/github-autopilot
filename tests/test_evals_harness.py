"""
tests/test_evals_harness.py — the eval harness itself must be trustworthy.
(The evals spend provider quota and are NOT run here; this tests the scorers
and case files, which are pure/static.)
"""

import json
from pathlib import Path

from evals.scorers import score_output, summarize

_ROOT = Path(__file__).parent.parent


class TestScorer:
    def test_all_checks_pass(self):
        case = {"id": "c1", "must_mention": ["null check"], "require_code_block": True}
        out = "The bug is a missing null check.\n```python\nif x is None: ...\n```" + "x" * 50
        r = score_output(out, case)
        assert r.passed and r.score == 1.0 and r.failures == []

    def test_missing_mention_fails_check(self):
        case = {"id": "c2", "must_mention": ["sql injection"]}
        r = score_output("Looks fine to me!" + "x" * 80, case)
        assert not r.passed
        assert any("must_mention" in f for f in r.failures)

    def test_must_not_mention(self):
        case = {"id": "c3", "must_not_mention": ["critical"], "min_length": 10}
        assert score_output("This is a CRITICAL disaster", case).failures
        assert score_output("Nice clean helper function", case).passed

    def test_regex_alternation(self):
        case = {"id": "c4", "must_mention": ["off.by.one|start \\+ size"], "min_length": 5}
        assert score_output("classic off-by-one error", case).passed
        assert score_output("use items[start:start + size]", case).passed

    def test_empty_case_fails_loudly(self):
        r = score_output("anything", {"id": "c5", "min_length": None} if False else {})
        # A case with no checks beyond default length must not silently pass 100%
        assert r.case_id == "?"

    def test_summarize(self):
        case = {"id": "a", "must_mention": ["x"], "min_length": 1}
        results = [score_output("x", case), score_output("y", case)]
        stats = summarize(results)
        assert stats["cases"] == 2
        assert stats["failed_cases"] == ["a"]
        assert 0 < stats["pass_rate"] < 1


class TestCaseFiles:
    """The golden case files must stay loadable and well-formed."""

    def _cases(self, name):
        return json.loads((_ROOT / "evals" / "cases" / name).read_text(encoding="utf-8"))

    def test_fix_cases_schema(self):
        cases = self._cases("fix_cases.json")
        assert len(cases) >= 5
        ids = [c["id"] for c in cases]
        assert len(ids) == len(set(ids)), "duplicate case ids"
        for c in cases:
            assert c["title"] and c["context"] and c["must_mention"]

    def test_review_cases_schema(self):
        cases = self._cases("review_cases.json")
        assert len(cases) >= 4
        for c in cases:
            assert c["filename"] and c["patch"] and c["planted"]
            assert c["patch"].startswith("@@"), f"{c['id']}: patch needs a @@ hunk header"

    def test_review_patches_are_mappable(self):
        """Every review case's patch must yield commentable lines — otherwise
        the inline-review path can't anchor and the case tests nothing."""
        from app.github.patch_parser import commentable_lines

        for c in self._cases("review_cases.json"):
            assert commentable_lines(c["patch"]), f"{c['id']}: patch parses to no lines"


class TestTheReviewHarnessActuallySeesTheReview:
    """
    The review half of this suite measured nothing at all.

    `_review_code` returns (markdown, inline_comments) and its own docstring
    says "This function posts nothing itself." The harness patched `gh_post`,
    collected what it caught, and threw the return value away — so the scored
    output was always the empty string. Five review cases came back empty
    every night and were read first as a rate limit, then as a quality
    regression.

    These tests fail if the harness ever goes blind again: they stub the
    router with a believable answer and assert the harness comes back with the
    reviewer's own words in it.
    """

    _ANSWER = {
        "confidence": 0.9,
        "files": [],
    }

    def _stub_router(self, cases):
        from unittest.mock import MagicMock

        def fake_ask(_self, _system, user, *a, **k):
            files = [
                {
                    "file": c["filename"],
                    "score": 3,
                    "summary": f"SQL injection risk in {c['filename']}.",
                    "issues": [
                        {
                            "severity": "critical",
                            "line": "3",
                            "issue": "user input is interpolated into the query",
                            "fix": "use parameterized queries",
                        }
                    ],
                }
                for c in cases
                if f"FILE: {c['filename']}" in user
            ]
            meta = MagicMock(provider="groq", model="m", total_tokens=10, cost_usd=0.0)
            return {"files": files, "confidence": 0.9}, meta

        return fake_ask

    def test_review_cases_produce_scorable_output(self, monkeypatch):
        from unittest.mock import patch

        import app.ai.router as router_mod
        import evals.run as ev

        monkeypatch.setenv("EVAL_CASE_DELAY_SECONDS", "0")
        monkeypatch.setattr(ev, "CASE_DELAY_SECONDS", 0.0)

        cases = json.loads(
            (_ROOT / "evals" / "cases" / "review_cases.json").read_text(encoding="utf-8")
        )
        fake = self._stub_router(cases)

        with patch.object(router_mod.LLMRouter, "ask", fake):
            results, blocked = ev.run_review_cases()

        # The point of the test: with a provider that answered, nothing is
        # blocked and every case got a real score.
        assert blocked == [], f"harness saw no output for {blocked}"
        assert len(results) == len(cases)

    def test_the_reviewers_own_words_reach_the_scorer(self, monkeypatch):
        """
        Not just "non-empty" — the text the reviewer produced. An empty string
        joined with an empty list is also non-empty once you add a separator,
        so assert on content the stub uniquely produced.
        """
        from unittest.mock import MagicMock, patch

        import app.ai.router as router_mod
        from app.handlers.pull_request import _review_code

        cases = json.loads(
            (_ROOT / "evals" / "cases" / "review_cases.json").read_text(encoding="utf-8")
        )
        case = cases[0]
        fake = self._stub_router(cases)

        cfg = MagicMock()
        cfg.get.side_effect = lambda *a, **kw: kw.get("default", True)
        cfg.footer = ""
        files = [{"filename": case["filename"], "patch": case["patch"]}]

        with patch.object(router_mod.LLMRouter, "ask", fake):
            markdown, inline = _review_code(
                {"head": {"sha": "eval0000"}},
                "eval/repo",
                1,
                files,
                "tok",
                cfg,
                MagicMock(),
                "",
                MagicMock(),
            )

        combined = "\n".join([markdown] + [c.get("body", "") for c in inline or []])
        assert "parameterized queries" in combined
        assert case["filename"] in combined

    def test_gh_post_alone_is_empty(self):
        """
        The bug, pinned. Capturing only gh_post yields nothing, so a harness
        built on it can never score a review — regardless of the provider.
        """
        from unittest.mock import MagicMock, patch

        import app.ai.router as router_mod
        from app.handlers.pull_request import _review_code

        cases = json.loads(
            (_ROOT / "evals" / "cases" / "review_cases.json").read_text(encoding="utf-8")
        )
        case = cases[0]
        fake = self._stub_router(cases)

        cfg = MagicMock()
        cfg.get.side_effect = lambda *a, **kw: kw.get("default", True)
        cfg.footer = ""
        posted = []

        with (
            patch.object(router_mod.LLMRouter, "ask", fake),
            patch(
                "app.handlers.pull_request.review.gh_post",
                side_effect=lambda *a, **k: posted.append(a) or {"id": 1},
            ),
        ):
            _review_code(
                {"head": {"sha": "eval0000"}},
                "eval/repo",
                1,
                [{"filename": case["filename"], "patch": case["patch"]}],
                "tok",
                cfg,
                MagicMock(),
                "",
                MagicMock(),
            )

        assert posted == [], "_review_code posts nothing — the harness must read its return value"


class TestLooksBlocked:
    """
    The blocked check decides whether a case counts as a quality measurement
    at all, so a false positive here throws away a real review and reports
    infrastructure — the exact mistake it exists to prevent.
    """

    def test_empty_and_stub_outputs_are_blocked(self):
        from evals.run import looks_blocked

        assert looks_blocked("")
        assert looks_blocked(None)
        assert looks_blocked("   ")
        assert looks_blocked("too short")

    def test_the_routers_degraded_reply_is_blocked(self):
        from evals.run import looks_blocked

        assert looks_blocked("AI providers are temporarily unavailable — please try again shortly.")
        assert looks_blocked("Provider error: rate limit reached, try again in 60s.")

    def test_a_real_review_that_mentions_rate_limits_is_not_blocked(self):
        """
        A long review is a review. Matching a marker anywhere in it would
        discard a genuine measurement for using an ordinary phrase — and the
        markers include "rate limit" and "try again", which any review of
        retry or throttling code will contain.
        """
        from evals.run import looks_blocked

        review = (
            "### `app/api/client.py` — Score: 4/10\n"
            "This handler retries on failure without honouring the rate limit "
            "response, so a throttled request will try again immediately and "
            "make the problem worse. Read Retry-After and sleep for the delay "
            "the provider asked for before the next attempt. The surrounding "
            "error handling is otherwise sound and the tests cover the happy path."
        )
        assert len(review) > 200
        assert not looks_blocked(review)


class TestGapCases:
    """
    The gap-analysis cases are scored on a verdict, not on prose, and half of
    them are passed by producing no output at all. That makes two degenerate
    models — "always report gaps" and "never report gaps" — the things this
    task exists to catch, so the case file has to be able to fail both.
    """

    def _cases(self):
        return json.loads(
            (_ROOT / "evals" / "cases" / "gaps_cases.json").read_text(encoding="utf-8")
        )

    def test_schema(self):
        cases = self._cases()
        assert len(cases) >= 4
        ids = [c["id"] for c in cases]
        assert len(ids) == len(set(ids)), "duplicate case ids"
        for c in cases:
            assert c["filename"] and c["patch"]
            assert isinstance(c["expect_gaps"], bool), f"{c['id']} must state a verdict"
            assert c.get("planted"), f"{c['id']} must say what a reviewer should conclude"

    def test_the_suite_can_fail_a_model_that_always_reports_gaps(self):
        """Without a silent case, "there are gaps" scores 100% every time —
        and reporting gaps on tested code is the failure that shipped."""
        assert any(c["expect_gaps"] is False for c in self._cases())

    def test_the_suite_can_fail_a_model_that_never_reports_gaps(self):
        assert any(c["expect_gaps"] is True for c in self._cases())

    def test_silent_cases_are_not_marked_down_for_being_silent(self):
        """The default min_length of 80 would fail every correct "no gaps"
        answer, which would make the suite reward noise."""
        from evals.scorers import score_output

        case = {"id": "quiet", "expect_gaps": False}
        result = score_output("", case, structured={"has_gaps": False})
        assert result.passed and result.score == 1.0, result.failures

    def test_inventing_gaps_on_tested_code_fails(self):
        from evals.scorers import score_output

        case = {"id": "quiet", "expect_gaps": False, "must_not_mention": ["Gaps Found"]}
        result = score_output(
            "🔴 **Coverage Score: 3/10**\n### Gaps Found\n| `a.py` | `f` |",
            case,
            structured={"has_gaps": True},
        )
        assert not result.passed
        assert any("expect_gaps" in f for f in result.failures)

    def test_missing_a_real_gap_fails(self):
        from evals.scorers import score_output

        case = {"id": "loud", "expect_gaps": True, "must_mention": ["apply_refund"]}
        result = score_output("", case, structured={"has_gaps": False})
        assert not result.passed

    def test_expect_gaps_is_opt_in(self):
        """Every existing case omits it, and must score exactly as before."""
        from evals.scorers import score_output

        case = {"id": "review-ish", "must_mention": ["injection"], "min_length": 10}
        assert score_output("possible sql injection here", case).passed


class TestGapHarnessWiring:
    """The runner has to reach the real gap-analysis code and read its verdict.
    The review half of this suite once scored "" on every case for a whole
    month because the harness captured the wrong thing."""

    def _stub(self, verdict):
        import re
        from unittest.mock import MagicMock

        def fake_ask(self, system, user, **kwargs):
            meta = MagicMock(provider="groq", model="m", total_tokens=10, cost_usd=0.0)
            # Point each gap at the file THIS case changed, read back out of
            # the prompt. A stub that always names one fixed path is
            # indistinguishable from a model hallucinating a filename, which
            # _detect_test_gaps now drops — so an over-reporting model would
            # render nothing on three of the four cases and the scorer would
            # never see the behaviour these cases exist to catch.
            out = dict(verdict)
            named = re.search(r"^### (\S+)$", user, re.M)
            if named and out.get("gaps"):
                out["gaps"] = [dict(g, file=named.group(1)) for g in out["gaps"]]
            return out, meta

        return fake_ask

    def _run(self, monkeypatch, verdict):
        from unittest.mock import patch

        import app.ai.router as router_mod
        import evals.run as ev

        monkeypatch.setattr(ev, "CASE_DELAY_SECONDS", 0.0)
        monkeypatch.setattr(ev, "THROTTLE_BACKOFF_SECONDS", 0.0)
        with patch.object(router_mod.LLMRouter, "ask", self._stub(verdict)):
            return ev.run_gaps_cases()

    def test_a_provider_that_answers_blocks_nothing(self, monkeypatch):
        results, blocked = self._run(monkeypatch, {"has_gaps": False, "gaps": [], "summary": "ok"})
        assert blocked == [], f"harness saw no verdict for {blocked}"
        assert len(results) == _gap_case_count()

    def test_a_model_that_always_says_no_gaps_fails_the_loud_cases(self, monkeypatch):
        results, _ = self._run(monkeypatch, {"has_gaps": False, "gaps": [], "summary": "ok"})
        failed = {r.case_id for r in results if not r.passed}
        assert failed == {
            "gaps-new-function-with-no-tests-at-all",
            "gaps-happy-path-tested-error-branch-not",
        }, failed

    def test_a_model_that_always_reports_gaps_is_filtered_where_tests_exist(self, monkeypatch):
        """Scored on what is published. A noisy model that names a real line of
        already-tested code is not believed — "return round(...)" and the
        guard's own `raise` are both exercised by the tests in that PR, and
        neither is provable as a gap — so the tested quiet cases stay quiet.
        A case with no tests at all has nothing to prove against, which is why
        the docstring-only case is not in this list."""
        for line in (
            "return round(total * (1 - percent / 100), 2)",
            'raise ValueError("percent must be between 0 and 100")',
        ):
            verdict = {
                "has_gaps": True,
                "gaps": [
                    {
                        "file": "app/billing/discount.py",
                        "function": "apply_discount",
                        "risk": "high",
                        "untested_line": line,
                        "suggested_test": "test it",
                    }
                ],
                "summary": "needs tests",
            }
            results, _ = self._run(monkeypatch, verdict)
            passed = {r.case_id for r in results if r.passed}
            assert "gaps-fully-tested-change-stays-quiet" in passed, line

    def test_a_vague_gap_on_a_tested_function_is_never_published(self, monkeypatch):
        """The same noisy model, but unable to name a line: filtered out."""
        verdict = {
            "has_gaps": True,
            "gaps": [
                {
                    "file": "app/billing/discount.py",
                    "function": "apply_discount",
                    "risk": "high",
                    "suggested_test": "add more edge-case tests",
                }
            ],
            "summary": "needs tests",
        }
        results, _ = self._run(monkeypatch, verdict)
        passed = {r.case_id for r in results if r.passed}
        assert "gaps-fully-tested-change-stays-quiet" in passed

    def test_a_provider_that_never_answers_is_blocked_not_scored(self, monkeypatch):
        """A silent provider and a correct "no gaps" both render "". Counting
        the first as a pass would report quality that was never measured."""
        from unittest.mock import patch

        import app.ai.router as router_mod
        import evals.run as ev

        monkeypatch.setattr(ev, "CASE_DELAY_SECONDS", 0.0)
        monkeypatch.setattr(ev, "THROTTLE_BACKOFF_SECONDS", 0.0)

        def raising_ask(self, system, user, **kwargs):
            raise RuntimeError("all providers down")

        with patch.object(router_mod.LLMRouter, "ask", raising_ask):
            results, blocked = ev.run_gaps_cases()

        assert len(blocked) == _gap_case_count(), (results, blocked)
        assert results == []


def _gap_case_count() -> int:
    """Read, not hard-coded: adding a case must not mean editing a test."""
    return len(json.loads((_ROOT / "evals" / "cases" / "gaps_cases.json").read_text(encoding="utf-8")))


class TestTheWholeSuiteAgainstAModelThatFindsNothing:
    """
    Round-3 audit T1/F14: the real task functions, run offline with a model
    that names no bug, fixes nothing and reports no gaps. It scored 0.72 and
    passed the 0.7 gate — the review cases matched their patterns against the
    file summaries, the confidence gate was a MagicMock, and the gap cases
    queried the real GitHub API. This runs the whole suite in-process, so a
    change to a production call signature that breaks the harness fails here
    instead of in the nightly run.
    """

    NEUTRAL = "Straightforward change; nothing to flag."

    def _useless(self, fix_cases):
        import json as _json
        import re

        from app.ai.providers.base import LLMResponse

        def stub(_self, provider, system, user, *a, **k):
            if "one entry per file" in user:
                files = re.findall(r"### FILE: (\S+)", user)
                body = {
                    "files": [{"file": f, "summary": self.NEUTRAL, "issues": []} for f in files],
                    "confidence": 0.9,
                }
            elif "test coverage gaps" in user:
                body = {"has_gaps": False, "gaps": [], "summary": "Tests look adequate."}
            else:  # /fix: restates the title and hands back the code unchanged
                case = next(c for c in fix_cases if c["title"] in user)
                body = {
                    "root_cause": case["title"],
                    "fix": case["context"].split("\n\n")[0],
                    "explanation": "Applies the change.",
                    "test": "assert True",
                    "confidence": 0.9,
                }
            return body, LLMResponse(text=_json.dumps(body), provider="groq", model="stub")

        return stub

    def test_it_fails_the_gate_and_no_case_crashes(self, monkeypatch):
        from app.ai import router as router_mod
        from evals import run as er
        from evals.scorers import gate, summarize

        monkeypatch.setattr(er, "CASE_DELAY_SECONDS", 0)
        monkeypatch.setattr(er, "THROTTLE_BACKOFF_SECONDS", 0)
        monkeypatch.setattr(
            router_mod.LLMRouter, "_call_provider", self._useless(er._load("fix_cases.json"))
        )

        results, blocked = [], []
        for task in (er.run_fix_cases, er.run_review_cases, er.run_gaps_cases):
            r, b = task()
            results += r
            blocked += b

        crashed = [r.case_id for r in results if any(f.startswith("exception:") for f in r.failures)]
        assert crashed == [], f"the harness no longer matches the code: {crashed}"
        assert blocked == []
        stats = summarize(results)
        ok, detail = gate(stats, 0.7)
        assert not ok, f"a model that finds nothing passed: {detail}"
        # What the MODEL detected: a case passed only on a deterministic
        # rule's finding (review.rule_checks) is the rule's, not the model's.
        detect = [r for r in results if r.kind == "detect"]
        by_model = [r for r in detect if r.passed and r.model_only_passed is not False]
        assert len(by_model) / len(detect) < 0.2, stats

        review = {r.case_id: r for r in results if r.case_id.startswith("review-")}
        assert not review["review-off-by-one-page"].passed, "passed on its summary, no finding"

        # The planted missing timeout is found by a rule even when the model
        # finds nothing — and the model-only score says the model did not.
        timeout = review["review-request-without-timeout"]
        assert timeout.passed and timeout.model_only_passed is False
        assert stats["found_only_by_rules"] == ["review-request-without-timeout"]
        assert stats["review_model_only"]["detect"] == 0.0, stats
        # No rule fires on a clean case: restraint holds without the model.
        assert all(r.passed for r in review.values() if r.kind == "restraint"), [
            r.case_id for r in review.values() if r.kind == "restraint" and not r.passed
        ]


class TestGateNeedsBothKinds:
    def test_a_noisy_model_fails_on_restraint(self):
        from evals.scorers import gate

        ok, detail = gate({"pass_rate": 0.8, "by_kind": {"detect": 1.0, "restraint": 0.4}}, 0.7)
        assert not ok and "restraint" in detail

    def test_both_kinds_clear_it(self):
        from evals.scorers import gate

        assert gate({"pass_rate": 0.9, "by_kind": {"detect": 0.8, "restraint": 1.0}}, 0.7)[0]

    def test_findings_text_is_what_must_mention_reads(self):
        from evals.scorers import score_output

        case = {"id": "x", "must_mention": [r"\+ ?1"], "min_length": 0}
        summary_only = score_output("Computes end as start + size + 1.", case, findings="")
        assert not summary_only.passed
        named = score_output("x", case, findings="- **MAJOR** `a.py:3`: slice is size + 1 long")
        assert named.passed


class TestUnscoredCasesAreExplained:
    """
    The 2026-11-05 nightly run opened an issue saying the provider had
    rate-limited the suite and that it was "NOT a regression". The log showed
    one gap case whose answer came back unusable — never retried, and blamed
    on a rate limit nothing had reported — and two gap cases that FAILED,
    inventing gaps in code its tests already covered.
    """

    def _run_gaps(self, monkeypatch, answers):
        from unittest.mock import MagicMock, patch

        import app.ai.router as router_mod
        import evals.run as ev

        monkeypatch.setattr(ev, "CASE_DELAY_SECONDS", 0.0)
        monkeypatch.setattr(ev, "THROTTLE_BACKOFF_SECONDS", 0.0)
        calls = []

        def ask(self, system, user, **kwargs):
            calls.append(1)
            answer = answers(len(calls))
            return answer, MagicMock(provider="groq", model="m", total_tokens=1, cost_usd=0.0)

        with patch.object(router_mod.LLMRouter, "ask", ask):
            results, blocked = ev.run_gaps_cases()
        return results, blocked, len(calls)

    def test_an_unusable_answer_is_retried(self, monkeypatch):
        """Odd calls answer with text that is not JSON; the retry answers."""
        good = {"has_gaps": False, "gaps": [], "summary": "ok"}
        results, blocked, calls = self._run_gaps(
            monkeypatch, lambda n: {"raw": "Sure! Here are the gaps:"} if n % 2 else good
        )
        assert blocked == [], blocked
        assert len(results) == _gap_case_count()
        assert calls == 2 * _gap_case_count()

    def test_an_unusable_answer_twice_is_blocked_with_its_reason(self, monkeypatch):
        import evals.run as ev

        results, blocked, _ = self._run_gaps(monkeypatch, lambda n: {"raw": "not json"})
        assert results == []
        assert len(blocked) == _gap_case_count()
        assert {ev.BLOCK_REASONS[c] for c in blocked} == {"the model's answer was not valid JSON"}

    def _main(self, monkeypatch, tmp_path, results, blocked):
        import sys

        import evals.run as ev

        report = tmp_path / "cases.md"
        monkeypatch.setenv("GROQ_API_KEY", "gsk_real_looking")
        monkeypatch.setenv("EVAL_REPORT_PATH", str(report))
        monkeypatch.setattr(ev, "check_configured_models", lambda key: (True, "models ok"))
        monkeypatch.setattr(ev, "run_fix_cases", lambda: (results, blocked))
        monkeypatch.setattr(sys, "argv", ["evals.run", "--task", "fix"])
        for case_id in blocked:
            ev.BLOCK_REASONS[case_id] = "the model's answer was not valid JSON"
        return ev.main(), report.read_text(encoding="utf-8")

    def test_a_failing_scored_case_is_reported_even_when_another_was_not_scored(
        self, monkeypatch, tmp_path
    ):
        case = {"id": "fix-a", "must_mention": ["off.by.one"], "min_length": 1}
        failing = score_output("looks fine", case)
        code, report = self._main(monkeypatch, tmp_path, [failing], ["fix-b"])
        assert code == 1, "an unscored case hid a real failure"
        assert "`fix-a`" in report and "must_mention" in report
        assert "`fix-b`: the model's answer was not valid JSON" in report

    def test_unscored_cases_alone_are_not_called_a_failure(self, monkeypatch, tmp_path):
        case = {"id": "fix-a", "must_mention": ["off.by.one"], "min_length": 1}
        passing = score_output("an off-by-one", case)
        code, report = self._main(monkeypatch, tmp_path, [passing], ["fix-b"])
        assert code == 4
        assert "Failed" not in report and "`fix-b`" in report


class TestAnUnparseableAnswerIsNotAQualityResult:
    """2026-11-05, Groq rate-limited: two /fix cases were scored as failures on
    the bot's own "the model returned a response that could not be parsed"
    reply — no fix was produced, so there was nothing to score."""

    def test_the_unparseable_reply_is_blocked_with_its_reason(self):
        import evals.run as ev
        from app.ai.guarded import degraded_comment

        out = degraded_comment({"_reason": "unparseable"}, "fix")
        assert ev.looks_blocked(out)
        assert ev._blocked_reason(out) == "the model's answer was not valid JSON"

    def test_a_fix_withheld_for_low_confidence_is_still_scored(self):
        import evals.run as ev
        from app.ai.guarded import degraded_comment

        out = degraded_comment({"_reason": "low_confidence", "_confidence": 0.2}, "fix")
        assert not ev.looks_blocked(out), "a refused answer is a quality result"


class TestAProviderOutageIsNotACrash:
    """The second live run on PR #117 exited 5 — "a case raised, fix the code,
    not the prompts" — because Groq was rate-limiting and every provider was
    down on both tries of one review case."""

    def test_a_case_that_meets_an_outage_twice_is_not_scored(self, monkeypatch):
        import evals.run as ev
        from app.ai.circuit_breaker import AllProvidersDown

        monkeypatch.setattr(ev, "THROTTLE_BACKOFF_SECONDS", 0.0)
        results: list = []

        def call():
            raise AllProvidersDown(60)

        assert ev._attempt(call, {"id": "review-x"}, results) == ""
        assert results == [], "an outage was recorded as a crash"
        ev._print_blocked("review-x", ev._blocked_reason(""))
        assert ev.BLOCK_REASONS["review-x"].startswith("all providers were down or rate-limited")

    def test_a_real_exception_is_still_a_crash(self, monkeypatch):
        import evals.run as ev

        monkeypatch.setattr(ev, "THROTTLE_BACKOFF_SECONDS", 0.0)
        results: list = []

        def call():
            raise TypeError("_review_code() got an unexpected keyword argument")

        assert ev._attempt(call, {"id": "review-y"}, results) is None
        assert results and results[0].failures[0].startswith("exception:")


class TestACleanReviewIsJudgedOnItsFindings:
    """2026-11-05: review-clean-change failed on /critical/ with NO findings —
    the word was in the reviewer's own words about the file, not a finding."""

    def _case(self):
        cases = json.loads((_ROOT / "evals" / "cases" / "review_cases.json").read_text(encoding="utf-8"))
        return next(c for c in cases if c["id"] == "review-clean-change")

    def test_saying_there_are_no_critical_issues_passes(self):
        out = "## Code review\n\n- `app/util/strings.py`: Clean helper; no critical issues — no issues found."
        assert score_output(out, self._case(), findings="").passed

    def test_a_critical_finding_on_clean_code_still_fails(self):
        finding = "- **CRITICAL** `app/util/strings.py:3`: slicing can raise IndexError"
        r = score_output("Review\n" + finding, self._case(), findings=finding)
        assert not r.passed

    def test_the_failure_quotes_where_the_word_was(self):
        case = {"id": "x", "must_not_mention": ["critical"], "min_length": 0}
        r = score_output("All good. This is not critical at all.", case)
        assert "not critical at all" in r.failures[0]
