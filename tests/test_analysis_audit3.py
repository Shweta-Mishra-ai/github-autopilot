"""
Audit round 3 of the PR analysis and summary (analysis.py). Each test failed
on the code before its fix.
"""

from unittest.mock import MagicMock, patch

from app.handlers.pull_request import analysis as an


class TestGroundedSentences:
    def test_technology_names_are_not_files(self):
        files = [{"filename": "web/server.js", "patch": "+app.listen(3000)"}]
        text = "Moves the server to Node.js 20 and Next.js routing."
        assert an.grounded_sentences(text, files) == text

    def test_a_file_the_pr_does_not_touch_is_still_dropped(self):
        files = [{"filename": "web/server.js", "patch": "+app.listen(3000)"}]
        assert an.grounded_sentences("Updates web/router.js too.", files) == ""

    def test_a_benchmark_the_pr_adds_can_be_named(self):
        files = [{"filename": "benchmarks/bench_parse.py", "patch": "+def bench_parse(): parse(x)"}]
        text = "Adds a benchmark for the parser in benchmarks/bench_parse.py."
        assert an.grounded_sentences(text, files) == text

    def test_benchmark_claims_without_a_benchmark_file_are_still_dropped(self):
        files = [{"filename": "app/parse.py", "patch": "+def parse(x): return x"}]
        assert an.grounded_sentences("Benchmarked the parser.", files) == ""
        files = [{"filename": "benchmarks/b.py", "patch": "+x"}]
        assert an.grounded_sentences("Handles 5k rps.", files) == ""


def _analyze(answer, pr):
    cfg = MagicMock()
    cfg.footer = ""
    cfg.get.side_effect = lambda *a, default=None: True if a[-1] == "auto_polish_title" else default
    gate = MagicMock()
    gate.evaluate.return_value = {"auto_apply": True, "confidence_score": 0.9}
    patched = {}
    files = [{"filename": "app/x.py", "patch": "+x = 1", "additions": 1, "deletions": 0}]
    with patch.object(an.router, "ask", return_value=(answer, MagicMock(provider_key=""))), \
         patch.object(an, "gh_patch", side_effect=lambda p, t, body: patched.update(body)), \
         patch.object(an, "once", return_value=True), \
         patch("app.core.snapshot.record_action"), \
         patch("app.core.guardrails.record_pr_risk") as rec:
        md = an._analyze_pr(pr, "o/r", 1, files, "t", cfg, gate, "", MagicMock())
    return md, patched, rec


def test_the_suggested_title_is_one_line_and_cannot_close_the_fence():
    answer = {"suggested_title": "feat: add x\n\n```\n# Injected", "risk_level": "low",
              "risk_reason": "small", "confidence": 0.9}
    pr = {"title": "add x", "body": "a description long enough to not be replaced " * 2,
          "head": {"sha": "s"}}
    md, patched, _ = _analyze(answer, pr)
    assert "\n" not in patched.get("title", "")
    assert "```\n# Injected" not in md


def test_a_pr_with_a_null_head_still_records_its_risk():
    answer = {"suggested_title": "", "risk_level": "high", "risk_reason": "auth change",
              "confidence": 0.9}
    pr = {"title": "feat: x", "body": "y" * 60, "head": None}
    _md, _p, rec = _analyze(answer, pr)
    assert rec.called


def test_a_rerun_analysis_does_not_lower_the_risk_the_review_raised():
    """The queue retries an event whose analysis met an outage; the review's
    result is reused, so its raise is not applied again, and the analysis's
    'low' used to overwrite it — auto-merge then trusted 'low'."""
    from app.core.guardrails import get_pr_risk, raise_pr_risk, record_pr_risk

    assert raise_pr_risk("o/r", 3, "sha1", "high")
    record_pr_risk("o/r", 3, "sha1", "low")
    pr = {"number": 3, "base": {"repo": {"full_name": "o/r"}}, "head": {"sha": "sha1"}}
    assert get_pr_risk(pr) == "high"
    record_pr_risk("o/r", 3, "sha2", "low")  # a new push is judged afresh
    assert get_pr_risk({**pr, "head": {"sha": "sha2"}}) == "low"


class TestReliabilityCheck:
    def test_lowercase_todo_is_prose(self):
        from app.ai.hallucination import check_response

        r = check_response({"risk_reason": "Adds filtering to the todo list view"}, {}, "generic")
        assert r.warnings == []

    def test_an_analysis_may_name_the_diffs_TODO(self):
        from app.ai.hallucination import check_response

        r = check_response({"risk_reason": "Removes the TODO in the parser."}, {}, "pr_analysis")
        assert r.warnings == []

    def test_an_unfinished_answer_is_still_flagged(self):
        from app.ai.hallucination import check_response

        r = check_response({"fix": "TODO: write the real fix here later"}, {}, "fix")
        assert "Hallucination signal: todo_in_response" in r.warnings

    def test_runtimes_are_not_files(self):
        from app.ai.hallucination import check_response

        r = check_response(
            {"risk_reason": "Upgrades the build to Node.js 20 and Next.js 14."},
            {"files": ["web/a.js"]}, "pr_analysis",
        )
        assert r.warnings == []
        r = check_response({"risk_reason": "Edits web/b.js."}, {"files": ["web/a.js"]}, "pr_analysis")
        assert r.warnings == ["References file not in PR: web/b.js"]
